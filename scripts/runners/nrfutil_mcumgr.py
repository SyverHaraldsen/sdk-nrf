# Copyright (c) 2026 Nordic Semiconductor ASA
#
# SPDX-License-Identifier: LicenseRef-Nordic-5-Clause

'''Runner for flashing MCUboot images over MCUmgr/SMP, using nrfutil mcu-manager.

Works with any SMP server that accepts image uploads, such as MCUboot serial
recovery or a firmware loader image, over a USB-UART bridge or native USB
CDC ACM. Per-board knowledge (USB IDs, which
VCOM, baud rate, how to enter the bootloader) is passed as runner arguments
from board.cmake, so new boards need no new Python.
'''

import json
import os
import re
import shlex
import subprocess
import sys
import time
import zipfile

from runners.core import RunnerCaps, ZephyrBinaryRunner

ENTER_METHODS = ['none', 'mcumgr-reset', 'cmsis-dap-vendor']


class NrfutilMcumgrRunner(ZephyrBinaryRunner):
    '''Runner front-end for nrfutil mcu-manager (MCUmgr/SMP over a serial port).'''

    def __init__(self, cfg, dev_id=None, port=None, usb_vid=None, usb_pid=None,
                 bl_usb_pid=None, vcom=0, baudrate=115200, app_vcom=None,
                 app_baudrate=None, enter_bootloader='none', enter_bootloader_cmd=None,
                 dap_cmd=None, image_number=None, timeout=10.0, reset=True,
                 dry_run=False):
        super().__init__(cfg)
        self.dev_id = dev_id
        self.dev_id_given = dev_id is not None
        self.port = port
        self.usb_vid = usb_vid
        self.usb_pid = usb_pid
        self.bl_usb_pid = bl_usb_pid
        self.vcom = vcom
        self.baudrate = baudrate
        self.app_vcom = vcom if app_vcom is None else app_vcom
        self.app_baudrate = baudrate if app_baudrate is None else app_baudrate
        self.enter_bootloader = enter_bootloader
        self.enter_bootloader_cmd = enter_bootloader_cmd
        self.dap_cmd = dap_cmd
        self.image_number = image_number
        self.timeout = timeout
        self.reset = reset
        self.dry_run = bool(dry_run)

    @classmethod
    def name(cls):
        return 'nrfutil-mcumgr'

    @classmethod
    def capabilities(cls):
        return RunnerCaps(commands={'flash'}, dev_id=True, reset=True, dry_run=True)

    @classmethod
    def dev_id_help(cls) -> str:
        return '''USB serial number of the device (or of its USB-UART bridge).
                  Not needed when exactly one matching device is connected.'''

    @classmethod
    def do_add_parser(cls, parser):
        parser.add_argument('--port',
                            help='serial port to use; skips USB-based port lookup')
        parser.add_argument('--usb-vid', type=lambda x: int(x, 0),
                            help='USB vendor ID used to find the device')
        parser.add_argument('--usb-pid', type=lambda x: int(x, 0),
                            help='USB product ID used to find the device')
        parser.add_argument('--bl-usb-pid', type=lambda x: int(x, 0),
                            help='USB product ID once in the bootloader, if it '
                                 're-enumerates with a different one')
        parser.add_argument('--vcom', type=int, default=0,
                            help='index of the bootloader\'s serial port on the USB '
                                 'device (default: 0)')
        parser.add_argument('--baudrate', type=int, default=115200,
                            help='baud rate of the bootloader\'s serial port '
                                 '(default: 115200)')
        parser.add_argument('--app-vcom', type=int,
                            help='index of the application\'s MCUmgr serial port, for '
                                 '--enter-bootloader=mcumgr-reset (default: --vcom)')
        parser.add_argument('--app-baudrate', type=int,
                            help='baud rate of the application\'s MCUmgr serial port '
                                 '(default: --baudrate)')
        parser.add_argument('--enter-bootloader', choices=ENTER_METHODS, default='none',
                            help='how to put the device into MCUboot serial recovery '
                                 '(default: none, i.e. it is already there)')
        parser.add_argument('--enter-bootloader-cmd',
                            help='command that puts the device into the bootloader, for '
                                 'boards that need a method of their own; {dev_id}, {port} '
                                 'and {python} are substituted')
        parser.add_argument('--dap-cmd', type=lambda x: int(x, 0),
                            help='CMSIS-DAP vendor command byte (0x80-0x9f) that makes the '
                                 'USB bridge put the target into the bootloader, for '
                                 '--enter-bootloader=cmsis-dap-vendor')
        parser.add_argument('--image-number', type=int,
                            help='MCUboot image number to update (default: taken from '
                                 'dfu_application.zip, else 0)')
        parser.add_argument('--timeout', type=float, default=10.0,
                            help='seconds to wait for the bootloader to respond '
                                 '(default: 10)')

    @classmethod
    def do_create(cls, cfg, args):
        return NrfutilMcumgrRunner(
            cfg, dev_id=args.dev_id, port=args.port, usb_vid=args.usb_vid,
            usb_pid=args.usb_pid, bl_usb_pid=args.bl_usb_pid, vcom=args.vcom,
            baudrate=args.baudrate, app_vcom=args.app_vcom,
            app_baudrate=args.app_baudrate, enter_bootloader=args.enter_bootloader,
            enter_bootloader_cmd=args.enter_bootloader_cmd, dap_cmd=args.dap_cmd,
            image_number=args.image_number, timeout=args.timeout,
            reset=args.reset is not False, dry_run=args.dry_run)

    def do_run(self, command, **kwargs):
        self.require('nrfutil')
        if not self.dry_run and subprocess.run(['nrfutil', 'mcu-manager', '--version'],
                                           capture_output=True).returncode != 0:
            raise RuntimeError('this runner needs the nrfutil mcu-manager command; '
                               'install it with: nrfutil install mcu-manager')

        # In a sysbuild build this runner is called for every image. Only images
        # that MCUboot boots can be written through it; bootloaders need a debugger.
        if not self.build_conf.getboolean('CONFIG_BOOTLOADER_MCUBOOT'):
            if self.sysbuild_conf.getboolean('SB_CONFIG_BOOTLOADER_MCUBOOT'):
                self.logger.info(f'skipping {self.cfg.build_dir}: only images booted by '
                                 'MCUboot can be flashed over serial (bootloaders and '
                                 'network core images are skipped)')
                return
            raise RuntimeError('this build has no MCUboot, so it cannot be flashed over '
                               'serial recovery; use a debugger runner, e.g. -r nrfutil')

        image_file = self.cfg.bin_file
        if not image_file or not image_file.endswith('.signed.bin'):
            raise RuntimeError(f'expected an MCUboot-signed .bin, got {image_file!r}')
        image_number = self._image_number(image_file)

        if self.enter_bootloader_cmd and self.enter_bootloader != 'none':
            raise RuntimeError('--enter-bootloader and --enter-bootloader-cmd are mutually '
                               'exclusive')

        if self.enter_bootloader_cmd:
            port = self._find_port(self.usb_pid, self.vcom)
            known = self._known_serials()
            self.logger.info('running the board\'s enter-bootloader command')
            self.check_call(self._expand_cmd(self.enter_bootloader_cmd, port))
            port = self._wait_for_port(port, known)
        elif self.enter_bootloader == 'mcumgr-reset':
            # The application must have MCUmgr with CONFIG_MCUMGR_GRP_OS_RESET_BOOT_MODE.
            app_port = self._find_port(self.usb_pid, self.app_vcom)
            known = self._known_serials()
            self.logger.info('asking the application to reboot into the bootloader')
            try:
                self._mcumgr(app_port, 'reset', '--boot-mode', '1',
                             baudrate=self.app_baudrate)
            except RuntimeError as e:
                raise RuntimeError(f'application did not accept MCUmgr reset ({e}); enter the '
                                   'bootloader manually and use --enter-bootloader=none') from e
            port = self._wait_for_port(app_port, known)
        elif self.enter_bootloader == 'cmsis-dap-vendor':
            if self.dap_cmd is None:
                raise RuntimeError('--enter-bootloader=cmsis-dap-vendor needs --dap-cmd')
            port = self._find_port(self.usb_pid, self.vcom)
            known = self._known_serials()
            self._send_dap_vendor_cmd(self.dap_cmd)
            port = self._wait_for_port(port, known)
        else:
            port = self._find_port(self.usb_pid, self.vcom)

        self._wait_for_bootloader(port)
        self.logger.info(f'uploading {image_file} to image {image_number}')
        self._mcumgr(port, 'image-upload', '--firmware', image_file,
                     '--image-number', str(image_number))
        if self.reset:
            self.logger.info('resetting device')
            self._mcumgr(port, 'reset')

    def _image_number(self, image_file):
        if self.image_number is not None:
            return self.image_number
        # Each MCUboot-booted image of a sysbuild build is listed with its image index.
        zip_path = os.path.join(os.path.dirname(self.cfg.build_dir), 'dfu_application.zip')
        try:
            with zipfile.ZipFile(zip_path) as z:
                manifest = json.loads(z.read('manifest.json'))
        except (OSError, KeyError, ValueError, zipfile.BadZipFile):
            return 0
        for entry in manifest.get('files', []):
            if entry.get('file') == os.path.basename(image_file):
                return int(entry.get('image_index', 0))
        return 0

    def _expand_cmd(self, cmd, port):
        values = {'{dev_id}': self.dev_id or '', '{port}': port, '{python}': sys.executable}
        args = []
        for arg in shlex.split(cmd):
            for key, value in values.items():
                arg = arg.replace(key, value)
            args.append(arg)
        return args

    def _mcumgr(self, port, *args, timeout=None, quiet=False, baudrate=None):
        baudrate = self.baudrate if baudrate is None else baudrate
        cmd = ['nrfutil', '--json', 'mcu-manager', 'serial', *args,
               '--serial-port', f'port={port},baud_rate={baudrate}']
        if timeout is not None:
            cmd += ['--timeout', str(timeout)]
        if not quiet:
            self._log_cmd(cmd)
        if self.dry_run:
            return

        last = -1
        errors = []
        with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True) as proc:
            for line in proc.stdout:
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    errors.append(line.strip())
                    continue
                data = msg.get('data') or {}
                if msg.get('type') == 'task_progress' and not quiet:
                    pct = data.get('progress', {}).get('progressPercentage', 0)
                    if pct // 10 != last // 10:
                        self.logger.info(f'  {pct}%')
                        last = pct
                elif msg.get('type') == 'task_end' and data.get('result') not in (None, 'success'):
                    errors.append(str(data.get('error') or data.get('message')))
                elif msg.get('type') == 'error':
                    errors.append(str(data.get('message') or data))
        if proc.returncode != 0:
            raise RuntimeError('; '.join(e for e in errors if e) or
                               f'nrfutil mcu-manager {args[0]} failed')

    def _wait_for_bootloader(self, port):
        # A probe that times out can still be answered later, and nrfutil would then read
        # that stale answer as the reply to the next command. Give MCUboot time to start
        # and use a timeout long enough that replies don't arrive late.
        if self.enter_bootloader != 'none' or self.enter_bootloader_cmd:
            time.sleep(1)
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                self._mcumgr(port, 'image-list', timeout=3, quiet=True)
                return
            except RuntimeError:
                if time.monotonic() > deadline:
                    raise RuntimeError(f'no MCUmgr response on {port}; is the device in the '
                                       'bootloader and is --baudrate right?') from None

    @staticmethod
    def _port_order(port):
        # Order a device's ports by USB interface when the OS reports it
        # (Linux "1-1.2:1.3", Windows "1-1.2:x.3"); fall back to a natural sort on
        # the name so that ttyACM10 comes after ttyACM2.
        m = re.search(r':[x\d]+\.(\d+)$', port.location or '')
        name = [int(t) if t.isdigit() else t for t in re.split(r'(\d+)', port.device)]
        return (int(m.group(1)) if m else -1, name)

    def _matching_ports(self, pid, check_serial=True):
        import serial.tools.list_ports

        ports = []
        for p in serial.tools.list_ports.comports():
            if p.vid is None:
                continue
            if self.usb_vid is not None and p.vid != self.usb_vid:
                continue
            if pid is not None and p.pid != pid:
                continue
            if (check_serial and self.dev_id and
                    (p.serial_number or '').strip() != self.dev_id.strip()):
                continue
            ports.append(p)
        return ports

    def _find_port(self, pid, vcom, check_serial=True):
        if self.port:
            return self.port
        if self.dry_run:
            return '<port>'
        if self.usb_vid is None and self.dev_id is None:
            raise RuntimeError('no --port given and nothing to look one up by; '
                               'set --usb-vid/--usb-pid in board.cmake or pass --dev-id')

        ports = self._matching_ports(pid, check_serial)
        serials = sorted({(p.serial_number or '').strip() for p in ports})
        if not ports:
            raise RuntimeError('no matching device found' +
                               (f' with serial number {self.dev_id}' if self.dev_id else ''))
        if len(serials) > 1:
            raise RuntimeError('several matching devices found, select one with --dev-id: ' +
                               ', '.join(serials))
        if self.dev_id is None or not check_serial:
            self.dev_id = serials[0]

        ports.sort(key=self._port_order)
        if vcom >= len(ports):
            raise RuntimeError(f'device {self.dev_id} has {len(ports)} serial port(s), '
                               f'vcom {vcom} is out of range')
        port = ports[vcom].device
        self.logger.info(f'using {port} (device {self.dev_id})')
        return port

    def _known_serials(self):
        '''USB serial numbers of the matching devices that are connected right now.'''
        if self.dry_run or self.port:
            return set()
        return {(p.serial_number or '').strip()
                for p in self._matching_ports(None, check_serial=False)}

    def _wait_for_port(self, old_port, known_serials):
        '''Find the bootloader's port after the device has rebooted into it.

        known_serials are the devices that were connected before the device was told to
        reboot. A bootloader can enumerate with a serial number of its own, and it is then
        recognised as the one new device that was not there before.
        '''
        if self.dry_run:
            return self._find_port(self.bl_usb_pid or self.usb_pid, self.vcom)

        # With native USB the old port goes away first; give it a moment to do so.
        # A USB-UART bridge stays enumerated, so this just runs out.
        gone_by = time.monotonic() + 2
        while time.monotonic() < gone_by:
            if old_port not in {p.device for p in self._matching_ports(None, False)}:
                break
            time.sleep(0.1)

        pid = self.bl_usb_pid or self.usb_pid
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            try:
                return self._find_port(pid, self.vcom)
            except RuntimeError:
                pass
            new_serials = self._known_serials() - known_serials
            if len(new_serials) == 1:
                self.dev_id = new_serials.pop()
                try:
                    return self._find_port(pid, self.vcom)
                except RuntimeError:
                    pass
            time.sleep(0.5)
        raise RuntimeError('device did not re-enumerate in bootloader mode within '
                           f'{self.timeout} s')

    def _send_dap_vendor_cmd(self, cmd):
        '''Send a CMSIS-DAP vendor command to the USB bridge in front of the target.'''
        self.logger.info(f'sending CMSIS-DAP vendor command {cmd:#04x} to the USB bridge')
        if self.dry_run:
            return

        try:
            import usb.core
            import usb.util
        except ImportError:
            raise RuntimeError('--enter-bootloader=cmsis-dap-vendor needs the pyusb package; '
                               'install it with: pip install pyusb') from None

        if sys.platform == 'win32':
            # libusb is not found automatically on Windows.
            import libusb
            import usb.backend.libusb1
            if usb.backend.libusb1.get_backend() is None:
                usb.backend.libusb1.get_backend(find_library=lambda x: libusb.dll._name)

        dev = None
        for d in usb.core.find(find_all=True, idVendor=self.usb_vid, idProduct=self.usb_pid):
            if not self.dev_id or usb.util.get_string(d, d.iSerialNumber).strip() == \
                    self.dev_id.strip():
                dev = d
                break
        if dev is None:
            raise RuntimeError(f'USB device {self.dev_id} not found for the CMSIS-DAP command')

        intf = None
        for cfg in dev:
            for i in cfg:
                if usb.util.get_string(dev, i.iInterface) == 'CMSIS-DAP v2':
                    intf = i
        if intf is None:
            raise RuntimeError('the USB device has no "CMSIS-DAP v2" interface')
        if sys.platform == 'linux' and dev.is_kernel_driver_active(intf.bInterfaceNumber):
            dev.detach_kernel_driver(intf.bInterfaceNumber)

        def endpoint(direction):
            return next(e for e in intf
                        if usb.util.endpoint_direction(e.bEndpointAddress) == direction)

        try:
            endpoint(usb.util.ENDPOINT_OUT).write(bytes([cmd]))
            ep_in = endpoint(usb.util.ENDPOINT_IN)
            try:
                ep_in.read(ep_in.wMaxPacketSize, timeout=2000)
            except usb.core.USBError:
                # A bridge that reboots itself into its own bootloader may not answer.
                pass
        finally:
            usb.util.dispose_resources(dev)
