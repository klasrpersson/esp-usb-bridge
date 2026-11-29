/*
 * SPDX-FileCopyrightText: 2026 Klas Persson Signell
 *
 * SPDX-License-Identifier: Apache-2.0
 */

#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>

#include "sdkconfig.h"
#include "esp_bit_defs.h"
#include "esp_idf_version.h"
#include "esp_log.h"
#include "driver/gpio.h"
#include "esp_adc/adc_oneshot.h"
#include "esp_adc/adc_cali.h"
#include "esp_adc/adc_cali_scheme.h"
#include "soc/soc_caps.h"

#include "ext_io.h"

static const char *TAG = "ext_io";

#define EXT_IO_MAX_PINS         16
#define EXT_IO_DEFAULT_SAMPLES  16
#define EXT_IO_MAX_SAMPLES      256

#if ESP_IDF_VERSION >= ESP_IDF_VERSION_VAL(5, 2, 0)
#define EXT_IO_ADC_ATTEN        ADC_ATTEN_DB_12
#else
#define EXT_IO_ADC_ATTEN        ADC_ATTEN_DB_11
#endif
/* Nominal top of the range at 12 dB attenuation, for chips without calibration eFuses */
#define EXT_IO_ADC_NOMINAL_MV   3100
#define EXT_IO_ADC_MAX_RAW      ((1 << SOC_ADC_RTC_MAX_BITWIDTH) - 1)

typedef struct {
    uint8_t gpio;
    uint8_t caps;
    uint16_t config;        /* last accepted EXT_IO_REQ_CONFIG value */
    bool isr_added;
    atomic_uint edges;
} ext_io_pin_t;

static ext_io_pin_t s_pins[EXT_IO_MAX_PINS];
static size_t s_pin_count;
static bool s_isr_service;
static adc_oneshot_unit_handle_t s_adc[SOC_ADC_PERIPH_NUM];
static adc_cali_handle_t s_cali[SOC_ADC_PERIPH_NUM];
static bool s_cali_tried[SOC_ADC_PERIPH_NUM];
static uint8_t s_response[2 + 2 * EXT_IO_MAX_PINS];

static void edge_isr(void *arg)
{
    ext_io_pin_t *pin = arg;
    atomic_fetch_add_explicit(&pin->edges, 1, memory_order_relaxed);
}

static ext_io_pin_t *find_pin(uint16_t gpio)
{
    for (size_t i = 0; i < s_pin_count; i++) {
        if (s_pins[i].gpio == gpio) {
            return &s_pins[i];
        }
    }
    return NULL;
}

static bool is_output(const ext_io_pin_t *pin)
{
    return (pin->config & EXT_IO_MODE_MASK) != EXT_IO_MODE_INPUT;
}

static esp_err_t apply_config(ext_io_pin_t *pin, uint16_t config)
{
    const uint16_t mode = config & EXT_IO_MODE_MASK;
    const uint16_t pull = config & EXT_IO_PULL_MASK;
    const bool count = config & EXT_IO_COUNT_EDGES;

    if ((config & ~EXT_IO_CONFIG_MASK) || mode > EXT_IO_MODE_OPEN_DRAIN ||
            pull == (EXT_IO_PULL_UP | EXT_IO_PULL_DOWN)) {
        return ESP_ERR_INVALID_ARG;
    }
    if (mode != EXT_IO_MODE_INPUT && !(pin->caps & EXT_IO_CAP_OUTPUT)) {
        return ESP_ERR_NOT_SUPPORTED;
    }
    if (count && !s_isr_service) {
        const esp_err_t ret = gpio_install_isr_service(0);
        if (ret != ESP_OK && ret != ESP_ERR_INVALID_STATE) {  /* INVALID_STATE: already installed */
            return ret;
        }
        s_isr_service = true;
    }

    /* Level first, so an output starts at the requested level without a glitch. */
    if (mode != EXT_IO_MODE_INPUT) {
        gpio_set_level(pin->gpio, (config & EXT_IO_LEVEL_HIGH) ? 1 : 0);
    }

    /* Outputs keep their input enabled, so a read returns the actual pin level. */
    gpio_mode_t gpio_mode = GPIO_MODE_INPUT;
    if (mode == EXT_IO_MODE_OUTPUT) {
        gpio_mode = GPIO_MODE_INPUT_OUTPUT;
    } else if (mode == EXT_IO_MODE_OPEN_DRAIN) {
        gpio_mode = GPIO_MODE_INPUT_OUTPUT_OD;
    }
    const gpio_config_t io = {
        .pin_bit_mask = BIT64(pin->gpio),
        .mode = gpio_mode,
        .pull_up_en = pull == EXT_IO_PULL_UP ? GPIO_PULLUP_ENABLE : GPIO_PULLUP_DISABLE,
        .pull_down_en = pull == EXT_IO_PULL_DOWN ? GPIO_PULLDOWN_ENABLE : GPIO_PULLDOWN_DISABLE,
        .intr_type = count ? GPIO_INTR_ANYEDGE : GPIO_INTR_DISABLE,
    };
    esp_err_t ret = gpio_config(&io);
    if (ret != ESP_OK) {
        return ret;
    }

    if (count && !pin->isr_added) {
        atomic_store(&pin->edges, 0);
        ret = gpio_isr_handler_add(pin->gpio, edge_isr, pin);
        if (ret != ESP_OK) {
            gpio_set_intr_type(pin->gpio, GPIO_INTR_DISABLE);
            return ret;
        }
        pin->isr_added = true;
    } else if (!count && pin->isr_added) {
        gpio_isr_handler_remove(pin->gpio);
        pin->isr_added = false;
    }

    pin->config = config;
    return ESP_OK;
}

