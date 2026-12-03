#
# Copyright (c) 2026 Nordic Semiconductor ASA
#
# SPDX-License-Identifier: LicenseRef-Nordic-5-Clause

import os
import sys
from pathlib import Path

import pytest

# The runner imports Zephyr's runners package, so Zephyr's west commands must be importable.
WORKSPACE = Path(__file__).resolve().parents[4]
ZEPHYR_BASE = Path(os.environ.get('ZEPHYR_BASE', WORKSPACE / 'zephyr'))
sys.path.insert(0, str(ZEPHYR_BASE / 'scripts' / 'west_commands'))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from runners.core import RunnerConfig  # noqa: E402


class FakeTime:
    '''Replacement for the time module: sleeping moves the clock instead of waiting.'''

    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        # Always move on a little, so that loops that never sleep still reach their deadline.
        self.now += 0.01
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class FakePort:
    '''Stand-in for serial.tools.list_ports.ListPortInfo.'''

    def __init__(self, device, serial_number, vid=0x1915, pid=0x910A, location=None):
        self.device = device
        self.serial_number = serial_number
        self.vid = vid
        self.pid = pid
        self.location = location


def write_config(directory, content):
    config = Path(directory) / 'zephyr' / '.config'
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(content)


@pytest.fixture
def make_cfg(tmp_path):
    '''Build a sysbuild tree and return its RunnerConfig for one of its images.

    <tmp>/zephyr/.config            sysbuild configuration
    <tmp>/app/zephyr/.config        configuration of the image being flashed
    '''
    def make(app_mcuboot=True, sysbuild_mcuboot=True, bin_name='zephyr.signed.bin'):
        app = tmp_path / 'app'
        write_config(tmp_path, 'SB_CONFIG_BOOTLOADER_MCUBOOT=y\n' if sysbuild_mcuboot else '')
        write_config(app, 'CONFIG_BOOTLOADER_MCUBOOT=y\n' if app_mcuboot else '')
        return RunnerConfig(str(app), 'board-dir', None, None, None,
                            str(app / 'zephyr' / bin_name), None, None, None)
    return make


@pytest.fixture
def clock(monkeypatch):
    import nrfutil_mcumgr

    fake = FakeTime()
    monkeypatch.setattr(nrfutil_mcumgr, 'time', fake)
    return fake


@pytest.fixture
def ports(monkeypatch):
    '''The list of connected USB serial ports; replace the list or set .source to a callable.'''
    class Ports:
        def __init__(self):
            self.source = None
            self.connected = []

    state = Ports()

    def comports():
        return state.source() if state.source else list(state.connected)

    monkeypatch.setattr('serial.tools.list_ports.comports', comports)
    return state
