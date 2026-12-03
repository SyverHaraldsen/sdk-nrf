#
# Copyright (c) 2026 Nordic Semiconductor ASA
#
# SPDX-License-Identifier: LicenseRef-Nordic-5-Clause

import argparse
import json
import sys
import zipfile
from types import SimpleNamespace
from unittest.mock import MagicMock, call

import nrfutil_mcumgr
import pytest
from conftest import FakePort
from nrfutil_mcumgr import NrfutilMcumgrRunner

APP_SN = 'THINGY91X_AABBCCDDEEF'
BOOT_SN = 'AABBCCDDEEF3B430'
APP_PORT = '/dev/cu.usbmodem1'
BOOT_PORT = '/dev/cu.usbmodem2'


@pytest.fixture(autouse=True)
def tools(monkeypatch):
    '''nrfutil is found and mcu-manager is installed.'''
    monkeypatch.setattr(NrfutilMcumgrRunner, 'require',
                        staticmethod(lambda program, path=None: program))
    monkeypatch.setattr(nrfutil_mcumgr.subprocess, 'run',
                        lambda *args, **kwargs: SimpleNamespace(returncode=0))


def runner(cfg, **kwargs):
    kwargs.setdefault('usb_vid', 0x1915)
    return NrfutilMcumgrRunner(cfg, **kwargs)


def mocked_flow(r):
    '''Replace everything that touches hardware, and return the mock for _mcumgr.'''
    r._find_port = MagicMock(return_value=APP_PORT)
    r._known_serials = MagicMock(return_value={APP_SN})
    r._wait_for_port = MagicMock(return_value=BOOT_PORT)
    r._wait_for_bootloader = MagicMock()
    r._send_dap_vendor_cmd = MagicMock()
    r.check_call = MagicMock()
    r._mcumgr = MagicMock()
    return r._mcumgr


#
# Which images are flashed
#

def test_bootloader_images_are_skipped_in_sysbuild(make_cfg):
    r = runner(make_cfg(app_mcuboot=False, sysbuild_mcuboot=True))
    mcumgr = mocked_flow(r)

    r.do_run('flash')

    mcumgr.assert_not_called()
    r._find_port.assert_not_called()


def test_build_without_mcuboot_is_an_error(make_cfg):
    r = runner(make_cfg(app_mcuboot=False, sysbuild_mcuboot=False))
    mocked_flow(r)

    with pytest.raises(RuntimeError, match='no MCUboot'):
        r.do_run('flash')


def test_only_signed_bin_is_accepted(make_cfg):
    r = runner(make_cfg(bin_name='zephyr.bin'))
    mocked_flow(r)

    with pytest.raises(RuntimeError, match='signed'):
        r.do_run('flash')


def test_missing_mcu_manager_is_reported(make_cfg, monkeypatch):
    monkeypatch.setattr(nrfutil_mcumgr.subprocess, 'run',
                        lambda *args, **kwargs: SimpleNamespace(returncode=1))
    r = runner(make_cfg())
    mocked_flow(r)

    with pytest.raises(RuntimeError, match='nrfutil install mcu-manager'):
        r.do_run('flash')


def write_manifest(cfg, files):
    zip_path = nrfutil_mcumgr.os.path.join(nrfutil_mcumgr.os.path.dirname(cfg.build_dir),
                                           'dfu_application.zip')
    with zipfile.ZipFile(zip_path, 'w') as z:
        z.writestr('manifest.json', json.dumps({'files': files}))


def test_image_number_comes_from_the_dfu_package(make_cfg):
    cfg = make_cfg()
    write_manifest(cfg, [{'file': 'other.signed.bin', 'image_index': '0'},
                         {'file': 'zephyr.signed.bin', 'image_index': '1'}])

    assert runner(cfg)._image_number(cfg.bin_file) == 1


def test_image_number_defaults_to_zero(make_cfg):
    cfg = make_cfg()

    assert runner(cfg)._image_number(cfg.bin_file) == 0


