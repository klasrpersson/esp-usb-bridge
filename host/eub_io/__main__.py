# SPDX-FileCopyrightText: 2026 Klas Persson Signell
# SPDX-License-Identifier: Apache-2.0
"""Read and drive the bridge's extension pins.

The bridge keeps a pin's setting between commands, until ``release`` or until the host
re-enumerates the bridge.
"""

from __future__ import annotations

import argparse
import sys
from typing import Optional, Sequence

from . import ESP_PROG2_HEADER, ExtIO, ExtIOError


def _pin(text: str) -> object:
    return int(text) if text.isdigit() else text


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog='eub-io', description=__doc__.splitlines()[0])
    parser.add_argument('--serial-number', help='USB serial number of the bridge')
    parser.add_argument('--port', help='serial port of the bridge, e.g. /dev/ttyACM0')
    sub = parser.add_subparsers(dest='command', required=True)

    sub.add_parser('info', help='list the extension pins')
    sub.add_parser('port', help="print the bridge's serial port")
    sub.add_parser('release', help='make every pin an input without pulls')
    sub.add_parser('read-all', help='read every pin')

    p = sub.add_parser('read', help='read a pin (GPIO number, EXT<n> or alias)')
    p.add_argument('pin', type=_pin)

    p = sub.add_parser('input', help='make a pin an input')
    p.add_argument('pin', type=_pin)
    p.add_argument('--pull', choices=['none', 'up', 'down'], default='none')
    p.add_argument('--count-edges', action='store_true', help='count edges (see the edges command)')

    p = sub.add_parser('output', help='drive a pin')
    p.add_argument('pin', type=_pin)
    p.add_argument('level', type=int, choices=[0, 1])
    p.add_argument('--open-drain', action='store_true', help='pull low for 0, let go for 1')

    p = sub.add_parser('adc', help='measure the voltage at a pin')
    p.add_argument('pin', type=_pin)
    p.add_argument('--samples', type=int, default=16)
    p.add_argument('--scale', type=float, default=1.0, help='multiply by this, e.g. 2 behind a 1:2 divider')

    p = sub.add_parser('edges', help='edge count of a pin set up with input --count-edges')
    p.add_argument('pin', type=_pin)
    p.add_argument('--clear', action='store_true')

    args = parser.parse_args(argv)
    try:
        io = ExtIO.open(serial_number=args.serial_number, port=args.port, release_on_close=False)
        try:
            return _run(io, args)
        finally:
            io.close()
    except (ExtIOError, ValueError) as exc:
        print(f'eub-io: {exc}', file=sys.stderr)
        return 1


def _run(io: ExtIO, args: argparse.Namespace) -> int:
    cmd = args.command
    if cmd == 'info':
        header = {gpio: n for n, gpio in ESP_PROG2_HEADER.items()}
        print(f'Bridge {io.serial_number}')
        for gpio, info in sorted(io.pins.items()):
            caps = ', '.join(c for c, on in (('output', info.output), ('adc', info.adc)) if on)
            where = f'  (ESP-Prog-2 EXT{header[gpio]})' if gpio in header else ''
            print(f'GPIO{gpio:<3} {caps}{where}')
    elif cmd == 'port':
        port = io.serial_port()
        if port is None:
            print('eub-io: serial port not found', file=sys.stderr)
            return 1
        print(port)
    elif cmd == 'release':
        io.release()
    elif cmd == 'read-all':
        for gpio, level in io.read_all().items():
            print(f'GPIO{gpio:<3} {level}')
    elif cmd == 'read':
        print(io.read(args.pin))
    elif cmd == 'input':
        io.input(args.pin, pull=args.pull, count_edges=args.count_edges)
    elif cmd == 'output':
        io.output(args.pin, args.level, open_drain=args.open_drain)
    elif cmd == 'adc':
        reading = io.adc(args.pin, samples=args.samples)
        note = '' if reading.calibrated else '  (uncalibrated estimate)'
        print(f'{reading.volts * args.scale:.3f} V  (raw {reading.raw}){note}')
    elif cmd == 'edges':
        print(io.edges(args.pin, clear=args.clear))
    return 0


if __name__ == '__main__':
    sys.exit(main())
