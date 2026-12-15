# Thermal ECU validation: v1_baseline

ECU configuration: `v1_baseline`

| Case | Name | Result | Max battery [C] | DTCs at end | Final mode | Bus load |
|---|---|---|---|---|---|---|
| TC01 | Nominal drive, 25 C ambient | PASS | 32.35 | none | RADIATOR | 1.08 % |
| TC02 | 8 kW fast charge at 35 C ambient | **FAIL** | 41.03 | VALVE_STUCK | CHILLER | 1.08 % |
| TC03 | Pump stalls during fast charge | **FAIL** | 41.56 | PUMP_FLOW_LOW, VALVE_STUCK | CHILLER | 1.08 % |
| TC04 | Valve stuck in radiator position when chiller is needed | PASS | 38.86 | VALVE_STUCK | CHILLER | 1.08 % |
| TC05 | Battery temperature sensor shorts high (reads 150 C) | **FAIL** | 31.22 | VALVE_STUCK, SENSOR_T | SAFE | 1.08 % |
| TC06 | Battery temperature sensor open (reads -40 C) | **FAIL** | 31.22 | VALVE_STUCK, SENSOR_T | SAFE | 1.08 % |
| TC07 | THERM_SENS_1 frames stop (lost CAN node) | **FAIL** | 31.22 | VALVE_STUCK, CAN_TIMEOUT | SAFE | 0.95 % |
| TC08 | THERM_SENS_2 rolling counter freezes | **FAIL** | 31.22 | VALVE_STUCK, COUNTER_ERR | SAFE | 1.08 % |
| TC09 | Slow coolant leak | **FAIL** | 33.01 | PUMP_FLOW_LOW, LOW_PRESSURE | RADIATOR | 1.08 % |
| TC10 | Compressor fails during fast charge | **FAIL** | 49.85 | VALVE_STUCK, OVERTEMP | CHILLER | 1.08 % |
| TC11 | Cold start at -10 C ambient | PASS | 1.98 | none | RADIATOR | 1.08 % |

**3/11 passed**

## Checks

### TC01 Nominal drive, 25 C ambient (R2, R9)

- PASS `no_dtc`: none
- PASS `no_derate`: max derate 0 %
- PASS `max_batt_temp_below`: max battery 32.35 C

![TC01](TC01.png)

### TC02 8 kW fast charge at 35 C ambient (R1, R2, R9)

- FAIL `max_batt_temp_below`: max battery 41.03 C
- PASS `mode_reached`: CHILLER at 180.9 s
- FAIL `no_dtc`: VALVE_STUCK
- PASS `no_derate`: max derate 0 %

![TC02](TC02.png)

### TC03 Pump stalls during fast charge (R3)

- FAIL `dtc_within`: PUMP_FLOW_LOW at 602.1 s (+2.1 s)
- PASS `derate_at_least`: max derate 50 %
- FAIL `only_dtcs`: PUMP_FLOW_LOW, VALVE_STUCK

![TC03](TC03.png)

### TC04 Valve stuck in radiator position when chiller is needed (R6)

- PASS `dtc_within`: VALVE_STUCK at 2.0 s (+2.0 s)
- PASS `only_dtcs`: VALVE_STUCK

![TC04](TC04.png)

### TC05 Battery temperature sensor shorts high (reads 150 C) (R4, R7)

- PASS `dtc_within`: SENSOR_T at 300.4 s (+0.4 s)
- FAIL `only_dtcs`: VALVE_STUCK, SENSOR_T
- FAIL `no_derate`: max derate 100 %
- PASS `mode_at_end`: SAFE

![TC05](TC05.png)

### TC06 Battery temperature sensor open (reads -40 C) (R4)

- PASS `dtc_within`: SENSOR_T at 300.4 s (+0.4 s)
- FAIL `only_dtcs`: VALVE_STUCK, SENSOR_T
- PASS `mode_at_end`: SAFE

![TC06](TC06.png)

### TC07 THERM_SENS_1 frames stop (lost CAN node) (R5)

- PASS `dtc_within`: CAN_TIMEOUT at 300.2 s (+0.2 s)
- FAIL `only_dtcs`: VALVE_STUCK, CAN_TIMEOUT
- PASS `mode_at_end`: SAFE

![TC07](TC07.png)

### TC08 THERM_SENS_2 rolling counter freezes (R5)

- PASS `dtc_within`: COUNTER_ERR at 300.4 s (+0.4 s)
- FAIL `only_dtcs`: VALVE_STUCK, COUNTER_ERR

![TC08](TC08.png)

### TC09 Slow coolant leak (R8)

- FAIL `dtc_before_flow_loss`: LOW_PRESSURE at 842.1 s, flow -10% at 830.1 s
- PASS `derate_at_least`: max derate 50 %

![TC09](TC09.png)

### TC10 Compressor fails during fast charge (R7)

- PASS `derate_before_temp`: derate at 460.8 s, battery > 45 C at 616.0 s
- FAIL `only_dtcs`: VALVE_STUCK, OVERTEMP

![TC10](TC10.png)

### TC11 Cold start at -10 C ambient (R2, R9)

- PASS `compressor_never_on`: max compressor request 0 %
- PASS `no_dtc`: none

![TC11](TC11.png)