def test_image_number_option_wins(make_cfg):
    cfg = make_cfg()
    write_manifest(cfg, [{'file': 'zephyr.signed.bin', 'image_index': '1'}])

    assert runner(cfg, image_number=3)._image_number(cfg.bin_file) == 3


#
# Entering the bootloader and uploading
#

def test_already_in_bootloader_just_uploads(make_cfg):
    cfg = make_cfg()
    r = runner(cfg)
    mcumgr = mocked_flow(r)

    r.do_run('flash')

    assert mcumgr.call_args_list == [
        call(APP_PORT, 'image-upload', '--firmware', cfg.bin_file, '--image-number', '0'),
        call(APP_PORT, 'reset'),
    ]
    r._wait_for_port.assert_not_called()
    r.check_call.assert_not_called()


def test_no_reset_after_upload(make_cfg):
    r = runner(make_cfg(), reset=False)
    mcumgr = mocked_flow(r)

    r.do_run('flash')

    assert [c.args[1] for c in mcumgr.call_args_list] == ['image-upload']


def test_mcumgr_reset_uses_the_application_port(make_cfg):
    cfg = make_cfg()
    r = runner(cfg, enter_bootloader='mcumgr-reset', app_vcom=1, app_baudrate=115200,
               baudrate=1000000)
    mcumgr = mocked_flow(r)
    r._find_port.side_effect = lambda pid, vcom: {1: '/dev/app', 0: BOOT_PORT}[vcom]

    r.do_run('flash')

    assert mcumgr.call_args_list[0] == call('/dev/app', 'reset', '--boot-mode', '1',
                                            baudrate=115200)
    r._wait_for_port.assert_called_once_with('/dev/app', {APP_SN})
    assert mcumgr.call_args_list[1].args[0] == BOOT_PORT
    assert mcumgr.call_args_list[1].args[1] == 'image-upload'


def test_mcumgr_reset_failure_explains_what_to_do(make_cfg):
    r = runner(make_cfg(), enter_bootloader='mcumgr-reset')
    mcumgr = mocked_flow(r)
    mcumgr.side_effect = RuntimeError('timeout')

    with pytest.raises(RuntimeError, match='--enter-bootloader=none'):
        r.do_run('flash')


def test_cmsis_dap_vendor_command(make_cfg):
    r = runner(make_cfg(), enter_bootloader='cmsis-dap-vendor', dap_cmd=0x8f)
    mocked_flow(r)

    r.do_run('flash')

    r._send_dap_vendor_cmd.assert_called_once_with(0x8f)
    r._wait_for_port.assert_called_once_with(APP_PORT, {APP_SN})


def test_cmsis_dap_vendor_needs_a_command(make_cfg):
    r = runner(make_cfg(), enter_bootloader='cmsis-dap-vendor')
    mocked_flow(r)

    with pytest.raises(RuntimeError, match='--dap-cmd'):
        r.do_run('flash')


def test_enter_bootloader_command_is_run_with_substitutions(make_cfg):
    # Only the three known placeholders are substituted; other braces are left alone.
    cmd = '{python} script.py --serial {dev_id} --port {port} --keep {other} --keep2 ${VAR}'
    r = runner(make_cfg(), enter_bootloader_cmd=cmd, dev_id='SN1')
    mocked_flow(r)

    r.do_run('flash')

    r.check_call.assert_called_once_with(
        [sys.executable, 'script.py', '--serial', 'SN1', '--port', APP_PORT,
         '--keep', '{other}', '--keep2', '${VAR}'])


def test_enter_bootloader_options_are_mutually_exclusive(make_cfg):
    r = runner(make_cfg(), enter_bootloader='mcumgr-reset', enter_bootloader_cmd='true')
    mocked_flow(r)

    with pytest.raises(RuntimeError, match='mutually exclusive'):
        r.do_run('flash')


#
# Running nrfutil mcu-manager
#

class FakePopen:
    def __init__(self, lines, returncode):
        self.stdout = iter(lines)
        self.returncode = returncode

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


