# SPDX-FileCopyrightText: 2026 Klas Persson Signell
# SPDX-License-Identifier: Apache-2.0
"""Tests of the host library against a simulated bridge (no hardware needed)."""

import errno
from array import array

import pytest
import usb.core

import eub_io
from eub_io import ExtIO, ExtIOError
from eub_io.__main__ import main


def _stall() -> usb.core.USBError:
    return usb.core.USBError('Pipe error', errno=errno.EPIPE)


class FakeBridge:
    """Behaves like components/ext_io on an ESP-Prog-2 with nothing on the header.

    GPIO1 and GPIO2 have the ESP-Prog-2's 2.2 kOhm pull-ups, so they read high and measure
    3.3 V when not driven; the other pins float and read as their pull (low without one).
    """

    def __init__(self, gpios=(2, 1, 9, 11, 10, 12, 14, 13), firmware=True):
        self.gpios = list(gpios)
        self.firmware = firmware
        self.config = {g: 0 for g in self.gpios}
        self.edges = {g: 0 for g in self.gpios}
        self.requests = []
        self.serial_number = 'F412FA000001'
        self.idVendor, self.idProduct = 0x303A, 0x1002

    def _level(self, gpio):
        cfg = self.config[gpio]
        mode, pull, high = cfg & 3, cfg & 0x0C, bool(cfg & 0x10)
        if mode == 1:
            return int(high)
        if mode == 2 and not high:
            return 0
        if gpio in (1, 2):
            return 1
        return 1 if pull == 0x04 else 0

    def ctrl_transfer(self, request_type, request, value, index, data_or_length, timeout):
        self.requests.append((request_type, request, value, index))
        dir_in = bool(request_type & 0x80)
        assert request_type & 0x60 == 0x40, 'vendor request'
        if not self.firmware or not 0x50 <= request <= 0x57:
            raise _stall()
        if request == 0x50:
            body = [1, len(self.gpios)]
            for g in self.gpios:
                body += [g, 0x03]
            return array('B', body[:data_or_length])
        if request in (0x51, 0x52, 0x57):
            assert not dir_in and data_or_length is None
        else:
            assert dir_in
        if request == 0x57:
            self.config = {g: 0 for g in self.gpios}
            return 0
        if request == 0x54:
            mask = sum(self._level(g) << g for g in self.gpios)
            return array('B', mask.to_bytes(8, 'little'))
        if index not in self.config:
            raise _stall()
        cfg = self.config[index]
        if request == 0x51:
            if value & ~0x3F or value & 3 == 3 or value & 0x0C == 0x0C:
                raise _stall()
            if value & 0x20 and not cfg & 0x20:
                self.edges[index] = 0
            self.config[index] = value
            return 0
        if request == 0x52:
            if cfg & 3 == 0 or value > 1:
                raise _stall()
            before = self._level(index)
            self.config[index] = (cfg | 0x10) if value else (cfg & ~0x10)
            if cfg & 0x20 and self._level(index) != before:
                self.edges[index] += 1
            return 0
        if request == 0x53:
            return array('B', [self._level(index)])
        if request == 0x55:
            if cfg & 3:
                raise _stall()
            mv = 3300 if index in (1, 2) else 0
            return array('B', [*mv.to_bytes(2, 'little'), *(4095 * mv // 3300).to_bytes(2, 'little'), 1])
        if request == 0x56:
            if not cfg & 0x20:
                raise _stall()
            count = self.edges[index]
            if value & 1:
                self.edges[index] = 0
            return array('B', count.to_bytes(4, 'little'))
        raise AssertionError(request)


@pytest.fixture
def bridge():
    return FakeBridge()


@pytest.fixture
def io(bridge):
    return ExtIO(bridge, aliases={'btn': 11, 'VCC': 10})


def test_info_lists_the_pins(io):
    assert sorted(io.pins) == [1, 2, 9, 10, 11, 12, 13, 14]
    assert io.pins[9] == eub_io.PinInfo(9, output=True, adc=True)


def test_pins_by_gpio_header_name_or_alias(io):
    assert io.gpio(11) == io.gpio('EXT5') == io.gpio('ext5') == io.gpio('BTN') == 11
    with pytest.raises(ValueError, match='not an extension pin'):
        io.gpio(4)
    with pytest.raises(ValueError, match='Unknown pin'):
        io.gpio('EXT3')  # GND


def test_configure_encodes_mode_pull_level_and_counting(io, bridge):
    io.configure('BTN', 'open_drain', 'up', level=1, count_edges=True)
    assert bridge.requests[-1] == (0x40, 0x51, 0x02 | 0x04 | 0x10 | 0x20, 11)
    io.output(12, 0)
    assert bridge.requests[-1] == (0x40, 0x51, 0x01, 12)
    io.input(13, pull='down')
    assert bridge.requests[-1] == (0x40, 0x51, 0x08, 13)


def test_output_and_read_back(io):
    io.output(14, 1)
    assert io.read(14) == 1
    io.write(14, 0)
    assert io.read(14) == 0


def test_open_drain_lets_the_pull_up_win(io):
    io.output('EXT1', 0, open_drain=True)  # GPIO2, 2.2 kOhm pull-up on the ESP-Prog-2
    assert io.read('EXT1') == 0
    io.write('EXT1', 1)
    assert io.read('EXT1') == 1


def test_internal_pulls(io):
    io.input(9, pull='up')
    assert io.read(9) == 1
    io.input(9, pull='down')
    assert io.read(9) == 0


def test_read_all_is_keyed_by_gpio(io):
    io.output(14, 1)
    levels = io.read_all()
    assert levels == {1: 1, 2: 1, 9: 0, 10: 0, 11: 0, 12: 0, 13: 0, 14: 1}


def test_adc(io, bridge):
    reading = io.adc(1, samples=32)
    assert bridge.requests[-1] == (0xC0, 0x55, 32, 1)
    assert reading.millivolts == 3300 and reading.calibrated
    assert reading.volts == pytest.approx(3.3)
    assert io.voltage(1, scale=2.0) == pytest.approx(6.6)
    with pytest.raises(ValueError):
        io.adc(1, samples=0)


def test_adc_on_an_output_is_refused(io):
    io.output(10, 1)
    with pytest.raises(ExtIOError, match='refused to measure GPIO10'):
        io.adc(10)


def test_edge_counting(io):
    io.output(14, 0)
    with pytest.raises(ExtIOError, match='is counting on'):
        io.edges(14)
    io.configure(14, 'output', count_edges=True)
    for level in (1, 0, 1, 0, 1):
        io.write(14, level)
    assert io.edges(14) == 5
    assert io.edges(14, clear=True) == 5
    assert io.edges(14) == 0


def test_write_to_an_input_is_refused(io):
    with pytest.raises(ExtIOError, match='refused to write GPIO11'):
        io.write(11, 1)


def test_leaving_the_with_block_releases_the_pins(bridge):
    with ExtIO(bridge) as io:
        io.output(14, 1)
    assert bridge.requests[-1] == (0x40, 0x57, 0, 0)
    assert bridge.config[14] == 0


def test_stock_firmware_is_reported(bridge):
    bridge.firmware = False
    with pytest.raises(ExtIOError, match='no extension IO'):
        ExtIO(bridge)


def test_open_picks_the_bridge_by_serial_number(monkeypatch):
    a, b = FakeBridge(), FakeBridge()
    b.serial_number = 'F412FA000002'
    monkeypatch.setattr(usb.core, 'find', lambda **kw: iter([a, b]))
    assert ExtIO.open(serial_number='F412FA000002')._dev is b
    with pytest.raises(ExtIOError, match='Several bridges found'):
        ExtIO.open()
    with pytest.raises(ExtIOError, match='No bridge'):
        ExtIO.open(serial_number='nope')


def test_cli(monkeypatch, capsys, bridge):
    monkeypatch.setattr(usb.core, 'find', lambda **kw: iter([bridge]))
    assert main(['output', 'EXT9', '1']) == 0
    assert main(['read', '14']) == 0
    assert capsys.readouterr().out == '1\n'
    assert bridge.config[14] == 0x11  # the setting stays until release
    assert main(['adc', 'EXT2', '--scale', '2']) == 0
    assert capsys.readouterr().out.startswith('6.600 V')
    assert main(['info']) == 0
    assert 'GPIO11  output, adc  (ESP-Prog-2 EXT5)' in capsys.readouterr().out
    assert main(['read', 'EXT3']) == 1
    assert 'Unknown pin' in capsys.readouterr().err
