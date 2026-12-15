import math
from pathlib import Path

import pytest

from coolbench.__main__ import main
from coolbench.canbus import CMD, SENS_1, SENS_2, BusFaults, Link, frame_bits, load_db
from coolbench.ecu import DTC, ECUConfig, ThermalECU
from coolbench.harness import load_suite, run_case
from coolbench.plant import CoolantLoop, Faults, PlantConfig

ROOT = Path(__file__).resolve().parent.parent
SUITE = ROOT / "suites" / "thermal_suite.yaml"
CFG = {v: ECUConfig.load(ROOT / "configs" / f"ecu_{v}.yaml") for v in ("v1_baseline", "v2", "v3")}


def cmd(pump=0.0, valve=0.0, comp=0.0):
    return {"PumpDutyCmd": pump, "ValvePosCmd": valve, "CompressorReq": comp}


# --- CAN layer -------------------------------------------------------------------
def test_dbc_round_trip_within_resolution():
    db = load_db()
    sig = {"CoolantInletTemp": 21.37, "CoolantOutletTemp": -12.04, "BattTempMax": 44.96,
           "AmbientTemp": 35.0, "Sens1Counter": 9}
    out = db.decode_message(SENS_1, db.encode_message(SENS_1, sig))
    for k, v in sig.items():
        assert out[k] == pytest.approx(v, abs=0.051)


def test_worst_case_frame_bits_and_bus_load():
    assert frame_bits(8) == 135  # 111 bits + 24 worst-case stuff bits for an 8-byte standard frame
    # 4 frames every 100 ms at 500 kbit/s
    assert 4 * 10 * frame_bits(8) / 500_000 == pytest.approx(0.0108)


def test_counter_wraps_and_freeze_fault():
    link = Link(channel="t_counter", faults=BusFaults(freeze_counter={SENS_2: 1.0}))
    try:
        for k in range(20):
            link.plant_send(SENS_2, {"CoolantFlow": 1, "CoolantPressure": 100, "ValvePosFb": 0, "PumpSpeedFb": 0}, k * 0.1)
        counters = [s["Sens2Counter"] for _, s in link.ecu_receive()]
    finally:
        link.close()
    assert counters[:10] == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]
    assert set(counters[10:]) == {10}


def test_dropped_frames_never_reach_ecu():
    link = Link(channel="t_drop", faults=BusFaults(drop_ids={SENS_1: (0.5, None)}))
    try:
        for k in range(10):
            link.plant_send(SENS_1, {"CoolantInletTemp": 20, "CoolantOutletTemp": 20, "BattTempMax": 30, "AmbientTemp": 25}, k * 0.1)
        assert len(link.ecu_receive()) == 5
    finally:
        link.close()


# --- plant -----------------------------------------------------------------------
def test_battery_heats_at_q_over_c_without_flow():
    p = CoolantLoop(t_batt_c=30, t_coolant_c=30, t_amb_c=30)
    for _ in range(1000):
        p.step(0.1, cmd(), 3000.0)
    assert p.t_batt_c - 30 == pytest.approx(3000 * 100 / p.cfg.batt_heat_cap_j_per_k, rel=0.01)


def test_pump_first_order_lag():
    p = CoolantLoop()
    for _ in range(10):  # one time constant
        p.step(0.05, cmd(pump=100), 0.0)
    assert p.pump_frac == pytest.approx(1 - math.exp(-1), rel=0.01)


def test_valve_slew_limited():
    p = CoolantLoop()
    for _ in range(50):  # 2.5 s
        p.step(0.05, cmd(valve=100), 0.0)
    assert p.valve_frac == pytest.approx(0.5, abs=1e-6)


def test_chiller_capacity_falls_with_ambient():
    def removed(amb):
        p = CoolantLoop(t_batt_c=45, t_coolant_c=45, t_amb_c=amb)
        p.pump_frac, p.valve_frac = 1.0, 1.0
        p.step(0.01, cmd(pump=100, valve=100, comp=100), 0.0)
        return p.last["q_ch"]
    assert removed(25) == pytest.approx(8000)
    assert removed(45) == pytest.approx(8000 * 0.7)


def test_low_pressure_cavitation_cuts_flow():
    p = CoolantLoop()
    p.pump_frac = 1.0
    assert p.flow_lpm() == pytest.approx(20)
    p.p_static_kpa = 35
    assert p.flow_lpm() == pytest.approx(10)


# --- ECU logic -------------------------------------------------------------------
def feed(ecu, t, batt=30.0, flow=10.0, pressure=110.0, valve_fb=0.0, inlet=25.0, cnt=None):
    k = int(round(t * 10))
    ecu.receive(SENS_1, {"CoolantInletTemp": inlet, "CoolantOutletTemp": inlet, "BattTempMax": batt,
                         "AmbientTemp": 25, "Sens1Counter": k % 16 if cnt is None else cnt}, t)
    ecu.receive(SENS_2, {"CoolantFlow": flow, "CoolantPressure": pressure, "ValvePosFb": valve_fb,
                         "PumpSpeedFb": 0, "Sens2Counter": k % 16 if cnt is None else cnt}, t)