@pytest.fixture
def nrfutil(monkeypatch):
    '''Capture the nrfutil command lines and feed back canned JSON output.'''
    state = SimpleNamespace(commands=[], lines=[], returncode=0)

    def popen(cmd, **kwargs):
        state.commands.append(cmd)
        return FakePopen([line + '\n' for line in state.lines], state.returncode)

    monkeypatch.setattr(nrfutil_mcumgr.subprocess, 'Popen', popen)
    return state


def test_command_line_of_mcu_manager(make_cfg, nrfutil):
    r = runner(make_cfg(), baudrate=1000000)

    r._mcumgr('/dev/x', 'image-list', timeout=3)

    assert nrfutil.commands == [[
        'nrfutil', '--json', 'mcu-manager', 'serial', 'image-list',
        '--serial-port', 'port=/dev/x,baud_rate=1000000', '--timeout', '3']]


def test_baudrate_can_be_overridden_per_call(make_cfg, nrfutil):
    r = runner(make_cfg(), baudrate=1000000)

    r._mcumgr('/dev/x', 'reset', baudrate=115200)

    assert 'port=/dev/x,baud_rate=115200' in nrfutil.commands[0]


def test_failure_message_comes_from_nrfutil(make_cfg, nrfutil):
    nrfutil.returncode = 1
    nrfutil.lines = [json.dumps({'type': 'task_end',
                                 'data': {'result': 'failure', 'error': 'it broke'}})]

    with pytest.raises(RuntimeError, match='it broke'):
        runner(make_cfg())._mcumgr('/dev/x', 'reset')


def test_failure_without_a_message_names_the_command(make_cfg, nrfutil):
    nrfutil.returncode = 1

    with pytest.raises(RuntimeError, match='image-upload'):
        runner(make_cfg())._mcumgr('/dev/x', 'image-upload')


def test_progress_is_logged_every_ten_percent(make_cfg, nrfutil, caplog):
    nrfutil.lines = [json.dumps({'type': 'task_progress',
                                 'data': {'progress': {'progressPercentage': pct}}})
                     for pct in (0, 3, 9, 10, 55, 100)]

    with caplog.at_level('INFO'):
        runner(make_cfg())._mcumgr('/dev/x', 'image-upload')

    assert [r.getMessage() for r in caplog.records if r.getMessage().endswith('%')] == [
        '  0%', '  10%', '  55%', '  100%']


def test_quiet_calls_do_not_log(make_cfg, nrfutil, caplog):
    nrfutil.lines = [json.dumps({'type': 'task_progress',
                                 'data': {'progress': {'progressPercentage': 50}}})]

    with caplog.at_level('DEBUG'):
        runner(make_cfg())._mcumgr('/dev/x', 'image-list', quiet=True)

    assert not caplog.records


def test_waiting_for_the_bootloader_retries(make_cfg, clock):
    r = runner(make_cfg(), enter_bootloader='mcumgr-reset')
    r._mcumgr = MagicMock(side_effect=[RuntimeError('timeout'), RuntimeError('timeout'), None])

    r._wait_for_bootloader(APP_PORT)

    assert r._mcumgr.call_count == 3
    # Time is given to the bootloader to start before it is probed.
    assert clock.now >= 1


def test_waiting_for_the_bootloader_gives_up(make_cfg, clock):
    r = runner(make_cfg(), timeout=5)
    r._mcumgr = MagicMock(side_effect=RuntimeError('timeout'))

    with pytest.raises(RuntimeError, match='no MCUmgr response'):
        r._wait_for_bootloader(APP_PORT)


#
# Finding the serial port
#

def test_single_device_is_found_without_dev_id(make_cfg, ports):
    ports.connected = [FakePort(APP_PORT, APP_SN), FakePort('/dev/other', 'X', vid=0x0403)]
    r = runner(make_cfg())

    assert r._find_port(None, 0) == APP_PORT
    assert r.dev_id == APP_SN


