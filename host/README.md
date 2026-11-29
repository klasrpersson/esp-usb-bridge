# eub-io: the bridge's extension pins over USB

A Python library and command line for the extension IO of the ESP USB Bridge firmware
(`components/ext_io`). A test script can read, drive and measure the bridge's spare GPIOs,
for example the ESP-Prog-2's extension header J2, while the bridge's serial port flashes
the target.

The pins use vendor control requests on USB endpoint 0, so the serial port, JTAG and
mass storage keep working alongside them. The ESP32-S2/S3 has no USB endpoint free for a
second serial port.

## Firmware

Extension IO is on by default when building for the ESP-Prog-2:

```bash
export SDKCONFIG_DEFAULTS="sdkconfig.defaults;sdkconfig.defaults.esp32s3;sdkconfig.defaults.esp_prog2"
idf.py set-target esp32s3
idf.py build
```

Flash it as described in the main README, under "Updating Bridge Firmware". The
ESP-Prog-2's factory firmware predates that magic-baud switch, so the first time, hold the
**ESP32-S3 Boot** button next to the module while plugging in USB. The *Boot* and *Reset*
buttons by the PROG header drive the target, not the bridge. Then:

```bash
idf.py merge-bin -o bridge_merged.bin
esptool --chip esp32s3 -p /dev/ttyACM0 --before no-reset --after watchdog-reset \
    write-flash 0x0 build/bridge_merged.bin
```

The watchdog reset starts the new firmware; after the button, an RTS reset can leave the
chip in download mode. Later updates need no buttons. For other boards, enable *Extension IO over USB* in `idf.py menuconfig` and list the GPIOs the host
may use. The firmware refuses a list that includes GPIOs the bridge uses itself (UART,
BOOT, RST, JTAG, LEDs, USB).

## Install

```bash
pip install "eub-io[serial] @ git+https://github.com/klasrpersson/esp-usb-bridge#subdirectory=host"
# or, from a clone:
pip install -e "host[serial]"
```

It needs libusb 1.0 (`apt install libusb-1.0-0`). On Linux, the user needs access to the USB
device. OpenOCD's udev rules (`60-openocd.rules`) already cover `303a:1002`. Without them,
add a rule like this one:

```
SUBSYSTEM=="usb", ATTRS{idVendor}=="303a", ATTRS{idProduct}=="1002", MODE="0660", GROUP="plugdev", TAG+="uaccess"
```

Windows is untested. It should work through the WinUSB driver the bridge's JTAG interface
already gets, but not while OpenOCD has the bridge open.

## ESP-Prog-2 extension header J2

| Pin | GPIO | Name in eub-io | Note                                                |
| --- | ---- | -------------- | --------------------------------------------------- |
| 1   | 2    | `EXT1`         | 2.2 kΩ pull-up to 3.3 V on the ESP-Prog-2 (I2C SDA) |
| 2   | 1    | `EXT2`         | 2.2 kΩ pull-up to 3.3 V on the ESP-Prog-2 (I2C SCL) |
| 3   | -    |                | GND                                                 |
| 4   | 9    | `EXT4`         |                                                     |
| 5   | 11   | `EXT5`         |                                                     |
| 6   | 10   | `EXT6`         |                                                     |
| 7   | -    |                | GND                                                 |
| 8   | 12   | `EXT8`         |                                                     |
| 9   | 14   | `EXT9`         |                                                     |
| 10  | 13   | `EXT10`        |                                                     |
| 11  | -    |                | 5 V output of the ESP-Prog-2                        |
| 12  | -    |                | 3.3 V output of the ESP-Prog-2                      |

The pins are 3.3 V logic, with a 3.6 V absolute maximum, and are not 5 V tolerant. Every
pin can be an output and can be measured: GPIO1-10 are on ADC1, GPIO11-14 on ADC2.

## Python

```python
from eub_io import ExtIO

# GPIO numbers, EXT<n> header names, or your own names:
PINS = {"BTN": 11, "VCC": 10}

with ExtIO.open(aliases=PINS) as io:  # or ExtIO.open(port='/dev/ttyACM0')
    print(io.serial_port())  # the bridge's serial port, e.g. for esptool
    io.output("BTN", 0, open_drain=True)  # pull low
    io.output("BTN", 1, open_drain=True)  # let go
    print(io.read("BTN"))  # 0 or 1
    print(io.voltage("VCC", scale=2.0))  # volts, behind a 1:2 divider
    io.input("EXT8", count_edges=True)
    ...
    print(io.edges("EXT8", clear=True))  # edges since counting started
# leaving the block makes every pin high impedance again
```

