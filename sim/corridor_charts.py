"""Phase 5: the three key charts, on the REAL corridor (or the practice network).

  1. strategy comparison : ours vs naive vs selfish (total time, CO2, worst delay)
  2. fairness curve      : savings and worst delay as epsilon grows
  3. adoption curve      : savings as more drivers use the app

Run:  python -m sim.corridor_charts                 (default real corridor)
      python -m sim.corridor_charts waterloo
      python -m sim.corridor_charts practice        (the hand-made practice network)
Writes outputs/charts_<name>_{strategies,fairness,adoption}.png and charts_<name>.csv
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Callable

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import config  # noqa: E402

EPSILONS = (0.0, 0.02, 0.05, 0.10, 0.15, 0.20, 0.30, 0.50)
ADOPTIONS = (0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0)
DEFAULT_EPS, DEFAULT_ADOPTION = 0.10, 0.6
CORRIDOR_CLOCK = ("weekday", "08:00")
COLORS = {"coordinated": "#257de0", "naive": "#00b894", "selfish": "#f47230"}
LABELS = {"coordinated": "Ours", "naive": "Naive (every 2nd → 2nd-best)", "selfish": "Selfish"}
INK, INK2, GRID = "#191919", "#666666", "#e7e7e7"


# ------------------------------------------------------------------ scenarios
def corridor_factory(name: str):
    """(make_sim, n_drivers, title) for a real corridor saved by network.osm_corridor."""
    from network.osm_corridor import load_corridor
    from network.trip_network import build_trip_network, depart_timestamp
    from sim.trip_engine import TripSimulation
    c = load_corridor(name)
    return routes_factory(c["routes"], c["title"], c["origin"]["label"], c["destination"]["label"])


def routes_factory(routes: list, title: str, o_label: str = "Start", d_label: str = "End"):
    from network.trip_network import build_trip_network, depart_timestamp
    from sim.trip_engine import TripSimulation
    from network.trip_network import background_vph
    net = build_trip_network(routes)
    depart = depart_timestamp(*CORRIDOR_CLOCK)
    # number of drivers = the corridor's spare capacity at that time (sum over routes of
    # the smallest spare capacity on each route), so the charts show real congestion
    bg = background_vph(net, depart, at_arrival=False)
    spare = 0.0
    for r in range(net.n_routes):
        m = net.app_incidence[r] if net.app_incidence[r].any() else net.incidence[r]
        spare += max(0.0, float((net.capacity[m] - bg[m]).min()))
    n = int(max(200, round(spare / 100) * 100))
    return (lambda: TripSimulation(net, depart, o_label, d_label)), n, title


def practice_factory():
    from network.suitability import clock
    from sim.engine import Simulation
    return (lambda: Simulation(when=clock(*CORRIDOR_CLOCK))), 1500, "Practice network (Mississauga → Union)"


# ------------------------------------------------------------------ runs
def _pct(base, new):
    return (base - new) / base * 100 if base else 0.0


def _row(m: dict, **extra) -> dict:
    s, c, nv = m["selfish"], m["coordinated"], m["naive"]
    return {**extra,
            "vh_selfish": s["total_vehicle_hours"], "vh_ours": c["total_vehicle_hours"],
            "vh_naive": nv["total_vehicle_hours"],
            "vh_saved_ours_pct": _pct(s["total_vehicle_hours"], c["total_vehicle_hours"]),
            "vh_saved_naive_pct": _pct(s["total_vehicle_hours"], nv["total_vehicle_hours"]),
            "co2_saved_ours_pct": _pct(s["total_co2_kg"], c["total_co2_kg"]),
            "co2_saved_naive_pct": _pct(s["total_co2_kg"], nv["total_co2_kg"]),
            "max_delay_ours_pct": c["delay_app_drivers"]["max_delay_pct"],
            "max_delay_naive_pct": nv["delay_app_drivers"]["max_delay_pct"],
            "avg_delay_ours_min": c["delay_app_drivers"]["avg_delay_min"],
            "residential_ours": c["residential_new_vehicles"], "residential_selfish": s["residential_new_vehicles"]}


def run_all(make_sim: Callable, n: int) -> pd.DataFrame:
    # repair=True: final fairness check before departure (see repair_fairness)
    rows = [_row(make_sim().run_batch(n, DEFAULT_EPS, DEFAULT_ADOPTION, repair=True), chart="strategies",
                 epsilon=DEFAULT_EPS, adoption=DEFAULT_ADOPTION, n_drivers=n)]
    for eps in EPSILONS:
        rows.append(_row(make_sim().run_batch(n, eps, DEFAULT_ADOPTION, repair=True), chart="fairness",
                         epsilon=eps, adoption=DEFAULT_ADOPTION, n_drivers=n))
    for a in ADOPTIONS:
        rows.append(_row(make_sim().run_batch(n, DEFAULT_EPS, a, repair=True), chart="adoption",
                         epsilon=DEFAULT_EPS, adoption=a, n_drivers=n))
    return pd.DataFrame(rows)


# ------------------------------------------------------------------ plots
def _style(ax, ylabel=None, xlabel=None):
    ax.spines[["top", "right", "left"]].set_visible(False)
    ax.spines["bottom"].set_color("#c2c2c2")
    ax.grid(axis="y", color=GRID, lw=0.8)
    ax.set_axisbelow(True)
    ax.tick_params(colors=INK2, labelsize=9)
    if ylabel:
        ax.set_ylabel(ylabel, color=INK2, fontsize=9)
    if xlabel:
        ax.set_xlabel(xlabel, color=INK2, fontsize=9)


def plot_all(df: pd.DataFrame, title: str, prefix: Path) -> list[Path]:
    prefix.parent.mkdir(parents=True, exist_ok=True)
    paths = []
    n = int(df.n_drivers.iloc[0])

    # 1. strategy comparison
    s = df[df.chart == "strategies"].iloc[0]
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(12, 4.4), layout="constrained")
    x = np.arange(2)
    for i, (k, lab) in enumerate((("ours", LABELS["coordinated"]), ("naive", LABELS["naive"]))):
        vals = [s[f"vh_saved_{k}_pct"], s[f"co2_saved_{k}_pct"]]
        bars = a1.bar(x + (i - 0.5) * 0.36, vals, 0.33, color=COLORS["coordinated" if k == "ours" else "naive"],
                      label=lab)
        a1.bar_label(bars, fmt="%.1f%%", fontsize=8, color=INK, padding=2)
    a1.axhline(0, color="#c2c2c2", lw=1)
    a1.set_xticks(x, ["Total vehicle-hours", "CO₂"])
    a1.set_title("Saved vs everyone selfish (%)", loc="left", fontsize=11, color=INK)
    a1.legend(frameon=False, fontsize=9)
    _style(a1, "% saved (above 0 = better)")
    vals = [s.max_delay_ours_pct, s.max_delay_naive_pct]
    bars = a2.bar([0, 1], vals, 0.5, color=[COLORS["coordinated"], COLORS["naive"]])
    a2.bar_label(bars, fmt="%.1f%%", fontsize=8, color=INK, padding=2)
    a2.axhline(DEFAULT_EPS * 100, color=INK, lw=1, ls="--")
    a2.text(1.3, DEFAULT_EPS * 100, f" ε = {DEFAULT_EPS:.0%}", va="center", fontsize=9, color=INK)
    a2.set_xticks([0, 1], [LABELS["coordinated"], LABELS["naive"]])
    a2.set_title("Worst delay for an app driver (% slower than fastest)", loc="left", fontsize=11, color=INK)
    _style(a2, "%")
    fig.suptitle(f"{title} · {n:,} drivers, {DEFAULT_ADOPTION:.0%} use the app, ε = {DEFAULT_EPS}",
                 x=0.01, ha="left", fontsize=12, color=INK)
    p = prefix.with_name(prefix.name + "_strategies.png"); fig.savefig(p, dpi=130); plt.close(fig); paths.append(p)

    # 2. fairness curve
    f = df[df.chart == "fairness"]
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(12, 4.4), layout="constrained")
    a1.plot(f.epsilon * 100, f.vh_saved_ours_pct, color=COLORS["coordinated"], lw=2, marker="o", ms=4)
    a1.axhline(0, color="#c2c2c2", lw=1)
    a1.set_title("Total time saved vs selfish (%)", loc="left", fontsize=11, color=INK)
    _style(a1, "% saved", "ε: most extra time a driver accepts (%)")
    a2.plot(f.epsilon * 100, f.max_delay_ours_pct, color=COLORS["coordinated"], lw=2, marker="o", ms=4,
            label="Worst app-driver delay")
    a2.plot(f.epsilon * 100, f.epsilon * 100, color=INK, lw=1, ls="--", label="Promise (= ε)")
    a2.set_title("Worst delay for an app driver (%)", loc="left", fontsize=11, color=INK)
    a2.legend(frameon=False, fontsize=9)
    _style(a2, "% slower than fastest", "ε (%)")
    fig.suptitle(f"Fairness curve · {title} · {n:,} drivers, {DEFAULT_ADOPTION:.0%} adoption",
                 x=0.01, ha="left", fontsize=12, color=INK)
    p = prefix.with_name(prefix.name + "_fairness.png"); fig.savefig(p, dpi=130); plt.close(fig); paths.append(p)

    # 3. adoption curve
    a = df[df.chart == "adoption"]
    fig, ax = plt.subplots(figsize=(8, 4.4), layout="constrained")
    ax.plot(a.adoption * 100, a.vh_saved_ours_pct, color=COLORS["coordinated"], lw=2, marker="o", ms=4,
            label=LABELS["coordinated"])
    ax.plot(a.adoption * 100, a.vh_saved_naive_pct, color=COLORS["naive"], lw=2, marker="o", ms=4,
            label=LABELS["naive"])
    ax.axhline(0, color="#c2c2c2", lw=1)
    ax.set_title(f"Adoption curve · {title}", loc="left", fontsize=12, color=INK)
    ax.legend(frameon=False, fontsize=9)
    _style(ax, "total time saved vs selfish (%)", "share of drivers using the app (%)")
    p = prefix.with_name(prefix.name + "_adoption.png"); fig.savefig(p, dpi=130); plt.close(fig); paths.append(p)
    return paths


def main() -> None:
    name = sys.argv[1] if len(sys.argv) > 1 else config.DEFAULT_CORRIDOR
    make_sim, n, title = practice_factory() if name == "practice" else corridor_factory(name)
    df = run_all(make_sim, n)
    out = Path(config.OUTPUT_DIR)
    out.mkdir(parents=True, exist_ok=True)
    df.to_csv(out / f"charts_{name}.csv", index=False)
    paths = plot_all(df, title, out / f"charts_{name}")
    s = df[df.chart == "strategies"].iloc[0]
    print(f"{title}: {n:,} drivers, {DEFAULT_ADOPTION:.0%} adoption, ε = {DEFAULT_EPS}")
    print(f"  total time saved vs selfish: ours {s.vh_saved_ours_pct:.1f}%, naive {s.vh_saved_naive_pct:.1f}%")
    print(f"  CO2 saved vs selfish:        ours {s.co2_saved_ours_pct:.1f}%, naive {s.co2_saved_naive_pct:.1f}%")
    print(f"  worst app-driver delay:      ours {s.max_delay_ours_pct:.1f}%, naive {s.max_delay_naive_pct:.1f}%")
    print("Saved:", ", ".join(str(p) for p in paths))


if __name__ == "__main__":
    main()
