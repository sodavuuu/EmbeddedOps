#include <stdint.h>
#include "uart.h"
#include "ecu_diagnostics.h"

#define CMD_BUF_LEN 64

static int str_eq(const char *a, const char *b)
{
    while (*a != '\0' && *b != '\0') {
        if (*a != *b) {
            return 0;
        }
        a++;
        b++;
    }
    return (*a == '\0' && *b == '\0');
}

static int str_starts_with(const char *str, const char *prefix)
{
    while (*prefix != '\0') {
        if (*str != *prefix) {
            return 0;
        }
        str++;
        prefix++;
    }
    return 1;
}

static int parse_uint(const char *s, uint32_t *out)
{
    uint32_t val = 0U;
    int has_digit = 0;

    if (s == 0 || *s == '\0') {
        return 0;
    }

    while (*s != '\0') {
        if (*s < '0' || *s > '9') {
            return 0;
        }
        val = (val * 10U) + (uint32_t)(*s - '0');
        has_digit = 1;
        s++;
    }

    *out = val;
    return has_digit;
}

static void handle_command(const char *cmd)
{
    if (str_eq(cmd, "PING")) {
        uart_puts("RES:PONG\n");
    } else if (str_eq(cmd, "VER")) {
        uart_puts("RES:FW_VER=1.2.1,ARCH=CORTEX-M3,TARGET=LM3S6965\n");
    } else if (str_eq(cmd, "DIAG")) {
        int pass = ecu_run_self_test();
        const ecu_state_t *st = ecu_get_state();
        if (pass) {
            uart_puts("RES:DIAG_PASS,CRC8=");
        } else {
            uart_puts("RES:DIAG_FAIL,CRC8=");
        }
        uart_print_hex8(st->last_crc8);
        uart_puts(",MEM_OK=");
        uart_print_uint(st->mem_ok);
        uart_puts("\n");
    } else if (str_starts_with(cmd, "RPM:")) {
        uint32_t rpm = 0U;
        if (parse_uint(cmd + 4, &rpm)) {
            ecu_rpm_status_t status = ecu_set_rpm(rpm);
            uart_puts("RES:RPM_SET=");
            uart_print_uint(rpm);
            uart_puts(",STATUS=");
            if (status == ECU_STATUS_OVER_REV_WARN) {
                uart_puts("OVER_REV_WARN\n");
            } else {
                uart_puts("NORMAL\n");
            }
        } else {
            uart_puts("RES:ERR_INVALID_RPM\n");
        }
    } else if (str_starts_with(cmd, "TEMP:")) {
        uint32_t temp_c = 0U;
        if (parse_uint(cmd + 5, &temp_c)) {
            int overheat = ecu_set_temp(temp_c);
            uint8_t log_crc = ecu_get_dtc_log_crc();
            uart_puts("RES:TEMP_C=");
            uart_print_uint(temp_c);
            uart_puts(",STATUS=");
            if (overheat) {
                uart_puts("OVERHEAT_WARN");
            } else {
                uart_puts("NOMINAL");
            }
            uart_puts(",LOG_CRC=");
            uart_print_hex8(log_crc);
            uart_puts("\n");
        } else {
            uart_puts("RES:ERR_INVALID_TEMP\n");
        }
    } else if (str_eq(cmd, "FAULT")) {
        ecu_inject_fault(ECU_DTC_ENGINE_OVERHEAT);
        uart_puts("RES:DTC_ACTIVE,CODE=P0217_ENGINE_OVERHEAT\n");
    } else if (str_eq(cmd, "CLEAR")) {
        const ecu_state_t *st = ecu_get_state();
        ecu_clear_faults();
        uart_puts("RES:DTC_CLEARED,COUNT=");
        uart_print_uint(st->dtc_count);
        uart_puts("\n");
    } else {
        uart_puts("RES:UNKNOWN_CMD\n");
    }
}

int main(void)
{
    char cmd_buf[CMD_BUF_LEN];

    uart_init();
    ecu_init();

    uart_puts("[ECU_BOOT] Virtual ECU Ready (MCU: LM3S6965)\n");

    while (1) {
        int len = uart_read_line(cmd_buf, CMD_BUF_LEN);
        if (len > 0) {
            handle_command(cmd_buf);
        }
    }

    return 0;
}
