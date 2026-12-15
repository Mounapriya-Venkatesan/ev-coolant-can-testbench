"""Thermal management ECU: the device under test (DUT).

It sees the world only through decoded CAN signals (THERM_SENS_1, THERM_SENS_2) and
answers with THERM_CMD and THERM_STATUS every 100 ms. Diagnostics set bits in a DTC
word and latch until the ECU is reset (a key cycle). All thresholds are illustrative.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, fields
from pathlib import Path

import yaml

DTC = {
    "PUMP_FLOW_LOW": 0,
    "VALVE_STUCK": 1,
    "SENSOR_T": 2,
    "CAN_TIMEOUT": 3,
    "LOW_PRESSURE": 4,
    "OVERTEMP": 5,
    "COUNTER_ERR": 6,
}
MODES = {"OFF": 0, "RADIATOR": 1, "CHILLER": 2, "SAFE": 3}
SAFE_DTCS = ("SENSOR_T", "CAN_TIMEOUT", "COUNTER_ERR")


@dataclass
class ECUConfig:
    name: str = "ecu"
    chiller_on_c: float = 35.0
    chiller_off_c: float = 30.0
    pump_min_pct: float = 30.0
    pump_gain_pct_per_k: float = 10.0
    comp_min_pct: float = 30.0
    comp_gain_pct_per_k: float = 15.0
    derate_start_c: float = 42.0
    derate_full_c: float = 50.0
    overtemp_c: float = 45.0
    temp_plausible_min_c: float = -35.0
    temp_plausible_max_c: float = 120.0
    sensor_debounce_s: float = 0.5
    rx_timeout_s: float = 0.3
    counter_frozen_frames: int = 5
    flow_low_lpm: float = 2.0
    flow_check_min_duty_pct: float = 20.0
    flow_debounce_s: float = 1.0
    flow_check_mode: str = "absolute"  # "absolute": flow < flow_low_lpm; "expected": flow < ratio x expected
    flow_ratio_min: float = 0.5
    flow_nominal_lpm_per_pct: float = 0.2  # pump calibration: L/min per % duty
    pump_tau_s: float = 0.5  # pump speed lag, used to model expected flow
    valve_err_pct: float = 10.0
    valve_debounce_s: float = 2.0
    valve_rate_aware: bool = False  # compare feedback with a slew-limited expected position
    valve_slew_pct_per_s: float = 20.0
    pressure_low_kpa: float = 60.0
    pressure_debounce_s: float = 2.0
    pressure_comp_pump_head: bool = False  # subtract the pump's own head before the low-pressure compare
    pump_head_kpa_per_lpm2: float = 0.15
    hold_last_plausible: bool = False  # control and derate use the last plausible battery temperature
    fault_derate_pct: float = 50.0

    @classmethod
    def load(cls, path: str | Path) -> "ECUConfig":
        data = yaml.safe_load(Path(path).read_text()) or {}
        known = {f.name for f in fields(cls)}
        unknown = set(data) - known
        if unknown:
            raise ValueError(f"unknown ECU config keys: {sorted(unknown)}")
        return cls(**data)

    def to_dict(self) -> dict:
        return asdict(self)


class ThermalECU:
    def __init__(self, cfg: ECUConfig):
        self.cfg = cfg
        self.reset()

    def reset(self) -> None:
        self.dtc = 0
        self.dtc_time: dict[str, float] = {}
        self.mode = "RADIATOR"
        self.timers: dict[str, float] = {}
        self.last_rx = {784: None, 785: None}
        self.last_counter = {784: None, 785: None}
        self.frozen = {784: 0, 785: 0}
        self.sig: dict[str, float] = {}
        self.cmd = {"PumpDutyCmd": self.cfg.pump_min_pct, "ValvePosCmd": 0.0, "CompressorReq": 0.0}
        self.valve_expected = 0.0
        self.duty_filtered = 0.0
        self.t_batt_good = None
        self.tx_counter = 0

    # --- helpers -------------------------------------------------------------------
    def _set(self, name: str, now: float) -> None:
        if not self.dtc & (1 << DTC[name]):
            self.dtc |= 1 << DTC[name]
            self.dtc_time[name] = now

    def active(self, name: str) -> bool:
        return bool(self.dtc & (1 << DTC[name]))

    def _debounce(self, key: str, cond: bool, dt: float, limit: float) -> bool:
        self.timers[key] = self.timers.get(key, 0.0) + dt if cond else 0.0
        return self.timers[key] >= limit - 1e-9

    def receive(self, frame_id: int, signals: dict, now: float) -> None:
        """Called for every decoded frame the ECU receives."""
        counter_name = {784: "Sens1Counter", 785: "Sens2Counter"}.get(frame_id)
        if counter_name is None:
            return
        cnt = int(signals[counter_name])
        prev = self.last_counter[frame_id]
        self.frozen[frame_id] = self.frozen[frame_id] + 1 if prev is not None and cnt == prev else 0
        self.last_counter[frame_id] = cnt
        self.last_rx[frame_id] = now
        self.sig.update(signals)

    # --- 100 ms task ---------------------------------------------------------------
    def step(self, now: float, dt: float = 0.1) -> tuple[dict, dict]:
        c = self.cfg
        # communication checks
        for fid in (784, 785):
            last = self.last_rx[fid]
            if last is None or now - last > c.rx_timeout_s:
                if now > c.rx_timeout_s:
                    self._set("CAN_TIMEOUT", now)
            if self.frozen[fid] >= c.counter_frozen_frames:
                self._set("COUNTER_ERR", now)

        s = self.sig
        if s:
            t_batt = s["BattTempMax"]
            temps = (t_batt, s["CoolantInletTemp"], s["CoolantOutletTemp"])
            implausible = any(t < c.temp_plausible_min_c or t > c.temp_plausible_max_c for t in temps)
            if self._debounce("sensor", implausible, dt, c.sensor_debounce_s):
                self._set("SENSOR_T", now)
            if not self.active("SENSOR_T") and not implausible and t_batt > c.overtemp_c:
                self._set("OVERTEMP", now)
            if not implausible:
                self.t_batt_good = t_batt
            elif c.hold_last_plausible and self.t_batt_good is not None:
                t_batt = self.t_batt_good

            duty = self.cmd["PumpDutyCmd"]
            if c.flow_check_mode == "expected":
                expected = c.flow_nominal_lpm_per_pct * self.duty_filtered
                low_flow = duty > c.flow_check_min_duty_pct and s["CoolantFlow"] < c.flow_ratio_min * expected
            else:
                low_flow = duty > c.flow_check_min_duty_pct and s["CoolantFlow"] < c.flow_low_lpm
            if self._debounce("flow", low_flow, dt, c.flow_debounce_s):
                self._set("PUMP_FLOW_LOW", now)

            if c.valve_rate_aware:
                ref = self.valve_expected
            else:
                ref = self.cmd["ValvePosCmd"]
            stuck = abs(ref - s["ValvePosFb"]) > c.valve_err_pct
            if self._debounce("valve", stuck, dt, c.valve_debounce_s):
                self._set("VALVE_STUCK", now)

            p = s["CoolantPressure"]
            if c.pressure_comp_pump_head:
                p -= c.pump_head_kpa_per_lpm2 * s["CoolantFlow"] ** 2
            low_p = p < c.pressure_low_kpa
            if self._debounce("pressure", low_p, dt, c.pressure_debounce_s):
                self._set("LOW_PRESSURE", now)
        else:
            t_batt = None

        # mode and actuator commands
        if any(self.active(n) for n in SAFE_DTCS) or t_batt is None:
            self.mode = "SAFE" if any(self.active(n) for n in SAFE_DTCS) else self.mode
            pump, valve, comp = 100.0, 100.0, 100.0
            if t_batt is None and self.mode != "SAFE":
                pump, valve, comp = c.pump_min_pct, 0.0, 0.0
        else:
            if self.mode != "CHILLER" and t_batt > c.chiller_on_c:
                self.mode = "CHILLER"
            elif self.mode == "CHILLER" and t_batt < c.chiller_off_c:
                self.mode = "RADIATOR"
            pump = min(100.0, max(c.pump_min_pct, c.pump_min_pct + c.pump_gain_pct_per_k * (t_batt - c.chiller_off_c)))
            if self.mode == "CHILLER":
                valve = 100.0
                comp = min(100.0, max(c.comp_min_pct, c.comp_min_pct + c.comp_gain_pct_per_k * (t_batt - c.chiller_off_c - 2.0)))
            else:
                valve, comp = 0.0, 0.0

        # expected pump speed, lagged like the real pump (used by the flow check)
        self.duty_filtered += (pump - self.duty_filtered) * (1.0 - math.exp(-dt / c.pump_tau_s))
        # expected valve position, slew-limited like the real actuator
        step = c.valve_slew_pct_per_s * dt
        self.valve_expected += max(-step, min(step, valve - self.valve_expected))
        self.cmd = {"PumpDutyCmd": pump, "ValvePosCmd": valve, "CompressorReq": comp}

        # derate request to the vehicle controller
        derate = 0.0
        if t_batt is not None and not self.active("SENSOR_T"):
            frac = (t_batt - c.derate_start_c) / (c.derate_full_c - c.derate_start_c)
            derate = 100.0 * min(1.0, max(0.0, frac))
        if self.active("PUMP_FLOW_LOW") or self.active("LOW_PRESSURE"):
            derate = max(derate, c.fault_derate_pct)

        self.tx_counter = (self.tx_counter + 1) % 16
        cmd = dict(self.cmd, CmdCounter=self.tx_counter)
        status = {"Mode": MODES[self.mode], "DeratePct": derate, "DtcBits": self.dtc, "StatusCounter": self.tx_counter}
        return cmd, status
