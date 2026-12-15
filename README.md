# ev-coolant-can-testbench

A closed-loop validation bench for an electric-vehicle battery **thermal management ECU**
that talks over **CAN**. It is written in Python with pytest. A simulated coolant loop
(pump, 3-way valve, refrigerant chiller, radiator, battery cold plate) sends sensor
frames to the ECU under test, and the ECU sends back actuator commands, a mode, a
derate request and diagnostic trouble codes (DTCs). The bench injects hardware and bus
faults, judges each response against written requirements, and writes reports, JUnit
XML for CI, plots, CSV traces and Vector ASC logs of every CAN frame.

> **Simulation notice.** The coolant loop is a lumped model with **illustrative
> parameters** for a mid-size pack. It is not data for any real vehicle, and nothing here
> has run on physical hardware. Both CAN nodes run on a python-can virtual bus. A
> SocketCAN (`vcan0`) mode is included but was not tested here, because the build
> environment has no vcan kernel module. The Jenkinsfile has not been run on a Jenkins
> server; the same commands were run locally.

## Results at a glance

| ECU calibration | Suite result | What changed |
|---|---|---|
| `v1_baseline` | **3/11** | First version, as written before testing |
| `v2` | **10/11** | Fixed the four diagnostic defects the suite found |
| `v3` | **11/11** | Chiller starts earlier and harder, to meet the fast-charge temperature limit |

- 22 pytest tests: model physics, CAN encoding, ECU logic, full-suite results and the CLI.
  They run in about 30 s.
- Bus load is 1.08 % of 500 kbit/s: four 8-byte frames every 100 ms, worst-case bit
  stuffing included.

## The loop

```
             THERM_SENS_1 (0x310) temps    ┌──────────────────────┐
┌─────────┐  THERM_SENS_2 (0x311) flow,    │  Thermal ECU (DUT)   │
│  Plant  │  pressure, valve/pump feedback │  modes, diagnostics, │
│ coolant │ ─────────────────────────────► │  derate request      │
│  loop   │ ◄───────────────────────────── │                      │
└─────────┘  THERM_CMD (0x320) pump, valve,└──────────────────────┘
     ▲       compressor; THERM_STATUS (0x321)          
     │       mode, derate, DTC bits                    
 fault injection: pump stall, stuck valve, sensor short/open, coolant leak,
 compressor failure, dropped frames, frozen rolling counter
```

Signals are defined in [`dbc/thermal.dbc`](dbc/thermal.dbc) and encoded with cantools.
Every message carries a 4-bit rolling counter, and the ECU checks the sensor frames for
timeouts (no frame for more than 0.3 s) and frozen counters (5 repeats).

**Plant model** (`coolbench/plant.py`):
- Battery and coolant are each one thermal mass.
- Cold plate, chiller and radiator use the effectiveness-NTU method.
- The pump has a 0.5 s speed lag, and the valve slews at 20 %/s.
- The chiller is capped at 8 kW, losing 1.5 % per °C of ambient above 25 °C (a hotter condenser).
- If coolant leaks, loop pressure falls and the pump loses flow below 50 kPa (cavitation).
- The vehicle honors the ECU's derate request by cutting the heat input.

## Requirements and test cases

| ID | Requirement (illustrative) | Cases |
|---|---|---|
| R1 | Battery stays below 40 °C during an 8 kW, 25-minute fast charge at 35 °C ambient | TC02 |
| R2 | Chiller runs only when needed (never in the cold) | TC01, TC02, TC11 |
| R3 | Pump flow loss detected within 1.5 s; derate of at least 50 % | TC03 |
| R4 | Shorted or open battery temperature sensor detected within 1 s; safe mode | TC05, TC06 |
| R5 | Lost sensor frames or a frozen rolling counter detected; safe mode | TC07, TC08 |
| R6 | Stuck valve detected within 3 s | TC04 |
| R7 | No derate from bad sensor data; derate before 45 °C if cooling is lost | TC05, TC10 |
| R8 | Coolant leak flagged before the pump loses 10 % of its flow | TC09 |
| R9 | No DTCs in normal operation | TC01, TC02, TC11 |

| Case | Stimulus | v1 | v2 | v3 | Measured (v3) |
|---|---|---|---|---|---|
| TC01 | 2 kW drive, 25 °C | PASS | PASS | PASS | max battery 31.67 °C, no DTCs |
| TC02 | 8 kW fast charge, 35 °C | FAIL | **FAIL** | PASS | max battery 38.23 °C |
| TC03 | Pump stalls at 600 s | FAIL | PASS | PASS | PUMP_FLOW_LOW 1.3 s after stall, 50 % derate |
| TC04 | Valve stuck at 0 % when chiller needed | PASS | PASS | PASS | VALVE_STUCK at 2.5 s |
| TC05 | Battery sensor shorts (150 °C) | FAIL | PASS | PASS | SENSOR_T in 0.4 s, 0 % derate, SAFE |
| TC06 | Battery sensor open (−40 °C) | FAIL | PASS | PASS | SENSOR_T in 0.4 s, SAFE |
| TC07 | 0x310 frames stop | FAIL | PASS | PASS | CAN_TIMEOUT 0.3 s after the last frame, SAFE |
| TC08 | 0x311 counter freezes | FAIL | PASS | PASS | COUNTER_ERR in 0.4 s |
| TC09 | Leak, 0.1 kPa/s | FAIL | PASS | PASS | LOW_PRESSURE 120 s before 10 % flow loss |
| TC10 | Compressor fails | FAIL | PASS | PASS | derate at 464.9 s, battery passes 45 °C at 620.1 s |
| TC11 | Cold start, −10 °C | PASS | PASS | PASS | compressor never on, no DTCs |