def test_several_devices_need_dev_id(make_cfg, ports):
    ports.connected = [FakePort('/dev/a', 'SN-A'), FakePort('/dev/b', 'SN-B')]

    with pytest.raises(RuntimeError, match='--dev-id.*SN-A, SN-B'):
        runner(make_cfg())._find_port(None, 0)


def test_dev_id_selects_the_device(make_cfg, ports):
    ports.connected = [FakePort('/dev/a', 'SN-A'), FakePort('/dev/b', 'SN-B')]

    assert runner(make_cfg(), dev_id='SN-B')._find_port(None, 0) == '/dev/b'


def test_trailing_blanks_in_serial_numbers_are_ignored(make_cfg, ports):
    ports.connected = [FakePort('/dev/a', 'SN-A      ')]

    assert runner(make_cfg(), dev_id='SN-A')._find_port(None, 0) == '/dev/a'


def test_no_device(make_cfg, ports):
    with pytest.raises(RuntimeError, match='no matching device.*SN-A'):
        runner(make_cfg(), dev_id='SN-A')._find_port(None, 0)


def test_pid_filter(make_cfg, ports):
    ports.connected = [FakePort('/dev/app', 'SN', pid=0x1), FakePort('/dev/boot', 'SN', pid=0x2)]

    assert runner(make_cfg(), dev_id='SN')._find_port(0x2, 0) == '/dev/boot'


def test_port_option_skips_the_lookup(make_cfg, ports):
    ports.source = MagicMock(side_effect=AssertionError('no lookup expected'))

    assert runner(make_cfg(), port='/dev/mine')._find_port(None, 0) == '/dev/mine'


def test_lookup_needs_something_to_look_for(make_cfg, ports):
    with pytest.raises(RuntimeError, match='nothing to look one up by'):
        NrfutilMcumgrRunner(make_cfg())._find_port(None, 0)


def test_vcom_follows_the_usb_interface_number(make_cfg, ports):
    # The names sort the opposite way of the interface numbers, so only the latter can pass.
    ports.connected = [
        FakePort('/dev/ttyACM1', 'SN', location='1-2:1.5'),
        FakePort('/dev/ttyACM2', 'SN', location='1-2:1.2'),
    ]

    assert runner(make_cfg(), dev_id='SN')._find_port(None, 0) == '/dev/ttyACM2'
    assert runner(make_cfg(), dev_id='SN')._find_port(None, 1) == '/dev/ttyACM1'


def test_vcom_falls_back_to_a_natural_sort_of_the_names(make_cfg, ports):
    ports.connected = [FakePort('/dev/ttyACM10', 'SN'), FakePort('/dev/ttyACM2', 'SN')]

    assert runner(make_cfg(), dev_id='SN')._find_port(None, 0) == '/dev/ttyACM2'
    assert runner(make_cfg(), dev_id='SN')._find_port(None, 1) == '/dev/ttyACM10'


def test_vcom_out_of_range(make_cfg, ports):
    ports.connected = [FakePort('/dev/a', 'SN')]

    with pytest.raises(RuntimeError, match='out of range'):
        runner(make_cfg(), dev_id='SN')._find_port(None, 1)


#
# Waiting for the bootloader to show up after the reboot
#

def test_bridge_stays_on_the_same_port(make_cfg, ports, clock):
    # A USB-UART bridge does not re-enumerate when the target behind it reboots.
    ports.connected = [FakePort(APP_PORT, APP_SN)]
    r = runner(make_cfg(), dev_id=APP_SN)

    assert r._wait_for_port(APP_PORT, {APP_SN}) == APP_PORT


def test_bootloader_with_the_same_serial_number(make_cfg, ports, clock):
    ports.source = lambda: [] if 1 <= clock.now < 3 else [FakePort(BOOT_PORT, APP_SN)]
    r = runner(make_cfg(), dev_id=APP_SN)

    assert r._wait_for_port(APP_PORT, {APP_SN}) == BOOT_PORT