void ext_io_release_all(void)
{
    for (size_t i = 0; i < s_pin_count; i++) {
        if (apply_config(&s_pins[i], EXT_IO_MODE_INPUT) != ESP_OK) {
            ESP_LOGW(TAG, "Could not release GPIO%u", s_pins[i].gpio);
        }
    }
}

static adc_cali_handle_t adc_calibration(adc_unit_t unit)
{
    if (!s_cali_tried[unit]) {
        s_cali_tried[unit] = true;
        esp_err_t ret = ESP_ERR_NOT_SUPPORTED;
#if ADC_CALI_SCHEME_CURVE_FITTING_SUPPORTED
        const adc_cali_curve_fitting_config_t cfg = {
            .unit_id = unit,
            .atten = EXT_IO_ADC_ATTEN,
            .bitwidth = ADC_BITWIDTH_DEFAULT,
        };
        ret = adc_cali_create_scheme_curve_fitting(&cfg, &s_cali[unit]);
#elif ADC_CALI_SCHEME_LINE_FITTING_SUPPORTED
        const adc_cali_line_fitting_config_t cfg = {
            .unit_id = unit,
            .atten = EXT_IO_ADC_ATTEN,
            .bitwidth = ADC_BITWIDTH_DEFAULT,
        };
        ret = adc_cali_create_scheme_line_fitting(&cfg, &s_cali[unit]);
#endif
        if (ret != ESP_OK) {
            ESP_LOGW(TAG, "No ADC%d calibration (%s); voltages are nominal estimates", unit + 1, esp_err_to_name(ret));
            s_cali[unit] = NULL;
        }
    }
    return s_cali[unit];
}

/* Averages `samples` conversions. The pin is analog (no pulls) during the measurement and
 * gets its digital configuration back afterwards. */
static bool read_adc(ext_io_pin_t *pin, uint16_t samples, uint16_t *len)
{
    adc_unit_t unit;
    adc_channel_t channel;

    if (!(pin->caps & EXT_IO_CAP_ADC) || is_output(pin) ||
            adc_oneshot_io_to_channel(pin->gpio, &unit, &channel) != ESP_OK) {
        return false;
    }
    if (!s_adc[unit]) {
        const adc_oneshot_unit_init_cfg_t unit_cfg = { .unit_id = unit };
        if (adc_oneshot_new_unit(&unit_cfg, &s_adc[unit]) != ESP_OK) {
            s_adc[unit] = NULL;
            return false;
        }
    }
    const adc_oneshot_chan_cfg_t chan_cfg = { .atten = EXT_IO_ADC_ATTEN, .bitwidth = ADC_BITWIDTH_DEFAULT };
    if (adc_oneshot_config_channel(s_adc[unit], channel, &chan_cfg) != ESP_OK) {
        apply_config(pin, pin->config);
        return false;
    }

    if (samples == 0) {
        samples = EXT_IO_DEFAULT_SAMPLES;
    } else if (samples > EXT_IO_MAX_SAMPLES) {
        samples = EXT_IO_MAX_SAMPLES;
    }
    int32_t sum = 0;
    bool ok = true;
    for (uint16_t i = 0; i < samples && ok; i++) {
        int raw;
        ok = adc_oneshot_read(s_adc[unit], channel, &raw) == ESP_OK;
        sum += raw;
    }
    apply_config(pin, pin->config);
    if (!ok) {
        return false;
    }

    const int raw = (sum + samples / 2) / samples;
    int mv = 0;
    uint8_t flags = 0;
    const adc_cali_handle_t cali = adc_calibration(unit);
    if (cali && adc_cali_raw_to_voltage(cali, raw, &mv) == ESP_OK) {
        flags |= EXT_IO_ADC_CALIBRATED;
    } else {
        mv = raw * EXT_IO_ADC_NOMINAL_MV / EXT_IO_ADC_MAX_RAW;
    }

    s_response[0] = mv & 0xFF;
    s_response[1] = (mv >> 8) & 0xFF;
    s_response[2] = raw & 0xFF;
    s_response[3] = (raw >> 8) & 0xFF;
    s_response[4] = flags;
    *len = 5;
    return true;
}

bool ext_io_is_request(uint8_t request)
{
    return request >= EXT_IO_REQ_FIRST && request <= EXT_IO_REQ_LAST;
}

