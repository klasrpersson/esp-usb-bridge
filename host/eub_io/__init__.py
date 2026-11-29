# SPDX-FileCopyrightText: 2026 Klas Persson Signell
# SPDX-License-Identifier: Apache-2.0
"""Read and drive the extension pins of an ESP USB Bridge (e.g. an ESP-Prog-2) over USB.

The bridge firmware must be built with ``CONFIG_EXT_IO_ENABLE`` (``components/ext_io``;
on by default for the ESP-Prog-2). The pins are reached with vendor control requests on
endpoint 0, so the serial port, JTAG and mass storage keep working at the same time.

Example::

    from eub_io import ExtIO

    with ExtIO.open(aliases={'BTN': 11, 'VCC': 10}) as io:
        io.output('BTN', 0, open_drain=True)   # press the button
        io.output('BTN', 1, open_drain=True)   # release it
        print(io.voltage('VCC', scale=2.0))    # through a 10k/10k divider

Pins are GPIO numbers, ``EXT<n>`` for pin n of the ESP-Prog-2 extension header, or names
given in ``aliases``. Leaving the ``with`` block returns every pin to high impedance.
"""

from __future__ import annotations

import errno
import os
from dataclasses import dataclass
from typing import Any, Mapping, Optional, Union

import usb.core
import usb.util

__all__ = [
    'AdcReading',
    'BRIDGE_PID',
    'ESP_PROG2_HEADER',
    'ESPRESSIF_VID',
    'ExtIO',
    'ExtIOError',
    'PinInfo',
]

ESPRESSIF_VID = 0x303A
BRIDGE_PID = 0x1002
PROTOCOL_VERSION = 1

# Vendor requests (components/ext_io/include/ext_io.h)
REQ_INFO = 0x50
REQ_CONFIG = 0x51
REQ_WRITE = 0x52
REQ_READ = 0x53
REQ_READ_ALL = 0x54
REQ_ADC = 0x55
REQ_EDGES = 0x56
REQ_RELEASE = 0x57

_IN = 0xC0  # vendor request to the device, device to host
_OUT = 0x40  # vendor request to the device, host to device

MODES = {'input': 0x00, 'output': 0x01, 'open_drain': 0x02}
PULLS = {'none': 0x00, 'up': 0x04, 'down': 0x08}
LEVEL_HIGH = 0x10
COUNT_EDGES = 0x20

CAP_OUTPUT = 0x01
CAP_ADC = 0x02
ADC_CALIBRATED = 0x01

# ESP-Prog-2 extension header J2: header pin -> GPIO (pins 3 and 7 are GND, 11 is 5 V, 12 is 3.3 V)
ESP_PROG2_HEADER = {1: 2, 2: 1, 4: 9, 5: 11, 6: 10, 8: 12, 9: 14, 10: 13}

Pin = Union[int, str]


class ExtIOError(Exception):
    """The bridge was not found, or it refused or failed a request."""


@dataclass(frozen=True)
class PinInfo:
    gpio: int
    output: bool  # can drive the pin
    adc: bool  # can measure the pin


@dataclass(frozen=True)
class AdcReading:
    millivolts: int  # at the pin (0 to about 3100 mV)
    raw: int  # averaged conversion result
    calibrated: bool  # False: millivolts is a nominal estimate (no calibration eFuses)

    @property
    def volts(self) -> float:
        return self.millivolts / 1000.0


def _usb_serial_of_port(port: str) -> str:
    from serial.tools import list_ports

    device = os.path.realpath(port)
    for info in list_ports.comports():
        if os.path.realpath(info.device) == device and info.serial_number:
            return info.serial_number
    raise ExtIOError(f'No USB device found for serial port {port}')


def _serial_number(device: Any) -> Optional[str]:
    try:
        return device.serial_number
    except (usb.core.USBError, ValueError):  # no permission to read string descriptors
        return None