def test_bootloader_with_another_serial_number(make_cfg, ports, clock):
    # The bootloader of the Thingy:91 X bridge enumerates with a serial number of its own,
    # also when the user asked for a specific device. A second board stays where it is and
    # must not be mistaken for the bootloader.
    def connected():
        if clock.now < 1:
            return [FakePort(APP_PORT, APP_SN), FakePort('/dev/neighbour', 'OTHER')]
        if clock.now < 3:
            return [FakePort('/dev/neighbour', 'OTHER')]
        return [FakePort(BOOT_PORT, BOOT_SN), FakePort('/dev/neighbour', 'OTHER')]

    ports.source = connected
    r = runner(make_cfg(), dev_id=APP_SN)

    assert r._wait_for_port(APP_PORT, {APP_SN, 'OTHER'}) == BOOT_PORT
    assert r.dev_id == BOOT_SN


def test_two_new_devices_are_not_guessed_between(make_cfg, ports, clock):
    ports.source = lambda: [FakePort('/dev/a', 'NEW-A'), FakePort('/dev/b', 'NEW-B')]
    r = runner(make_cfg(), dev_id=APP_SN, timeout=5)

    with pytest.raises(RuntimeError, match='did not re-enumerate'):
        r._wait_for_port(APP_PORT, {APP_SN})


def test_bootloader_that_never_shows_up(make_cfg, ports, clock):
    r = runner(make_cfg(), dev_id=APP_SN, timeout=5)

    with pytest.raises(RuntimeError, match='did not re-enumerate'):
        r._wait_for_port(APP_PORT, {APP_SN})


#
# Dry run
#

def test_dry_run_touches_no_hardware(make_cfg, ports, nrfutil, caplog):
    ports.source = MagicMock(side_effect=AssertionError('no lookup expected'))
    r = runner(make_cfg(), dry_run=True, enter_bootloader='cmsis-dap-vendor', dap_cmd=0x8f,
              baudrate=1000000)

    with caplog.at_level('INFO'):
        r.do_run('flash')

    assert nrfutil.commands == []
    logged = '\n'.join(rec.getMessage() for rec in caplog.records)
    assert '0x8f' in logged
    assert 'image-upload' in logged


#
# Command line
#

def parse(*args):
    parser = argparse.ArgumentParser(allow_abbrev=False)
    NrfutilMcumgrRunner.add_parser(parser)
    return parser.parse_args(args)


def test_capabilities():
    caps = NrfutilMcumgrRunner.capabilities()

    assert caps.commands == {'flash'}
    assert caps.dev_id
    assert caps.reset
    assert caps.dry_run


def test_command_line_options(make_cfg):
    args = parse('--usb-vid', '0x1915', '--usb-pid', '0x910a', '--bl-usb-pid', '0x910b',
                 '--vcom', '1', '--baudrate', '1000000', '--app-vcom', '2',
                 '--app-baudrate', '115200', '--enter-bootloader', 'cmsis-dap-vendor',
                 '--dap-cmd', '0x8e', '--image-number', '1', '--timeout', '20',
                 '--dev-id', 'SN')

    r = NrfutilMcumgrRunner.create(make_cfg(), args)

    assert (r.usb_vid, r.usb_pid, r.bl_usb_pid) == (0x1915, 0x910a, 0x910b)
    assert (r.vcom, r.baudrate, r.app_vcom, r.app_baudrate) == (1, 1000000, 2, 115200)
    assert (r.enter_bootloader, r.dap_cmd) == ('cmsis-dap-vendor', 0x8e)
    assert (r.image_number, r.timeout, r.dev_id) == (1, 20, 'SN')
    assert r.reset


def test_application_port_defaults_to_the_bootloader_port(make_cfg):
    r = NrfutilMcumgrRunner.create(make_cfg(), parse('--vcom', '1', '--baudrate', '57600'))

    assert (r.app_vcom, r.app_baudrate) == (1, 57600)


def test_no_reset_option(make_cfg):
    r = NrfutilMcumgrRunner.create(make_cfg(), parse('--no-reset'))

    assert not r.reset


def test_unknown_enter_method_is_rejected():
    with pytest.raises(SystemExit):
        parse('--enter-bootloader', 'pray')
