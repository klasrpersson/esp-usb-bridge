/*
 * SPDX-FileCopyrightText: 2026 Klas Persson Signell
 *
 * SPDX-License-Identifier: Apache-2.0
 */

/*
 * Extension IO: lets the host read and drive spare GPIOs of the bridge (e.g. the
 * ESP-Prog-2 extension header) over USB, for test fixtures.
 *
 * The host talks to it with vendor control requests on endpoint 0, so no USB endpoint or
 * interface is added (the ESP32-S2/S3 have no IN endpoint left). bmRequestType is
 * vendor/device: 0xC0 for IN requests, 0x40 for OUT requests. OUT requests carry no data
 * stage. A request the bridge cannot carry out (unknown pin, wrong mode, ...) is stalled.
 *
 * Only the GPIOs listed in CONFIG_EXT_IO_GPIOS can be used. At start-up and whenever the
 * host (re)enumerates the bridge, every pin is an input without pulls (high impedance).
 */

#pragma once

#include <stdbool.h>
#include <stdint.h>
#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

#define EXT_IO_PROTOCOL_VERSION  1

/* Requests (bRequest). The JTAG probe uses 0-3 and the MS OS 2.0 descriptor 0x20. */
#define EXT_IO_REQ_INFO      0x50  /* IN:  version, pin count, then {gpio, caps} per pin */
#define EXT_IO_REQ_CONFIG    0x51  /* OUT: wIndex = gpio, wValue = EXT_IO_MODE_* | EXT_IO_PULL_* | flags */
#define EXT_IO_REQ_WRITE     0x52  /* OUT: wIndex = gpio, wValue = level (0 or 1); output pins only */
#define EXT_IO_REQ_READ      0x53  /* IN:  wIndex = gpio -> level (1 byte) */
#define EXT_IO_REQ_READ_ALL  0x54  /* IN:  bit n = level of GPIO n, 64-bit little endian (8 bytes) */
#define EXT_IO_REQ_ADC       0x55  /* IN:  wIndex = gpio, wValue = samples (1-256, 0 = 16)
                                    *      -> mV (u16), raw average (u16), EXT_IO_ADC_* flags (u8) */
#define EXT_IO_REQ_EDGES     0x56  /* IN:  wIndex = gpio, wValue bit 0 = clear after reading
                                    *      -> edge count (u32); pins configured with EXT_IO_COUNT_EDGES */
#define EXT_IO_REQ_RELEASE   0x57  /* OUT: every pin back to input without pulls */

#define EXT_IO_REQ_FIRST     EXT_IO_REQ_INFO
#define EXT_IO_REQ_LAST      EXT_IO_REQ_RELEASE

/* EXT_IO_REQ_CONFIG wValue */
#define EXT_IO_MODE_MASK        0x0003
#define EXT_IO_MODE_INPUT       0x0000
#define EXT_IO_MODE_OUTPUT      0x0001  /* push-pull */
#define EXT_IO_MODE_OPEN_DRAIN  0x0002  /* drives low, floats high */
#define EXT_IO_PULL_MASK        0x000C
#define EXT_IO_PULL_NONE        0x0000
#define EXT_IO_PULL_UP          0x0004
#define EXT_IO_PULL_DOWN        0x0008
#define EXT_IO_LEVEL_HIGH       0x0010  /* output level, set before the output is switched on */
#define EXT_IO_COUNT_EDGES      0x0020  /* count rising and falling edges */
#define EXT_IO_CONFIG_MASK      0x003F

/* Pin capabilities in the EXT_IO_REQ_INFO response */
#define EXT_IO_CAP_OUTPUT       0x01
#define EXT_IO_CAP_ADC          0x02

/* Flags in the EXT_IO_REQ_ADC response */
#define EXT_IO_ADC_CALIBRATED   0x01    /* mV from the chip's eFuse calibration, else a nominal estimate */

/**
 * @brief Set up the pins from CONFIG_EXT_IO_GPIOS as inputs without pulls
 *
 * @param reserved_gpios Bit mask of GPIOs the bridge itself uses; listing one of them is an error.
 * @return ESP_OK, also when the feature is disabled; an error if the pin list is invalid
 *         (the feature then stays off).
 */
esp_err_t ext_io_init(uint64_t reserved_gpios);

/** @brief True if bRequest is one of the EXT_IO_REQ_* requests */
bool ext_io_is_request(uint8_t request);

/**
 * @brief Carry out a request
 *
 * @param request   bRequest
 * @param dir_in    true for a device-to-host request
 * @param value     wValue
 * @param index     wIndex
 * @param[out] data Response for IN requests (valid until the next call)
 * @param[out] len  Response length
 * @return false if the request must be stalled
 */
bool ext_io_handle_request(uint8_t request, bool dir_in, uint16_t value, uint16_t index,
                           const uint8_t **data, uint16_t *len);

/** @brief Return every pin to input without pulls and stop edge counting */
void ext_io_release_all(void);

#ifdef __cplusplus
}
#endif
