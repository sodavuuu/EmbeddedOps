#ifndef ECU_DIAGNOSTICS_H
#define ECU_DIAGNOSTICS_H

#include <stdint.h>

#define ECU_FW_VERSION_CODE     0x010201U
#define ECU_RPM_WARN_THRESHOLD  6000U
#define ECU_TEMP_WARN_THRESHOLD_C 105U
#define ECU_DTC_BUFFER_SIZE     512U
#define ECU_DTC_ENGINE_OVERHEAT 0x0217U
#define ECU_EXPECTED_SELF_CRC8  0xA4U

typedef enum {
    ECU_STATUS_NORMAL = 0,
    ECU_STATUS_OVER_REV_WARN = 1,
    ECU_STATUS_FAULT = 2
} ecu_rpm_status_t;

typedef struct {
    uint32_t firmware_version_code;
    uint32_t current_rpm;
    uint32_t coolant_temp_c;
    uint16_t active_dtc;
    uint16_t dtc_count;
    uint8_t  last_crc8;
    uint8_t  mem_ok;
    ecu_rpm_status_t status;
} ecu_state_t;

void ecu_init(void);
uint8_t ecu_calc_crc8(const uint8_t *data, uint32_t len);
ecu_rpm_status_t ecu_set_rpm(uint32_t rpm);
int  ecu_set_temp(uint32_t temp_c);
void ecu_inject_fault(uint16_t dtc_code);
void ecu_clear_faults(void);
uint8_t ecu_get_dtc_log_crc(void);
int  ecu_run_self_test(void);
const ecu_state_t *ecu_get_state(void);

#endif /* ECU_DIAGNOSTICS_H */
