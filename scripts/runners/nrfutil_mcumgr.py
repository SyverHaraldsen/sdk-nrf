# SPDX-License-Identifier: Apache-2.0

'''Runner that updates the application over USB through MCUboot's firmware
loader (touchless: the running app is reset into the loader via MCUmgr).'''

import subprocess
import time
from pathlib import Path

import yaml
from runners.core import RunnerCaps, ZephyrBinaryRunner

try:
    from serial.tools import list_ports
except ImportError:
    list_ports = None


def _vid_pid(text):
    vid, pid = text.split(':')
    return int(vid, 16), int(pid, 16)


class NrfutilMcumgrBinaryRunner(ZephyrBinaryRunner):
    '''Flash the app image over USB CDC ACM using nrfutil mcu-manager.'''

    def __init__(self, cfg, app_id, loader_id, enter_bootloader, mtu, timeout):
        super().__init__(cfg)
        self.app_id = app_id
        self.loader_id = loader_id
        self.enter_bootloader = enter_bootloader
        self.mtu = mtu
        self.timeout = timeout

    @classmethod
    def name(cls):
        return 'nrfutil-mcumgr'

    @classmethod
    def capabilities(cls):
        return RunnerCaps(commands={'flash'})

    @classmethod
    def do_add_parser(cls, parser):
        parser.add_argument('--app-vid-pid', required=True,
                            help='VID:PID (hex) of the application USB device')
        parser.add_argument('--loader-vid-pid', required=True,
                            help='VID:PID (hex) of the firmware loader USB device')
        parser.add_argument('--enter-bootloader', default='mcumgr-reset',
                            choices=['mcumgr-reset', 'none'],
                            help='mcumgr-reset: reset the app into the loader '
                                 'over MCUmgr; none: loader must already run')
        parser.add_argument('--mtu', type=int, default=512,
                            help='MCUmgr MTU, must match the loader netbuf size')
        parser.add_argument('--timeout', type=int, default=30,
                            help='seconds to wait for a USB device to appear')

    @classmethod
    def do_create(cls, cfg, args):
        return NrfutilMcumgrBinaryRunner(
            cfg, _vid_pid(args.app_vid_pid), _vid_pid(args.loader_vid_pid),
            args.enter_bootloader, args.mtu, args.timeout)

    def _ports(self, vid_pid):
        if list_ports is None:
            raise RuntimeError('pyserial is required: pip install pyserial')
        return sorted(p.device for p in list_ports.comports()
                      if (p.vid, p.pid) == vid_pid)

    def _wait_ports(self, vid_pid, what):
        deadline = time.time() + self.timeout
        while time.time() < deadline:
            ports = self._ports(vid_pid)
            if ports:
                return ports
            time.sleep(0.5)
        raise RuntimeError(f'timed out waiting for the {what} '
                           f'({vid_pid[0]:04x}:{vid_pid[1]:04x}) on USB')

    def _mcumgr(self, *args):
        cmd = ['nrfutil', 'mcu-manager', 'serial', *args]
        self.logger.debug(' '.join(cmd))
        return subprocess.run(cmd, capture_output=True, text=True)

    def _is_default_image(self):
        '''With sysbuild, west flash runs once per image. Only the default
        (application) image is sent over USB; bootloader and loader are only
        flashed with a debugger (west flash -r nrfutil).'''
        domains = Path(self.cfg.build_dir).parent / 'domains.yaml'
        if not domains.exists():
            return True
        with open(domains) as f:
            default = yaml.safe_load(f).get('default')
        return Path(self.cfg.build_dir).name == default

    def do_run(self, command, **kwargs):
        if not self._is_default_image():
            self.logger.info(f'skipping {Path(self.cfg.build_dir).name}: only '
                             'the application is updated over USB')
            return

        zip_file = Path(self.cfg.build_dir).parent / 'dfu_application.zip'
        if not zip_file.exists():
            raise RuntimeError(f'{zip_file} not found, build with sysbuild '
                               'and MCUboot')

        loader_ports = self._ports(self.loader_id)
        if not loader_ports:
            if self.enter_bootloader != 'mcumgr-reset':
                raise RuntimeError('firmware loader not found on USB')
            self._enter_loader()
            loader_ports = self._wait_ports(self.loader_id, 'firmware loader')

        self._upload(loader_ports, zip_file)

        self.logger.info('resetting into the application')
        for port in self._ports(self.loader_id):
            self._mcumgr('reset', '--boot-mode', '0', '--serial-port', port,
                         '--timeout', '5')
        self._wait_ports(self.app_id, 'application')
        self.logger.info('application is running')

    def _enter_loader(self):
        app_ports = self._wait_ports(self.app_id, 'application')
        self.logger.info('resetting the application into the firmware loader')
        # The app has a console CDC port and an MCUmgr one. Only the MCUmgr
        # port answers, so try each until a reset is acknowledged.
        for port in app_ports:
            res = self._mcumgr('reset', '--boot-mode', '1',
                               '--serial-port', port, '--timeout', '3')
            if res.returncode == 0:
                return
            self.logger.debug(res.stderr)
        raise RuntimeError('no application USB port accepted the MCUmgr reset. '
                           'Hold the encoder switch while plugging in USB to '
                           'enter the loader by hand.')

    def _upload(self, ports, zip_file):
        self.logger.info(f'uploading {zip_file.name}')
        errors = []
        for port in ports:
            res = self._mcumgr('image-upload', '--firmware', str(zip_file),
                               '--serial-port', port, '--mtu', str(self.mtu),
                               '--timeout', '20')
            if res.returncode == 0:
                self.logger.info(res.stdout.strip())
                return
            errors.append(res.stderr.strip() or res.stdout.strip())
        raise RuntimeError('upload failed: ' + ' | '.join(errors))