def test_chiller_hysteresis():
    ecu = ThermalECU(CFG["v3"])
    feed(ecu, 0.0, batt=31.9)
    assert ecu.step(0.0)[1]["Mode"] == 1
    feed(ecu, 0.1, batt=32.1)
    assert ecu.step(0.1)[1]["Mode"] == 2
    feed(ecu, 0.2, batt=29.0)
    assert ecu.step(0.2)[1]["Mode"] == 2  # stays on above the 28 C off threshold
    feed(ecu, 0.3, batt=27.9)
    assert ecu.step(0.3)[1]["Mode"] == 1


@pytest.mark.parametrize("version,trips", [("v1_baseline", True), ("v3", False)])
def test_valve_check_on_normal_travel(version, trips):
    """A healthy valve moving 0 -> 100 % at 20 %/s must not set VALVE_STUCK."""
    ecu = ThermalECU(CFG[version])
    fb = 0.0
    for k in range(80):
        t = k * 0.1
        feed(ecu, t, batt=36.0, valve_fb=fb)
        c, _ = ecu.step(t)
        fb = min(c["ValvePosCmd"], fb + 2.0)
    assert ecu.active("VALVE_STUCK") is trips


@pytest.mark.parametrize("version,derates", [("v1_baseline", True), ("v3", False)])
def test_shorted_sensor_never_requests_derate(version, derates):
    ecu = ThermalECU(CFG[version])
    peak = 0.0
    for k in range(20):
        t = k * 0.1
        feed(ecu, t, batt=150.0 if t >= 1.0 else 30.0)
        peak = max(peak, ecu.step(t)[1]["DeratePct"])
    assert ecu.active("SENSOR_T")
    assert (peak > 0) is derates


def test_rx_timeout_and_frozen_counter():
    ecu = ThermalECU(CFG["v3"])
    for k in range(5):
        feed(ecu, k * 0.1)
        ecu.step(k * 0.1)
    for k in range(5, 10):  # no frames
        ecu.step(k * 0.1)
    assert ecu.active("CAN_TIMEOUT")
    ecu2 = ThermalECU(CFG["v3"])
    for k in range(10):
        feed(ecu2, k * 0.1, cnt=3)
        ecu2.step(k * 0.1)
    assert ecu2.active("COUNTER_ERR")


def test_pressure_check_removes_pump_head():
    ecu = ThermalECU(CFG["v3"])
    for k in range(30):  # 55 kPa static + 0.15 * 20^2 = 115 kPa read at full flow
        feed(ecu, k * 0.1, flow=20.0, pressure=115.0)
        ecu.step(k * 0.1)
    assert ecu.active("LOW_PRESSURE")


def test_config_rejects_unknown_keys(tmp_path):
    p = tmp_path / "bad.yaml"
    p.write_text("name: x\nvalve_rate_awre: true\n")
    with pytest.raises(ValueError):
        ECUConfig.load(p)


# --- full suite ------------------------------------------------------------------
@pytest.fixture(scope="module")
def suite_results():
    cases = load_suite(SUITE)
    return {v: {c["id"]: run_case(c, CFG[v], channel=f"s_{v}") for c in cases} for v in ("v1_baseline", "v2", "v3")}


def test_v3_passes_every_case(suite_results):
    failed = [k for k, r in suite_results["v3"].items() if not r.passed]
    assert failed == []


def test_v2_only_misses_fast_charge_temperature(suite_results):
    failed = {k for k, r in suite_results["v2"].items() if not r.passed}
    assert failed == {"TC02"}
    assert max(suite_results["v2"]["TC02"].trace["t_batt"]) > 40


def test_v1_failures_match_recorded_findings(suite_results):
    failed = {k for k, r in suite_results["v1_baseline"].items() if not r.passed}
    assert failed == {"TC02", "TC03", "TC05", "TC06", "TC07", "TC08", "TC09", "TC10"}


def test_pump_stall_detected_within_requirement(suite_results):
    tr = suite_results["v3"]["TC03"].trace
    t = next(t for t, d in zip(tr["t"], tr["dtc"]) if d & (1 << DTC["PUMP_FLOW_LOW"]))
    assert 600 < t <= 601.5


# --- CLI -------------------------------------------------------------------------
def test_cli_exit_codes_and_logs(tmp_path):
    assert main(["run", "--only", "TC07", "--log-asc", "--out", str(tmp_path / "ok")]) == 0
    asc = (tmp_path / "ok" / "TC07.asc").read_text()
    assert " 310 " in asc and " 321 " in asc
    assert (tmp_path / "ok" / "junit.xml").exists()
    v1 = str(ROOT / "configs" / "ecu_v1_baseline.yaml")
    assert main(["run", "--ecu-config", v1, "--only", "TC05", "--out", str(tmp_path / "bad")]) == 1