Reports with one plot per case: [`reports/v1_baseline`](reports/v1_baseline/report.md),
[`reports/v2`](reports/v2/report.md), [`reports/v3`](reports/v3/report.md). A sample CAN log
for the lost-frame case: [`reports/v3/TC07.asc`](reports/v3/TC07.asc).

## What the tests found

### v1: four diagnostic defects

1. **False VALVE_STUCK on every normal valve move** (7 cases). v1 compared valve feedback
   with the *command*. The actuator takes 5 s for full travel and the check debounced for
   only 2 s, so a healthy valve tripped every time the mode changed.
   **Fix:** compare feedback with a slew-limited *expected* position.
2. **Pump stall detected in 2.1 s; R3 requires 1.5 s.** v1 waited for flow to fall below a
   fixed 2 L/min. After a stall, flow takes about 1.1 s to coast down through the pump lag,
   then 1 s of debounce. An absolute threshold would also miss a pump running at, say,
   25 % of its rated flow.
   **Fix:** compare flow with the flow expected for the lagged duty command. Detection is now 1.3 s.
3. **A shorted temperature sensor requested 100 % derate.** During the 0.5 s sensor-fault
   debounce, v1 fed the 150 °C reading into the derate ramp. That would have cut the
   driver's power for a sensor fault.
   **Fix:** control and derate use the last plausible reading while a sensor is suspect.
4. **Leak flagged only after the pump had already lost flow.** The pressure sensor also
   reads the pump's own head (0.15 kPa per (L/min)²). At high flow that masked the fall in
   loop pressure, so LOW_PRESSURE came at 842 s, after 10 % flow loss at 830 s.
   **Fix:** subtract the pump head before the compare. LOW_PRESSURE now comes at 709.8 s.

**Test-design correction.** The first leak criterion measured flow loss against the flow
just before the leak started. The pump speeds up as the battery warms, so that baseline
hid real cavitation, and v1 wrongly passed TC09. The criterion now compares flow with what
the pump should move at its current speed. That change exposed defect 4.

### v2: the chiller is too small for R1 at 35 °C

With the diagnostics fixed, TC02 still peaked at **41.03 °C**. At 35 °C ambient the
chiller can remove only about 6.8 kW against 8 kW of charge heat, and v2 waited until
35 °C to start it. v3 starts the chiller at 32 °C (off at 28 °C) and raises compressor
gain from 15 to 30 %/K. The peak drops to **38.23 °C**. The cost is more compressor use:
1,734 s versus 1,619 s on, with 3.27 kWh of heat removed versus 3.00 kWh.

### Fast-charge envelope (v3)

`python -m coolbench sweep` runs a 25-minute charge over ambient × heat load.

![sweep](reports/sweep_v3/sweep.png)

The 40 °C limit holds up to **8 kW at 35 °C ambient or below**, and up to **6 kW at 40–45 °C**.
7 of 20 points exceed it: all 10 kW cases, plus 8 kW at 40 and 45 °C. In those cases the
ECU requests a derate of up to 46.5 % at 45 °C, but derate only starts at 42 °C, so peaks
still reach 41.1–45.4 °C. Options to raise the limit: a larger chiller, pre-cooling before
a charge, or starting derate earlier. Data: [`reports/sweep_v3/sweep.csv`](reports/sweep_v3/sweep.csv).

### Known gaps

- No diagnostic yet for a chiller that runs but doesn't cool (TC10). The failure is caught
  only indirectly, by the temperature derate, 155 s before the battery passes 45 °C.
- The model is lumped: one battery node, one coolant node, no refrigerant cycle, no
  sensor or actuator delay beyond the pump and valve lags.

## Run it

```bash
python3 -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m pytest -q                                     # 22 tests, ~30 s
python -m coolbench run --out reports/v3 --log-asc --csv            # default ECU config: v3
python -m coolbench run --ecu-config configs/ecu_v1_baseline.yaml --out reports/v1_baseline
python -m coolbench run --only TC05 TC07 --out /tmp/r
python -m coolbench sweep --out reports/sweep_v3
```

`run` exits with code 1 if any case fails, so it can gate a pipeline. The
[`Jenkinsfile`](Jenkinsfile) runs pytest, then the suite, and publishes both JUnit files.

**On Linux with SocketCAN** (untested here): `sudo scripts/setup_vcan.sh`, then
`python -m coolbench run --interface socketcan --channel vcan0`. Open the `.asc` logs in
Vector CANalyzer or any ASC viewer, decoded with `dbc/thermal.dbc`.

## Layout

- `coolbench/plant.py`: coolant loop model and hardware fault injection
- `coolbench/ecu.py`: thermal ECU under test (modes, pump/valve/compressor control, DTCs, derate)
- `coolbench/canbus.py`: DBC encoding, plant ↔ ECU bus, frame drop / counter freeze, ASC logging, bus load
- `coolbench/harness.py`: closed-loop runner and pass/fail criteria
- `coolbench/report.py`: Markdown, JSON, JUnit XML, plots, CSV
- `suites/thermal_suite.yaml`: the 11 cases with their criteria
- `configs/`: ECU calibrations v1_baseline, v2, v3
- `tests/test_coolbench.py`: 22 tests
