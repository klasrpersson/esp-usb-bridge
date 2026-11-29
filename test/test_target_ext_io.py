# SPDX-FileCopyrightText: 2026 Klas Persson Signell
# SPDX-License-Identifier: Apache-2.0
"""Hardware target test for the extension IO (eub_ext_io).

Needs an ESP-Prog-2 with nothing connected to the extension header J2. It relies on the
ESP-Prog-2's own 2.2 kOhm pull-ups on GPIO1 and GPIO2 (header pins 2 and 1).
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'host'))

from eub_io import REQ_CONFIG, ExtIO, ExtIOError  # noqa: E402

FLOATING = 14  # header pin 9, nothing on it


@pytest.fixture
def io(eub_port: str):
    with ExtIO.open(port=eub_port) as bridge:
        yield bridge


def test_lists_the_header_pins(io: ExtIO) -> None:
    assert sorted(io.pins) == [1, 2, 9, 10, 11, 12, 13, 14]
    assert all(p.output and p.adc for p in io.pins.values())


def test_drive_and_read_back(io: ExtIO) -> None:
    io.output(FLOATING, 1)
    assert io.read(FLOATING) == 1
    io.write(FLOATING, 0)
    assert io.read(FLOATING) == 0


def test_internal_pulls(io: ExtIO) -> None:
    io.input(FLOATING, pull='up')
    assert io.read(FLOATING) == 1
    io.input(FLOATING, pull='down')
    assert io.read(FLOATING) == 0


def test_open_drain_against_the_external_pull_up(io: ExtIO) -> None:
    io.output(2, 0, open_drain=True)
    assert io.read(2) == 0
    io.write(2, 1)
    assert io.read(2) == 1


def test_adc_measures_the_pull_up(io: ExtIO) -> None:
    reading = io.adc(1, samples=64)
    assert reading.millivolts > 2900, reading


def test_edge_counting(io: ExtIO) -> None:
    io.configure(FLOATING, 'output', count_edges=True)
    for _ in range(5):
        io.write(FLOATING, 1)
        io.write(FLOATING, 0)
    assert io.edges(FLOATING, clear=True) == 10
    assert io.edges(FLOATING) == 0


def test_bridge_pins_and_inputs_are_refused(io: ExtIO) -> None:
    with pytest.raises(ExtIOError, match='refused'):
        io._out(REQ_CONFIG, 1, 4, 'drive TMS')  # JTAG TMS: not an extension pin
    io.release()
    with pytest.raises(ExtIOError, match='refused'):
        io.write(FLOATING, 1)  # an input after release
