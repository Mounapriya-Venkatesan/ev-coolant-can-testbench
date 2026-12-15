"""Lumped thermal model of an EV battery coolant loop.

Blocks: battery pack (one thermal mass), coolant (one thermal mass), electric coolant
pump with a first-order speed lag, 3-way valve that splits flow between a refrigerant
chiller and a front radiator, chiller driven by an electric A/C compressor, radiator
to ambient air, and a pressurized loop whose static pressure falls if coolant leaks.

Heat exchangers use the effectiveness-NTU method: Q = eps * C_dot * dT, with
eps = 1 - exp(-UA / C_dot) for the cold plate. All parameter values are illustrative
round numbers for a mid-size pack, not data for any real vehicle.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

CP_COOLANT = 3500.0  # J/(kg K), 50/50 glycol-water
RHO_COOLANT = 1.05  # kg/L


@dataclass
class PlantConfig:
    batt_heat_cap_j_per_k: float = 300e3  # ~300 kg of cells and modules
    coolant_heat_cap_j_per_k: float = 6.0 * RHO_COOLANT * CP_COOLANT  # 6 L in the loop
    ua_cold_plate_w_per_k: float = 1000.0
    ua_batt_ambient_w_per_k: float = 5.0
    pump_max_flow_lpm: float = 20.0
    pump_max_rpm: float = 4500.0
    pump_tau_s: float = 0.5
    pump_heat_w: float = 60.0  # at full speed
    valve_slew_pct_per_s: float = 20.0  # full travel in 5 s
    chiller_max_w: float = 8000.0  # at 100 % compressor
    chiller_eff: float = 0.8
    chiller_loss_per_k: float = 0.015  # A/C capacity falls 1.5 %/K of ambient above 25 C (hotter condenser)
    t_evap_c: float = 3.0
    radiator_eff: float = 0.5
    p_static_kpa: float = 100.0  # gauge pressure of the filled loop
    p_pump_kpa_per_lpm2: float = 0.15  # pump head seen by the pressure sensor
    cavitation_start_kpa: float = 50.0  # below this the pump starts losing flow
    cavitation_full_kpa: float = 20.0  # at or below this the pump moves no coolant
    noise_temp_c: float = 0.1
    noise_flow_lpm: float = 0.05
    noise_pressure_kpa: float = 0.5
    seed: int = 7


@dataclass
class Faults:
    """Hardware faults injected into the plant. Times are in seconds from start."""
    pump_stall_at: float | None = None
    valve_stuck_at: float | None = None  # valve freezes where it is
    compressor_fail_at: float | None = None
    leak_at: float | None = None
    leak_kpa_per_s: float = 0.0
    batt_sensor_at: float | None = None
    batt_sensor_value_c: float | None = None  # e.g. -40 for an open NTC, 150 for a short


@dataclass
class CoolantLoop:
    cfg: PlantConfig = field(default_factory=PlantConfig)
    t_batt_c: float = 30.0
    t_coolant_c: float = 30.0
    t_amb_c: float = 25.0
    pump_frac: float = 0.0
    valve_frac: float = 0.0  # share of flow through the chiller
    p_static_kpa: float | None = None
    faults: Faults = field(default_factory=Faults)

    def __post_init__(self):
        self.rng = random.Random(self.cfg.seed)
        if self.p_static_kpa is None:
            self.p_static_kpa = self.cfg.p_static_kpa
        self.t = 0.0
        self._valve_frozen = False
        self.last = {"q_cp": 0.0, "q_ch": 0.0, "q_rad": 0.0, "flow_lpm": 0.0, "t_inlet": self.t_coolant_c}

    # --- physics -------------------------------------------------------------------
    def flow_lpm(self) -> float:
        c = self.cfg
        p = self.p_static_kpa
        cav = min(1.0, max(0.0, (p - c.cavitation_full_kpa) / (c.cavitation_start_kpa - c.cavitation_full_kpa)))
        return c.pump_max_flow_lpm * self.pump_frac * cav

    def step(self, dt: float, cmd: dict, q_gen_w: float) -> None:
        """Advance dt seconds. cmd holds PumpDutyCmd, ValvePosCmd, CompressorReq in %."""
        c, f = self.cfg, self.faults
        t = self.t
        # pump: first-order lag to commanded duty, or stalled
        target = 0.0 if (f.pump_stall_at is not None and t >= f.pump_stall_at) else cmd["PumpDutyCmd"] / 100.0
        self.pump_frac += (target - self.pump_frac) * (1.0 - math.exp(-dt / c.pump_tau_s))
        # valve: rate-limited toward command unless stuck
        if f.valve_stuck_at is not None and t >= f.valve_stuck_at:
            self._valve_frozen = True
        if not self._valve_frozen:
            err = cmd["ValvePosCmd"] / 100.0 - self.valve_frac
            max_step = c.valve_slew_pct_per_s / 100.0 * dt
            self.valve_frac += max(-max_step, min(max_step, err))
        # leak
        if f.leak_at is not None and t >= f.leak_at:
            self.p_static_kpa = max(0.0, self.p_static_kpa - f.leak_kpa_per_s * dt)

        flow = self.flow_lpm()
        c_dot = flow / 60.0 * RHO_COOLANT * CP_COOLANT  # W/K
        if c_dot > 1e-6:
            eps_cp = 1.0 - math.exp(-c.ua_cold_plate_w_per_k / c_dot)
            q_cp = eps_cp * c_dot * (self.t_batt_c - self.t_coolant_c)
            comp = 0.0 if (f.compressor_fail_at is not None and t >= f.compressor_fail_at) else cmd["CompressorReq"] / 100.0
            q_ch = 0.0
            if comp > 0.0:
                q_ch = self.valve_frac * c.chiller_eff * c_dot * (self.t_coolant_c - c.t_evap_c)
                cap = c.chiller_max_w * max(0.0, 1.0 - c.chiller_loss_per_k * max(0.0, self.t_amb_c - 25.0))
                q_ch = max(0.0, min(q_ch, comp * cap))
            q_rad = (1.0 - self.valve_frac) * c.radiator_eff * c_dot * (self.t_coolant_c - self.t_amb_c)
            t_inlet = self.t_coolant_c - (q_ch + q_rad) / c_dot
        else:
            q_cp = q_ch = q_rad = 0.0
            t_inlet = self.t_coolant_c
        q_amb = c.ua_batt_ambient_w_per_k * (self.t_batt_c - self.t_amb_c)
        q_pump = c.pump_heat_w * self.pump_frac
        self.t_batt_c += (q_gen_w - q_cp - q_amb) / c.batt_heat_cap_j_per_k * dt
        self.t_coolant_c += (q_cp - q_ch - q_rad + q_pump) / c.coolant_heat_cap_j_per_k * dt
        self.t += dt
        self.last = {"q_cp": q_cp, "q_ch": q_ch, "q_rad": q_rad, "flow_lpm": flow, "t_inlet": t_inlet}

    # --- sensors -------------------------------------------------------------------
    def sensors(self) -> dict:
        """Noisy sensor readings, as the plant ECU would publish them on CAN."""
        c, f, g = self.cfg, self.faults, self.rng.gauss
        flow = self.last["flow_lpm"]
        batt = self.t_batt_c + g(0, c.noise_temp_c)
        if f.batt_sensor_at is not None and self.t >= f.batt_sensor_at:
            batt = f.batt_sensor_value_c
        return {
            "CoolantInletTemp": self.last["t_inlet"] + g(0, c.noise_temp_c),
            "CoolantOutletTemp": self.t_coolant_c + g(0, c.noise_temp_c),
            "BattTempMax": batt,
            "AmbientTemp": self.t_amb_c,
            "CoolantFlow": max(0.0, flow + g(0, c.noise_flow_lpm)),
            "CoolantPressure": max(0.0, self.p_static_kpa + c.p_pump_kpa_per_lpm2 * flow**2 + g(0, c.noise_pressure_kpa)),
            "ValvePosFb": 100.0 * self.valve_frac,
            "PumpSpeedFb": c.pump_max_rpm * self.pump_frac,
        }
