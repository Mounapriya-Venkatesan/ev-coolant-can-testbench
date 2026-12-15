"""Markdown report, JSON results, JUnit XML for CI, plots and CSV traces."""
from __future__ import annotations

import csv
import json
from pathlib import Path
from xml.sax.saxutils import escape

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from .ecu import DTC  # noqa: E402
from .harness import MODE_NAMES  # noqa: E402


def plot_case(res, path: Path) -> None:
    tr = res.trace
    t = [x / 60.0 for x in tr["t"]]
    fig, ax = plt.subplots(3, 1, figsize=(8, 7), sharex=True)
    ax[0].plot(t, tr["t_batt"], label="battery (true)")
    ax[0].plot(t, tr["t_coolant"], label="coolant (true)")
    ax[0].plot(t, tr["t_inlet"], label="cold-plate inlet (true)", alpha=0.7)
    ax[0].set_ylabel("temperature [C]")
    ax[0].legend(loc="best", fontsize=8)
    ax[1].plot(t, tr["flow"], label="flow [L/min]")
    ax[1].plot(t, [p / 10 for p in tr["pressure"]], label="pressure [kPa/10]")
    ax[1].plot(t, [q / 1000 for q in tr["q_ch"]], label="chiller [kW]")
    ax[1].legend(loc="best", fontsize=8)
    ax[2].plot(t, tr["pump_cmd"], label="pump cmd [%]")
    ax[2].plot(t, tr["valve"], label="valve to chiller [%]")
    ax[2].plot(t, tr["comp_cmd"], label="compressor [%]")
    ax[2].plot(t, tr["derate"], label="derate [%]", linewidth=2)
    ax[2].set_xlabel("time [min]")
    ax[2].legend(loc="best", fontsize=8)
    fig.suptitle(f"{res.case['id']} {res.case['name']}: {'PASS' if res.passed else 'FAIL'}")
    fig.tight_layout()
    fig.savefig(path, dpi=90)
    plt.close(fig)


def write_trace_csv(res, path: Path) -> None:
    tr = res.trace
    keys = list(tr)
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(keys)
        for row in zip(*(tr[k] for k in keys)):
            w.writerow([f"{v:.4g}" if isinstance(v, float) else v for v in row])


def dtc_names(bits: int) -> list[str]:
    return [n for n, b in DTC.items() if bits & (1 << b)]


def write_reports(results, out: Path, ecu_cfg, title: str) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    summary = {"ecu_config": ecu_cfg.to_dict(), "cases": []}
    lines = [f"# {title}", "", f"ECU configuration: `{ecu_cfg.name}`", "",
             "| Case | Name | Result | Max battery [C] | DTCs at end | Final mode | Bus load |",
             "|---|---|---|---|---|---|---|"]
    for r in results:
        tr = r.trace
        lines.append(f"| {r.case['id']} | {r.case['name']} | {'PASS' if r.passed else '**FAIL**'} | "
                     f"{max(tr['t_batt']):.2f} | {', '.join(dtc_names(tr['dtc'][-1])) or 'none'} | "
                     f"{MODE_NAMES[tr['mode'][-1]]} | {100 * r.bus_load:.2f} % |")
        summary["cases"].append({
            "id": r.case["id"], "name": r.case["name"], "passed": r.passed, "checks": r.checks,
            "max_batt_c": max(tr["t_batt"]), "dtcs": dtc_names(tr["dtc"][-1]),
            "bus_load": r.bus_load, "frames": r.frames,
        })
        plot_case(r, out / f"{r.case['id']}.png")
    n_pass = sum(r.passed for r in results)
    lines += ["", f"**{n_pass}/{len(results)} passed**", "", "## Checks", ""]
    for r in results:
        lines.append(f"### {r.case['id']} {r.case['name']} ({', '.join(r.case.get('req', []))})")
        lines.append("")
        for c in r.checks:
            lines.append(f"- {'PASS' if c['passed'] else 'FAIL'} `{c['type']}`: {c['measured']}")
        lines.append(f"\n![{r.case['id']}]({r.case['id']}.png)\n")
    (out / "report.md").write_text("\n".join(lines) + "\n")
    (out / "results.json").write_text(json.dumps(summary, indent=2))
    # JUnit XML so a Jenkins junit step can show per-case results
    xml = [f'<testsuite name="{escape(title)}" tests="{len(results)}" failures="{len(results) - n_pass}">']
    for r in results:
        xml.append(f'  <testcase classname="thermal_suite" name="{r.case["id"]} {escape(r.case["name"])}">')
        if not r.passed:
            msg = "; ".join(c["measured"] for c in r.checks if not c["passed"])
            xml.append(f'    <failure message="{escape(msg, {chr(34): "&quot;"})}"/>')
        xml.append("  </testcase>")
    xml.append("</testsuite>")
    (out / "junit.xml").write_text("\n".join(xml) + "\n")
    return summary


def plot_sweep(rows, ambients, heats, limit_c: float, path: Path) -> None:
    grid = [[next(r["max_batt_c"] for r in rows if r["ambient_c"] == a and r["heat_kw"] == h) for a in ambients] for h in heats]
    fig, ax = plt.subplots(figsize=(7, 4))
    im = ax.imshow(grid, origin="lower", cmap="coolwarm", aspect="auto")
    ax.set_xticks(range(len(ambients)), [f"{a:g}" for a in ambients])
    ax.set_yticks(range(len(heats)), [f"{h:g}" for h in heats])
    ax.set_xlabel("ambient [C]")
    ax.set_ylabel("battery heat during charge [kW]")
    for i, h in enumerate(heats):
        for j, a in enumerate(ambients):
            v = grid[i][j]
            ax.text(j, i, f"{v:.1f}" + ("" if v < limit_c else "*"), ha="center", va="center", fontsize=9)
    fig.colorbar(im, label="max battery temperature [C]")
    ax.set_title(f"Max battery temperature over a 25 min charge (* = at or above {limit_c:g} C)")
    fig.tight_layout()
    fig.savefig(path, dpi=90)
    plt.close(fig)