| Method                                                    | Does                                                                                                                                |
| --------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------- |
| `ExtIO.open(serial_number=None, port=None, aliases=None)` | opens the bridge with this USB serial number, or the one that owns serial port `port`. With neither, there must be only one bridge. |
| `input(pin, pull='none', count_edges=False)`              | makes the pin an input; `pull` is `'none'`, `'up'` or `'down'` (the internal ~45 kΩ)                                                |
| `output(pin, level, open_drain=False)`                    | drives the pin; the level is set before the driver turns on, so there's no glitch                                                   |
| `configure(pin, mode, pull, level, count_edges)`          | all of the above in one call; `mode` is `'input'`, `'output'` or `'open_drain'`                                                     |
| `write(pin, level)`                                       | changes the level of an output                                                                                                      |
| `read(pin)`                                               | level at the pin; for outputs, the actual level, so another driver shows                                                            |
| `read_all()`                                              | every pin at the same moment, as `{gpio: level}`                                                                                    |
| `adc(pin, samples=16)`                                    | `AdcReading(millivolts, raw, calibrated)` for an input pin, range about 0-3.1 V                                                     |
| `voltage(pin, scale=1.0, samples=16)`                     | volts × `scale`                                                                                                                     |
| `edges(pin, clear=False)`                                 | rising plus falling edges counted on a pin set up with `count_edges=True`                                                           |
| `release()`                                               | makes every pin an input without pulls and stops counting                                                                           |
| `pins`, `serial_number`, `serial_port()`                  | what the bridge offers, and which one it is                                                                                         |

Errors raise `ExtIOError`: no bridge, stock firmware, or a refused request such as
writing to an input. A wrong pin name or argument raises `ValueError`.

## Command line

```bash
eub-io info                      # pins and what they can do
eub-io port                      # the bridge's serial port
eub-io output EXT5 0 --open-drain
eub-io read EXT5
eub-io adc EXT6 --scale 2        # e.g. 3.301 V
eub-io input EXT8 --count-edges
eub-io edges EXT8 --clear
eub-io release
```

`--port /dev/ttyACM0` or `--serial-number ...` chooses the bridge when there are several.
A pin keeps its setting between commands.

## Behaviour

- At power-up, and whenever the host enumerates the bridge, every pin is an input
  without pulls (high impedance). So is every pin after `release()` and at the end of a
  `with` block.
- The ADC uses 12 dB attenuation and the chip's eFuse calibration. Pulls are off while it
  measures, and the pin's setting comes back afterwards. Measuring an output is refused.
- Each call is one USB control transfer, roughly a millisecond. That's fine for levels and
  voltages, but too slow to sample serial data. Use edge counting to see whether a line is
  active. Don't count edges on a pin that floats, since noise makes interrupts.

## Protocol

Vendor requests to the device: `bmRequestType` 0xC0 for IN, 0x40 for OUT. OUT requests
have no data stage. The bridge stalls a request it can't carry out.

| bRequest      | Dir | wValue                                                                                          | wIndex | Reply                                                                        |
| ------------- | --- | ----------------------------------------------------------------------------------------------- | ------ | ---------------------------------------------------------------------------- |
| 0x50 INFO     | IN  |                                                                                                 |        | version (1), count, then `gpio, caps` per pin (caps bit 0 output, bit 1 ADC) |
| 0x51 CONFIG   | OUT | bits 0-1 mode (0 input, 1 output, 2 open drain), 2 pull-up, 3 pull-down, 4 level, 5 count edges | GPIO   |                                                                              |
| 0x52 WRITE    | OUT | level                                                                                           | GPIO   |                                                                              |
| 0x53 READ     | IN  |                                                                                                 | GPIO   | level (1 byte)                                                               |
| 0x54 READ_ALL | IN  |                                                                                                 |        | bit n = GPIO n (8 bytes, little endian)                                      |
| 0x55 ADC      | IN  | samples (1-256, 0 = 16)                                                                         | GPIO   | mV (u16), raw (u16), flags (bit 0 calibrated)                                |
| 0x56 EDGES    | IN  | bit 0: clear                                                                                    | GPIO   | count (u32)                                                                  |
| 0x57 RELEASE  | OUT |                                                                                                 |        |                                                                              |

## Tests

```bash
pip install -e "host[serial,test]"
pytest host/tests                                    # against a simulated bridge
pytest test/test_target_ext_io.py --port /dev/ttyACM0  # ESP-Prog-2, nothing on J2; flashes build/bridge_merged.bin first
```
