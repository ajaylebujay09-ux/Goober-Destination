"""Phase 4 experiment: the residential shortcut D.

Same drivers, practice network, more and more traffic. Three ways to route:
  selfish        : everyone takes their fastest route (user equilibrium)
  ours, no rules : our router WITHOUT road-suitability penalties and caps
  ours           : our router WITH them (residential cap, school-zone hours)
Shows: selfish drivers flood D; ours keeps D under its cap; and what that
costs in total vehicle-hours.

Run:  python -m sim.suitability_experiment             (weekday 12:00 and 08:00)
Writes outputs/suitability_D.png and outputs/suitability_D.csv
"""
from __future__ import annotations

from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402

import config  # noqa: E402
from network.suitability import clock, for_route  # noqa: E402
from sim.engine import Simulation  # noqa: E402

ROUTE = "D"
DEFAULT_NS = tuple(range(250, 3001, 250))
COLORS = {"selfish": "#f47230", "ours_no_rules": "#00b894", "ours": "#257de0"}
LABELS = {"selfish": "Selfish (everyone fastest)", "ours_no_rules": "Ours without suitability rules",
          "ours": "Ours with suitability rules"}
INK, INK2, GRID = "#191919", "#666666", "#e7e7e7"


def run_sweep(day: str = "weekday", hhmm: str = "12:00", ns=DEFAULT_NS,
              epsilon: float = 0.10, adoption: float = 1.0) -> pd.DataFrame:
    when = clock(day, hhmm)
    rows = []
    for n in ns:
        with_rules = Simulation(when=when).run_batch(n, epsilon, adoption)
        no_rules = Simulation(when=when, rules_on=False).run_batch(n, epsilon, adoption)
        for name, m in (("selfish", with_rules["selfish"]), ("ours", with_rules["coordinated"]),
                        ("ours_no_rules", no_rules["coordinated"])):
            rows.append({"n_drivers": n, "strategy": name,
                         "d_extra_cars_per_hour": m["split"][ROUTE],
                         "total_vehicle_hours": m["total_vehicle_hours"],
                         "total_co2_kg": m["total_co2_kg"],
                         "max_delay_pct": m["delay_app_drivers"]["max_delay_pct"]})
    return pd.DataFrame(rows)


def cap_for(day: str, hhmm: str) -> float | None:
    sim = Simulation(when=clock(day, hhmm))
    return for_route(sim.network.route(ROUTE), sim.when).cap


def summary(df: pd.DataFrame) -> pd.DataFrame:
    """Per number of drivers: cars on D and total-time cost of the rules."""
    w = df.pivot(index="n_drivers", columns="strategy")
    out = pd.DataFrame({
        "D_selfish": w["d_extra_cars_per_hour"]["selfish"],
        "D_ours": w["d_extra_cars_per_hour"]["ours"],
        "D_ours_no_rules": w["d_extra_cars_per_hour"]["ours_no_rules"],
        "vh_ours_vs_selfish_pct": (w["total_vehicle_hours"]["ours"] / w["total_vehicle_hours"]["selfish"] - 1) * 100,
        "vh_cost_of_rules_pct": (w["total_vehicle_hours"]["ours"] / w["total_vehicle_hours"]["ours_no_rules"] - 1) * 100,
    })
    return out


def _style(ax):
    ax.spines[["top", "right", "left"]].set_visible(False)
    ax.spines["bottom"].set_color("#c2c2c2")
    ax.grid(axis="y", color=GRID, lw=0.8)
    ax.set_axisbelow(True)
    ax.tick_params(colors=INK2, labelsize=9)


def plot(df: pd.DataFrame, cap: float | None, title_when: str, path: Path) -> Path:
    s = summary(df)
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12.5, 4.8), layout="constrained")
    for name in ("selfish", "ours_no_rules", "ours"):
        d = df[df.strategy == name]
        ax1.plot(d.n_drivers, d.d_extra_cars_per_hour, color=COLORS[name], lw=2, marker="o", ms=4,
                 label=LABELS[name])
    if cap is not None:
        ax1.axhline(cap, color=INK, lw=1, ls="--")
        ax1.text(df.n_drivers.min(), cap, f" cap for our drivers: {cap:.0f} cars/h", va="bottom",
                 fontsize=9, color=INK)
    ax1.set_title(f"Extra cars on residential shortcut D ({title_when})", loc="left", fontsize=12, color=INK)
    ax1.set_xlabel("new drivers in the hour", color=INK2, fontsize=9)
    ax1.set_ylabel("extra cars per hour on D", color=INK2, fontsize=9)
    ax1.legend(frameon=False, fontsize=9, loc="upper left")
    _style(ax1)

    ax2.axhline(0, color="#c2c2c2", lw=1)
    ax2.plot(s.index, s.vh_ours_vs_selfish_pct, color=COLORS["ours"], lw=2, marker="o", ms=4,
             label="Ours vs selfish")
    ax2.plot(s.index, s.vh_cost_of_rules_pct, color=COLORS["ours_no_rules"], lw=2, marker="o", ms=4,
             label="Ours vs ours without rules (= cost of protecting D)")
    ax2.set_title("Total vehicle-hours: difference (%)", loc="left", fontsize=12, color=INK)
    ax2.set_xlabel("new drivers in the hour", color=INK2, fontsize=9)
    ax2.set_ylabel("% (above 0 = more total time)", color=INK2, fontsize=9)
    ax2.legend(frameon=False, fontsize=9, loc="upper left")
    _style(ax2)
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=130)
    plt.close(fig)
    return path


def main() -> None:
    out = Path(config.OUTPUT_DIR)
    out.mkdir(parents=True, exist_ok=True)
    frames = []
    for hhmm, note in (("12:00", "weekday 12:00"), ("08:00", "weekday 08:00, school hours")):
        df = run_sweep("weekday", hhmm)
        df.insert(0, "clock", note)
        frames.append(df)
        cap = cap_for("weekday", hhmm)
        name = "suitability_D.png" if hhmm == "12:00" else "suitability_D_school_hours.png"
        plot(df, cap, note, out / name)
        print(f"\n{note}  (cap for our drivers on D: {cap} cars/h)")
        print(summary(df).round(1).to_string())
    pd.concat(frames).to_csv(out / "suitability_D.csv", index=False)
    print(f"\nSaved {out / 'suitability_D.png'}, {out / 'suitability_D_school_hours.png'}, "
          f"{out / 'suitability_D.csv'}")


if __name__ == "__main__":
    main()
