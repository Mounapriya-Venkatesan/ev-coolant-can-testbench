"""Closed-loop runner: plant <-> CAN <-> ECU, plus pass/fail evaluation."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .canbus import CMD, SENS_1, SENS_2, STATUS, BusFaults, Link
from .ecu import DTC, MODES, ECUConfig, ThermalECU
from .plant import CoolantLoop, Faults, PlantConfig

PLANT_DT = 0.05
ECU_DT = 0.1
MODE_NAMES = {v: k for k, v in MODES.items()}
SENS_1_KEYS = ("CoolantInletTemp", "CoolantOutletTemp", "BattTempMax", "AmbientTemp")
SENS_2_KEYS = ("CoolantFlow", "CoolantPressure", "ValvePosFb", "PumpSpeedFb")


def load_suite(path: str | Path) -> list[dict]:
    data = yaml.safe_load(Path(path).read_text())
    return data["cases"]


def heat_at(profile: list, t: float) -> float:
    q = 0.0
    for start, watts in profile:
        if t >= start:
            q = watts
    return q


@dataclass
class Result:
    case: dict
    trace: dict
    checks: list = field(default_factory=list)
    bus_load: float = 0.0
    frames: int = 0

    @property
    def passed(self) -> bool:
        return all(c["passed"] for c in self.checks)


def run_case(case: dict, ecu_cfg: ECUConfig, plant_cfg: PlantConfig | None = None,
             log_path: str | Path | None = None, interface: str = "virtual", channel: str = "coolbench") -> Result:
    plant_cfg = plant_cfg or PlantConfig(**case.get("plant", {}))
    pf = case.get("faults", {})
    faults = Faults(**{k: v for k, v in pf.items() if k in Faults.__dataclass_fields__})
    bf = case.get("bus_faults", {})
    bus_faults = BusFaults(
        drop_ids={int(k, 0) if isinstance(k, str) else k: tuple(v) for k, v in bf.get("drop_ids", {}).items()},
        freeze_counter={int(k, 0) if isinstance(k, str) else k: v for k, v in bf.get("freeze_counter", {}).items()},
    )
    plant = CoolantLoop(cfg=plant_cfg, t_batt_c=case.get("t_batt0_c", 30.0),
                        t_coolant_c=case.get("t_coolant0_c", case.get("t_batt0_c", 30.0)),
                        t_amb_c=case.get("ambient_c", 25.0), faults=faults)
    ecu = ThermalECU(ecu_cfg)
    link = Link(interface=interface, channel=channel, faults=bus_faults, log_path=log_path)
    duration = float(case["duration_s"])
    profile = case.get("heat_w", [[0, 0]])
    honor_derate = case.get("honor_derate", True)

    keys = ["t", "t_batt", "t_coolant", "t_inlet", "flow", "pressure", "valve", "pump", "q_ch", "q_rad",
            "mode", "derate", "dtc", "pump_cmd", "valve_cmd", "comp_cmd", "batt_sensor", "flow_expected"]
    tr = {k: [] for k in keys}
    cmd = {"PumpDutyCmd": 0.0, "ValvePosCmd": 0.0, "CompressorReq": 0.0}
    status = {"Mode": MODES["RADIATOR"], "DeratePct": 0.0, "DtcBits": 0}
    n_ecu = int(round(duration / ECU_DT))
    sub = int(round(ECU_DT / PLANT_DT))
    try:
        for k in range(n_ecu + 1):
            t = round(k * ECU_DT, 6)
            sens = plant.sensors()
            link.plant_send(SENS_1, {n: sens[n] for n in SENS_1_KEYS}, t)
            link.plant_send(SENS_2, {n: sens[n] for n in SENS_2_KEYS}, t)
            for fid, sig in link.ecu_receive():
                ecu.receive(fid, sig, t)
            ecu_cmd, ecu_status = ecu.step(t, ECU_DT)
            link.ecu_send(CMD, ecu_cmd, t)
            link.ecu_send(STATUS, ecu_status, t)
            for fid, sig in link.plant_receive():
                if fid == CMD:
                    cmd = {n: sig[n] for n in ("PumpDutyCmd", "ValvePosCmd", "CompressorReq")}
                elif fid == STATUS:
                    status = sig
            # record what the ECU decided at time t, and the true plant state
            tr["t"].append(t)
            tr["t_batt"].append(plant.t_batt_c)
            tr["t_coolant"].append(plant.t_coolant_c)
            tr["t_inlet"].append(plant.last["t_inlet"])
            tr["flow"].append(plant.last["flow_lpm"])
            tr["pressure"].append(sens["CoolantPressure"])
            tr["valve"].append(100.0 * plant.valve_frac)
            tr["pump"].append(100.0 * plant.pump_frac)
            tr["q_ch"].append(plant.last["q_ch"])
            tr["q_rad"].append(plant.last["q_rad"])
            tr["mode"].append(int(status["Mode"]))
            tr["derate"].append(float(status["DeratePct"]))
            tr["dtc"].append(int(status["DtcBits"]))
            tr["pump_cmd"].append(cmd["PumpDutyCmd"])
            tr["valve_cmd"].append(cmd["ValvePosCmd"])
            tr["comp_cmd"].append(cmd["CompressorReq"])
            tr["batt_sensor"].append(sens["BattTempMax"])
            tr["flow_expected"].append(plant_cfg.pump_max_flow_lpm * plant.pump_frac)
            if k == n_ecu:
                break
            # the vehicle honors the ECU's derate request by cutting charge/drive power
            scale = 1.0 - float(status["DeratePct"]) / 100.0 if honor_derate else 1.0
            for _ in range(sub):
                plant.step(PLANT_DT, cmd, heat_at(profile, plant.t) * scale)
    finally:
        link.close()
    res = Result(case=case, trace=tr, bus_load=link.bus_load(duration), frames=link.frames_sent)
    res.checks = [evaluate(c, tr, ecu) for c in case.get("criteria", [])]
    return res


# --- pass/fail criteria ------------------------------------------------------------
def _first(tr, pred):
    for i, t in enumerate(tr["t"]):
        if pred(i):
            return t
    return None


def _dtc_time(tr, name):
    bit = 1 << DTC[name]
    return _first(tr, lambda i: tr["dtc"][i] & bit)


def evaluate(crit: dict, tr: dict, ecu: ThermalECU) -> dict:
    kind = crit["type"]
    passed, measured = False, ""
    if kind == "max_batt_temp_below":
        m = max(tr["t_batt"])
        passed, measured = m < crit["value"], f"max battery {m:.2f} C"
    elif kind == "no_dtc":
        names = [n for n, b in DTC.items() if tr["dtc"][-1] & (1 << b)]
        passed, measured = not names, "none" if not names else ", ".join(names)
    elif kind == "only_dtcs":
        names = [n for n, b in DTC.items() if tr["dtc"][-1] & (1 << b)]
        extra = [n for n in names if n not in crit["dtcs"]]
        passed, measured = not extra, ", ".join(names) or "none"
    elif kind == "dtc_within":
        t = _dtc_time(tr, crit["dtc"])
        if t is None:
            measured = f"{crit['dtc']} never set"
        else:
            delay = t - crit["after"]
            passed = 0 <= delay <= crit["within"]
            measured = f"{crit['dtc']} at {t:.1f} s ({delay:+.1f} s)"
    elif kind == "mode_reached":
        code = MODES[crit["mode"]]
        t = _first(tr, lambda i: tr["mode"][i] == code)
        passed, measured = t is not None, f"{crit['mode']} at {t:.1f} s" if t is not None else "never"
    elif kind == "mode_at_end":
        m = MODE_NAMES[tr["mode"][-1]]
        passed, measured = m == crit["mode"], m
    elif kind == "derate_before_temp":
        t_hot = _first(tr, lambda i: tr["t_batt"][i] > crit["temp"])
        t_der = _first(tr, lambda i: tr["derate"][i] > 0)
        passed = t_der is not None and (t_hot is None or t_der <= t_hot)
        measured = f"derate at {t_der if t_der is None else round(t_der, 1)} s, battery > {crit['temp']} C at {t_hot if t_hot is None else round(t_hot, 1)} s"
    elif kind == "derate_at_least":
        m = max(tr["derate"])
        passed, measured = m >= crit["value"], f"max derate {m:.0f} %"
    elif kind == "no_derate":
        m = max(tr["derate"])
        passed, measured = m == 0, f"max derate {m:.0f} %"
    elif kind == "compressor_never_on":
        m = max(tr["comp_cmd"])
        passed, measured = m == 0, f"max compressor request {m:.0f} %"
    elif kind == "dtc_before_flow_loss":
        # flow loss = how far the true flow is below what the pump would move at its current speed
        t_dtc = _dtc_time(tr, crit["dtc"])
        t0 = crit.get("after", 0.0)
        t_loss = _first(tr, lambda i: tr["t"][i] >= t0 and tr["flow_expected"][i] > 0
                        and tr["flow"][i] < (1 - crit["loss_frac"]) * tr["flow_expected"][i])
        passed = t_dtc is not None and (t_loss is None or t_dtc <= t_loss)
        measured = f"{crit['dtc']} at {None if t_dtc is None else round(t_dtc, 1)} s, flow -{int(crit['loss_frac']*100)}% at {None if t_loss is None else round(t_loss, 1)} s"
    else:
        raise ValueError(f"unknown criterion type {kind!r}")
    return {"type": kind, "spec": crit, "passed": bool(passed), "measured": measured}