class ExtIO:
    """Extension pins of one bridge. Create it with :meth:`open`."""

    def __init__(
        self,
        device: Any,
        aliases: Optional[Mapping[str, int]] = None,
        timeout_ms: int = 1000,
        release_on_close: bool = True,
    ) -> None:
        self._dev = device
        self._timeout = timeout_ms
        self._release_on_close = release_on_close
        self._aliases = {f'EXT{n}': gpio for n, gpio in ESP_PROG2_HEADER.items()}
        self._aliases.update({name.upper(): gpio for name, gpio in (aliases or {}).items()})
        self._pins = self._read_info()

    @classmethod
    def open(
        cls,
        serial_number: Optional[str] = None,
        port: Optional[str] = None,
        vid: int = ESPRESSIF_VID,
        pid: int = BRIDGE_PID,
        **kwargs: Any,
    ) -> 'ExtIO':
        """Open the bridge with this USB serial number, or the one that owns serial ``port``
        (e.g. ``/dev/ttyACM0``, needs pyserial). Without either, there must be just one bridge."""
        if port is not None:
            serial_number = _usb_serial_of_port(port)
        try:
            devices = list(usb.core.find(find_all=True, idVendor=vid, idProduct=pid))
        except usb.core.NoBackendError as exc:
            raise ExtIOError('libusb not found; install it (e.g. apt install libusb-1.0-0)') from exc
        if serial_number is not None:
            devices = [d for d in devices if _serial_number(d) == serial_number]
        if not devices:
            which = f' with serial number {serial_number}' if serial_number else ''
            raise ExtIOError(f'No bridge {vid:04x}:{pid:04x}{which} found')
        if len(devices) > 1:
            serials = ', '.join(str(_serial_number(d)) for d in devices)
            raise ExtIOError(f'Several bridges found ({serials}); pass serial_number or port')
        return cls(devices[0], **kwargs)

    # Context manager: release the pins and the USB handle on exit.

    def __enter__(self) -> 'ExtIO':
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def close(self) -> None:
        try:
            if self._release_on_close:
                self.release()
        finally:
            if isinstance(self._dev, usb.core.Device):
                usb.util.dispose_resources(self._dev)

    # Discovery

    @property
    def pins(self) -> dict[int, PinInfo]:
        """The pins this bridge lets the host use, by GPIO number."""
        return dict(self._pins)

    @property
    def serial_number(self) -> Optional[str]:
        return _serial_number(self._dev)

    def serial_port(self) -> Optional[str]:
        """The bridge's serial port to the target (e.g. ``/dev/ttyACM0``), found via pyserial."""
        from serial.tools import list_ports

        sn = self.serial_number
        for info in list_ports.comports():
            if info.vid == self._dev.idVendor and info.pid == self._dev.idProduct and info.serial_number == sn:
                return info.device
        return None

    def gpio(self, pin: Pin) -> int:
        """GPIO number of a pin given as a number, ``EXT<n>`` or an alias."""
        if isinstance(pin, str):
            key = pin.strip().upper()
            if key not in self._aliases:
                raise ValueError(f'Unknown pin {pin!r}; known names: {", ".join(sorted(self._aliases))}')
            gpio = self._aliases[key]
        else:
            gpio = int(pin)
        if gpio not in self._pins:
            raise ValueError(f'GPIO{gpio} is not an extension pin; available: {sorted(self._pins)}')
        return gpio

    # Configuration

    def configure(
        self,
        pin: Pin,
        mode: str = 'input',
        pull: str = 'none',
        level: int = 0,
        count_edges: bool = False,
    ) -> None:
        """Set a pin's mode ('input', 'output' or 'open_drain'), pull ('none', 'up' or 'down'),
        initial output level and whether its edges are counted (see :meth:`edges`)."""
        gpio = self.gpio(pin)
        if mode not in MODES:
            raise ValueError(f'mode must be one of {", ".join(MODES)}')
        if pull not in PULLS:
            raise ValueError(f'pull must be one of {", ".join(PULLS)}')
        if mode != 'input' and not self._pins[gpio].output:
            raise ValueError(f'GPIO{gpio} cannot be an output')
        value = MODES[mode] | PULLS[pull] | (LEVEL_HIGH if level else 0) | (COUNT_EDGES if count_edges else 0)
        self._out(REQ_CONFIG, value, gpio, f'configure GPIO{gpio} as {mode}')

    def input(self, pin: Pin, pull: str = 'none', count_edges: bool = False) -> None:
        """Make a pin an input (high impedance unless a pull is given)."""
        self.configure(pin, 'input', pull, count_edges=count_edges)

    def output(self, pin: Pin, level: int, open_drain: bool = False) -> None:
        """Drive a pin. Open drain pulls low for 0 and lets go for 1."""
        self.configure(pin, 'open_drain' if open_drain else 'output', level=level)

    def release(self) -> None:
        """Return every pin to input without pulls and stop edge counting."""
        self._out(REQ_RELEASE, 0, 0, 'release the pins')

    # Use

    def write(self, pin: Pin, level: int) -> None:
        """Change the level of a pin that is already an output."""
        gpio = self.gpio(pin)
        self._out(REQ_WRITE, 1 if level else 0, gpio, f'write GPIO{gpio} (is it an output?)')

    def read(self, pin: Pin) -> int:
        """Level at the pin: 0 or 1 (for outputs, the actual pin level)."""
        gpio = self.gpio(pin)
        return self._in(REQ_READ, 0, gpio, 1, f'read GPIO{gpio}')[0]

    def read_all(self) -> dict[int, int]:
        """Levels of all extension pins, read at the same moment, by GPIO number."""
        mask = int.from_bytes(self._in(REQ_READ_ALL, 0, 0, 8, 'read all pins'), 'little')
        return {gpio: (mask >> gpio) & 1 for gpio in sorted(self._pins)}

    def adc(self, pin: Pin, samples: int = 16) -> AdcReading:
        """Measure the voltage at an input pin (average of ``samples``, 1-256).
        Pulls are off during the measurement. Range about 0-3.1 V."""
        gpio = self.gpio(pin)
        if not self._pins[gpio].adc:
            raise ValueError(f'GPIO{gpio} has no ADC channel')
        if not 1 <= samples <= 256:
            raise ValueError('samples must be 1-256')
        data = self._in(REQ_ADC, samples, gpio, 5, f'measure GPIO{gpio} (is it an input?)')
        return AdcReading(
            millivolts=int.from_bytes(data[0:2], 'little'),
            raw=int.from_bytes(data[2:4], 'little'),
            calibrated=bool(data[4] & ADC_CALIBRATED),
        )

    def voltage(self, pin: Pin, scale: float = 1.0, samples: int = 16) -> float:
        """Voltage in volts, multiplied by ``scale`` (e.g. 2.0 behind a 1:2 divider)."""
        return self.adc(pin, samples).volts * scale

    def edges(self, pin: Pin, clear: bool = False) -> int:
        """Rising plus falling edges since counting started or was last cleared.
        The pin must be configured with ``count_edges=True``."""
        gpio = self.gpio(pin)
        data = self._in(REQ_EDGES, 1 if clear else 0, gpio, 4, f'read the edge count of GPIO{gpio} (is counting on?)')
        return int.from_bytes(data, 'little')

    # USB

    def _read_info(self) -> dict[int, PinInfo]:
        try:
            data = self._in(REQ_INFO, 0, 0, 64, 'read the pin list')
        except ExtIOError as exc:
            raise ExtIOError(
                'The bridge has no extension IO (firmware without CONFIG_EXT_IO_ENABLE, '
                'e.g. stock esp-usb-bridge, or no pins configured)'
            ) from exc
        if len(data) < 2 or data[0] != PROTOCOL_VERSION:
            raise ExtIOError(f'Unsupported extension IO protocol {data[0] if data else "?"}')
        count = data[1]
        pins = {}
        for i in range(count):
            gpio, caps = data[2 + 2 * i], data[3 + 2 * i]
            pins[gpio] = PinInfo(gpio, bool(caps & CAP_OUTPUT), bool(caps & CAP_ADC))
        return pins

    def _in(self, request: int, value: int, index: int, length: int, what: str) -> bytes:
        try:
            data = self._dev.ctrl_transfer(_IN, request, value, index, length, self._timeout)
        except usb.core.USBError as exc:
            raise self._error(exc, what) from exc
        data = bytes(data)
        if request != REQ_INFO and len(data) != length:
            raise ExtIOError(f'Short reply ({len(data)} of {length} bytes) to {what}')
        return data

    def _out(self, request: int, value: int, index: int, what: str) -> None:
        try:
            self._dev.ctrl_transfer(_OUT, request, value, index, None, self._timeout)
        except usb.core.USBError as exc:
            raise self._error(exc, what) from exc

    @staticmethod
    def _error(exc: usb.core.USBError, what: str) -> ExtIOError:
        if exc.errno == errno.EPIPE:  # stall: the bridge refused the request
            return ExtIOError(f'The bridge refused to {what}')
        if exc.errno == errno.EACCES:
            return ExtIOError(f'No permission to use the bridge (udev rule for {ESPRESSIF_VID:04x}:{BRIDGE_PID:04x}?)')
        return ExtIOError(f'USB error trying to {what}: {exc}')
