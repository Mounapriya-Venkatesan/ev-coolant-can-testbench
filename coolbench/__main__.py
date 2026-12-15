"""Command line: python -m coolbench {run,sweep} ..."""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

from .ecu import ECUConfig
from .harness import load_suite, run_case
from .report import plot_sweep, write_reports, write_trace_csv

ROOT = Path(__file__).resolve().parent.parent


def cmd_run(a) -> int:
    cfg = ECUConfig.load(a.ecu_config)
    cases = load_suite(a.suite)
    if a.only:
        cases = [c for c in cases if c["id"] in a.only]
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    results = []
    for case in cases:
        log = out / f"{case['id']}.asc" if a.log_asc else None
        res = run_case(case, cfg, log_path=log, interface=a.interface, channel=a.channel)
        if a.csv:
            write_trace_csv(res, out / f"{case['id']}.csv")
        results.append(res)
        print(f"{case['id']:5} {'PASS' if res.passed else 'FAIL'}  {case['name']}")
        for c in res.checks:
            if not c["passed"]:
                print(f"        FAIL {c['type']}: {c['measured']}")
    write_reports(results, out, cfg, f"Thermal ECU validation: {cfg.name}")
    n = sum(r.passed for r in results)
    print(f"{n}/{len(results)} passed; report: {out / 'report.md'}")
    return 0 if n == len(results) else 1


def cmd_sweep(a) -> int:
    cfg = ECUConfig.load(a.ecu_config)
    ambients = [float(x) for x in a.ambients.split(",")]
    heats = [float(x) for x in a.heats_kw.split(",")]
    rows = []
    for amb in ambients:
        for h in heats:
            case = {"id": f"SW_{amb:g}_{h:g}", "name": "sweep", "duration_s": a.duration,
                    "ambient_c": amb, "t_batt0_c": a.t_batt0, "heat_w": [[0, h * 1000]], "criteria": []}
            res = run_case(case, cfg)
            m = max(res.trace["t_batt"])
            der = max(res.trace["derate"])
            rows.append({"ambient_c": amb, "heat_kw": h, "max_batt_c": round(m, 2), "max_derate_pct": der,
                         "meets_limit": m < a.limit})
            print(f"ambient {amb:5.1f} C  heat {h:4.1f} kW  max battery {m:6.2f} C  derate {der:5.1f} %")
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "sweep.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    (out / "sweep.json").write_text(json.dumps(rows, indent=2))
    plot_sweep(rows, ambients, heats, a.limit, out / "sweep.png")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="coolbench", description="EV coolant loop thermal ECU test bench")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run the validation suite")
    r.add_argument("--ecu-config", default=str(ROOT / "configs" / "ecu_v3.yaml"))
    r.add_argument("--suite", default=str(ROOT / "suites" / "thermal_suite.yaml"))
    r.add_argument("--out", default="reports/run")
    r.add_argument("--only", nargs="*")
    r.add_argument("--log-asc", action="store_true", help="write a Vector ASC log of every CAN frame")
    r.add_argument("--csv", action="store_true", help="write a CSV trace per case")
    r.add_argument("--interface", default="virtual", help="python-can interface, e.g. socketcan")
    r.add_argument("--channel", default="coolbench", help="e.g. vcan0 with --interface socketcan")
    r.set_defaults(func=cmd_run)
    s = sub.add_parser("sweep", help="fast-charge envelope over ambient temperature and heat load")
    s.add_argument("--ecu-config", default=str(ROOT / "configs" / "ecu_v3.yaml"))
    s.add_argument("--ambients", default="25,30,35,40,45")
    s.add_argument("--heats-kw", default="4,6,8,10")
    s.add_argument("--duration", type=float, default=1500)
    s.add_argument("--t-batt0", type=float, default=30)
    s.add_argument("--limit", type=float, default=40)
    s.add_argument("--out", default="reports/sweep")
    s.set_defaults(func=cmd_sweep)
    a = p.parse_args(argv)
    return a.func(a)


if __name__ == "__main__":
    sys.exit(main())