bool ext_io_handle_request(uint8_t request, bool dir_in, uint16_t value, uint16_t index,
                           const uint8_t **data, uint16_t *len)
{
    *data = s_response;
    *len = 0;

    if (s_pin_count == 0) {
        return false;
    }

    const bool wants_in = request == EXT_IO_REQ_INFO || request == EXT_IO_REQ_READ ||
                          request == EXT_IO_REQ_READ_ALL || request == EXT_IO_REQ_ADC ||
                          request == EXT_IO_REQ_EDGES;
    if (dir_in != wants_in) {
        return false;
    }

    ext_io_pin_t *pin = NULL;
    if (request != EXT_IO_REQ_INFO && request != EXT_IO_REQ_READ_ALL && request != EXT_IO_REQ_RELEASE) {
        pin = find_pin(index);
        if (!pin) {
            ESP_LOGD(TAG, "GPIO%u is not an extension pin", index);
            return false;
        }
    }

    switch (request) {
    case EXT_IO_REQ_INFO:
        s_response[0] = EXT_IO_PROTOCOL_VERSION;
        s_response[1] = s_pin_count;
        for (size_t i = 0; i < s_pin_count; i++) {
            s_response[2 + 2 * i] = s_pins[i].gpio;
            s_response[3 + 2 * i] = s_pins[i].caps;
        }
        *len = 2 + 2 * s_pin_count;
        return true;

    case EXT_IO_REQ_CONFIG: {
        const esp_err_t ret = apply_config(pin, value);
        if (ret != ESP_OK) {
            ESP_LOGD(TAG, "GPIO%u config 0x%04x refused: %s", pin->gpio, value, esp_err_to_name(ret));
            return false;
        }
        return true;
    }

    case EXT_IO_REQ_WRITE:
        if (!is_output(pin) || value > 1) {
            return false;
        }
        gpio_set_level(pin->gpio, value);
        pin->config = value ? (pin->config | EXT_IO_LEVEL_HIGH) : (pin->config & ~EXT_IO_LEVEL_HIGH);
        return true;

    case EXT_IO_REQ_READ:
        s_response[0] = gpio_get_level(pin->gpio);
        *len = 1;
        return true;

    case EXT_IO_REQ_READ_ALL: {
        uint64_t levels = 0;
        for (size_t i = 0; i < s_pin_count; i++) {
            if (gpio_get_level(s_pins[i].gpio)) {
                levels |= 1ULL << s_pins[i].gpio;
            }
        }
        for (int i = 0; i < 8; i++) {
            s_response[i] = (levels >> (8 * i)) & 0xFF;
        }
        *len = 8;
        return true;
    }

    case EXT_IO_REQ_ADC:
        return read_adc(pin, value, len);

    case EXT_IO_REQ_EDGES: {
        if (!pin->isr_added) {
            return false;
        }
        const uint32_t edges = (value & 1) ? atomic_exchange(&pin->edges, 0) : atomic_load(&pin->edges);
        for (int i = 0; i < 4; i++) {
            s_response[i] = (edges >> (8 * i)) & 0xFF;
        }
        *len = 4;
        return true;
    }

    case EXT_IO_REQ_RELEASE:
        ext_io_release_all();
        return true;

    default:
        return false;
    }
}

esp_err_t ext_io_init(uint64_t reserved_gpios)
{
#if CONFIG_EXT_IO_ENABLE
    const char *list = CONFIG_EXT_IO_GPIOS;
    const char *p = list;
    size_t count = 0;

    while (*p) {
        char *end;
        const long gpio = strtol(p, &end, 10);
        if (end == p) {
            ESP_LOGE(TAG, "Bad GPIO list \"%s\"", list);
            return ESP_ERR_INVALID_ARG;
        }
        if (gpio < 0 || gpio >= 64 || !GPIO_IS_VALID_GPIO(gpio)) {
            ESP_LOGE(TAG, "GPIO%ld does not exist", gpio);
            return ESP_ERR_INVALID_ARG;
        }
        if (reserved_gpios & (1ULL << gpio)) {
            ESP_LOGE(TAG, "GPIO%ld is used by the bridge", gpio);
            return ESP_ERR_INVALID_ARG;
        }
        for (size_t i = 0; i < count; i++) {
            if (s_pins[i].gpio == gpio) {
                ESP_LOGE(TAG, "GPIO%ld is listed twice", gpio);
                return ESP_ERR_INVALID_ARG;
            }
        }
        if (count == EXT_IO_MAX_PINS) {
            ESP_LOGE(TAG, "At most %d pins", EXT_IO_MAX_PINS);
            return ESP_ERR_INVALID_ARG;
        }

        ext_io_pin_t *pin = &s_pins[count++];
        adc_unit_t unit;
        adc_channel_t channel;
        pin->gpio = gpio;
        pin->caps = (GPIO_IS_VALID_OUTPUT_GPIO(gpio) ? EXT_IO_CAP_OUTPUT : 0) |
                    (adc_oneshot_io_to_channel(gpio, &unit, &channel) == ESP_OK ? EXT_IO_CAP_ADC : 0);
        atomic_init(&pin->edges, 0);

        p = end;
        while (*p == ',' || *p == ' ') {
            p++;
        }
    }

    s_pin_count = count;
    ext_io_release_all();
    ESP_LOGI(TAG, "%u extension pins: %s", (unsigned)count, list);
#endif
    return ESP_OK;
}
