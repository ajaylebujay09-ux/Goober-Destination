"""Experiment: REACTIVE vs PREDICTIVE routing during an event surge on route A.

Setup (all in config.EXPERIMENT): a weekday evening in the test week; at 17:00
a scheduled event sends +400 extra vehicles toward route A over 20 minutes.
Every 5 minutes, 40 app users leave the origin and ask for a route.

Three ways to route the app users:
  selfish    : fastest route right now (Google/Waze today)
  reactive   : our Phase 2 router, background traffic as it is NOW
  predictive : our Phase 2 router, background traffic PREDICTED for when the
               driver reaches each route
Both of ours count their own pending drivers (self-aware), so the ONLY
difference between them is the forecast.

A driver leaving at t reaches route r's bottleneck at t + offset_r and
experiences the BPR travel time of the real flow there at that moment.

Run:  python -m sim.experiment            # the key chart
      python -m sim.experiment --sweep    # same test on 4 days x 4 surge times
Writes outputs/reactive_vs_predictive.png / .csv  (and _sweep.csv)
"""
from __future__ import annotations

from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import config  # noqa: E402
from network.model import load_network, route_time  # noqa: E402
from prediction.evaluate import train_end_of  # noqa: E402
from prediction.model import Forecaster, interpolate_ahead  # noqa: E402
from routing.predictive import (  # noqa: E402
    STEPS_PER_HOUR, choose_predictive, choose_reactive, choose_selfish_now,
)
from sim.demand import Event, add_event, generate_demand  # noqa: E402

MODES = ("selfish", "reactive", "predictive")
COLORS = {"predictive": "#257de0", "reactive": "#f47230", "selfish": "#00b894"}
LABELS = {"predictive": "Predictive (ours, Phase 3)", "reactive": "Reactive (ours, current flows)",
          "selfish": "Selfish (fastest now)"}
INK, INK2, GRID = "#191919", "#666666", "#e7e7e7"
JAM_FACTOR = 1.25          # "jammed" = 25% slower than free flow


def experiment_demand(cfg: dict | None = None,
                      demand_cfg: dict | None = None) -> tuple[pd.DataFrame, Event, pd.Timestamp]:
    """Generated demand where the experiment day has no random events, only
    the configured surge."""
    cfg = cfg or config.EXPERIMENT
    df = generate_demand(demand_cfg)
    clean = generate_demand(demand_cfg, with_events=False)   # same seed -> same noise
    day = df.index[0].normalize() + pd.Timedelta(days=cfg["day_offset"])
    on_day = (df.index >= day) & (df.index < day + pd.Timedelta(days=1))
    df.loc[on_day] = clean.loc[on_day]
    s = cfg["surge"]
    surge = Event(route=s["route"], start=day + pd.Timedelta(s["start"] + ":00"),
                  duration_min=s["duration_min"], vehicles=float(s["vehicles"]))
    return add_event(df, surge), surge, day


def run(df: pd.DataFrame, fc: Forecaster, day: pd.Timestamp,
        cfg: dict | None = None, network=None, offsets_min: dict | None = None) -> dict:
    cfg = cfg or config.EXPERIMENT
    net = network or load_network()
    offsets_min = offsets_min or config.BOTTLENECK_OFFSET_MIN
    rids = [r.id for r in net.routes]
    offset_steps = {r: offsets_min[r] // config.STEP_MIN for r in rids}
    w0 = day + pd.Timedelta(cfg["window"][0] + ":00")
    w1 = day + pd.Timedelta(cfg["window"][1] + ":00")
    departures = df.index[(df.index >= w0) & (df.index < w1)]
    tables = {r: fc.forecast_table(df.loc[:w1 + pd.Timedelta(hours=1)], r) for r in rids}
    index = df.index
    pos = {t: i for i, t in enumerate(index)}

    results = {}
    for mode in MODES:
        arrivals = {r: np.zeros(len(index)) for r in rids}   # app vehicles at bottleneck per step
        log = []
        for t in departures:
            i = pos[t]
            for _ in range(cfg["app_drivers_per_step"]):
                obs_now = {r: df[r].iat[i] * STEPS_PER_HOUR for r in rids}
                # our own drivers that will be on each route when this driver gets there
                pending = {r: arrivals[r][i + offset_steps[r]] * STEPS_PER_HOUR for r in rids}
                if mode == "selfish":       # navigation app: current traffic, no coordination
                    d = choose_selfish_now(net, obs_now, {r: arrivals[r][i] * STEPS_PER_HOUR for r in rids})
                elif mode == "reactive":    # ours, background as it is NOW
                    d = choose_reactive(net, obs_now, pending, cfg["epsilon"])
                else:                       # ours, background PREDICTED for arrival time
                    pred = {r: interpolate_ahead(tables[r].loc[t], offsets_min[r])
                            * STEPS_PER_HOUR for r in rids}
                    d = choose_predictive(net, pred, pending, cfg["epsilon"])
                arrivals[d.route_id][i + offset_steps[d.route_id]] += 1
                log.append((t, d.route_id))
        results[mode] = _measure(df, net, arrivals, log, offset_steps, index, pos, w0, w1,
                                 cfg["surge"]["route"])
    return results


def _measure(df, net, arrivals, log, offset_steps, index, pos, w0, w1, focus) -> dict:
    rids = [r.id for r in net.routes]
    vehicles = pd.DataFrame({r: df[r].to_numpy() + arrivals[r] for r in rids}, index=index)
    times = pd.DataFrame({r.id: [route_time(r, v * STEPS_PER_HOUR) for v in vehicles[r.id]]
                          for r in net.routes}, index=index)
    main = [r.id for r in net.routes if r.road_type in ("highway", "arterial")]
    trips = []
    for t, rid in log:
        j = pos[t] + offset_steps[rid]
        mine = times[rid].iat[j]
        fastest = min(times[m].iat[pos[t] + offset_steps[m]] for m in main)
        trips.append({"depart": t, "route": rid, "time_min": mine, "delay_min": mine - fastest})
    trips = pd.DataFrame(trips)
    span = (index >= w0) & (index < w1 + pd.Timedelta(minutes=max(offset_steps.values()) * config.STEP_MIN))
    vh = float((vehicles[span] * times[span]).sum().sum() / 60)
    share = trips.groupby("depart")["route"].apply(lambda s: (s == focus).mean())
    free = net.route(focus).free_flow_min
    return {
        "surge_route_time": times[focus][span], "share_to_surge_route": share, "trips": trips,
        "route_times": times[span],
        "vehicle_hours": vh,
        "app_avg_trip_min": float(trips["time_min"].mean()),
        "app_max_delay_min": float(trips["delay_min"].max()),
        "surge_route_peak_min": float(times[focus][span].max()),
        "surge_route_jammed_min": float((times[focus][span] > JAM_FACTOR * free).sum() * config.STEP_MIN),
    }


def first_time(series: pd.Series, condition) -> pd.Timestamp | None:
    hit = series[condition(series)]
    return hit.index[0] if len(hit) else None


def plot(results: dict, surge: Event, path: Path, net=None) -> Path:
    net = net or load_network()
    free_a = net.route(surge.route).free_flow_min
    jam_at = first_time(results["reactive"]["surge_route_time"], lambda s: s > JAM_FACTOR * free_a)
    pre = results["predictive"]["share_to_surge_route"]
    normal = pre[pre.index < surge.start - pd.Timedelta(minutes=30)].mean()
    divert_at = first_time(pre, lambda s: s < normal - 0.25)

    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(12, 7.5), sharex=True, layout="constrained",
                                   height_ratios=[1.2, 1])
    end = surge.start + pd.Timedelta(minutes=surge.duration_min)
    for ax in (ax1, ax2):
        ax.axvspan(surge.start, end, color="#efefef", zorder=0)
        if jam_at is not None:
            ax.axvline(jam_at, color=INK, lw=1, ls="--", zorder=1)
        ax.spines[["top", "right", "left"]].set_visible(False)
        ax.spines["bottom"].set_color("#c2c2c2")
        ax.grid(axis="y", color=GRID, lw=0.8)
        ax.set_axisbelow(True)
        ax.tick_params(colors=INK2, labelsize=9)
    ax1.text(surge.start, 0.98, f" event surge on {surge.route} (+{surge.vehicles:.0f} vehicles)",
             transform=ax1.get_xaxis_transform(), va="top", fontsize=9, color=INK2)
    if jam_at is not None:
        ax1.text(jam_at, 0.02, f"{surge.route} jams under reactive routing {jam_at:%H:%M} ",
                 transform=ax1.get_xaxis_transform(), ha="right", va="bottom", fontsize=9, color=INK)
    for m in MODES:
        s = results[m]["surge_route_time"]
        ax1.plot(s.index, s.values, color=COLORS[m], lw=2, label=LABELS[m])
    ax1.axhline(JAM_FACTOR * free_a, color=INK2, lw=0.8, ls=":")
    ax1.text(s.index[0], JAM_FACTOR * free_a, " jam threshold (+25%)", va="bottom", fontsize=8, color=INK2)
    ax1.set_ylabel("minutes", color=INK2, fontsize=9)
    ax1.set_title(f"Route {surge.route} travel time when drivers get there", loc="left", fontsize=12, color=INK)
    ax1.legend(frameon=False, fontsize=9, loc="upper left")

    for m in MODES:
        s = results[m]["share_to_surge_route"] * 100
        ax2.step(s.index, s.values, where="post", color=COLORS[m], lw=2, label=LABELS[m])
    if divert_at is not None:
        ax2.annotate(f"predictive starts diverting at {divert_at:%H:%M}",
                     xy=(divert_at, pre.loc[divert_at] * 100), xytext=(-20, 55),
                     textcoords="offset points", ha="right", fontsize=9, color=INK,
                     arrowprops={"arrowstyle": "-", "color": INK2, "lw": 0.8})
    ax2.set_ylim(0, 105)
    ax2.set_ylabel("% of app drivers", color=INK2, fontsize=9)
    ax2.set_title(f"Share of app drivers sent to route {surge.route}, by departure time", loc="left",
                  fontsize=12, color=INK)
    ax2.xaxis.set_major_formatter(matplotlib.dates.DateFormatter("%H:%M"))
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=130)
    plt.close(fig)
    return path


def summary_table(results: dict) -> pd.DataFrame:
    keys = ["vehicle_hours", "app_avg_trip_min", "app_max_delay_min",
            "surge_route_peak_min", "surge_route_jammed_min"]
    return pd.DataFrame({m: {k: results[m][k] for k in keys} for m in MODES}).T


def sweep(days=(22, 23, 24, 25), starts=("16:30", "17:00", "17:30", "18:15")) -> pd.DataFrame:
    """Robustness check: repeat the experiment on other days / surge times."""
    import copy
    rows, fc = [], None
    for day in days:
        for start in starts:
            cfg = copy.deepcopy(config.EXPERIMENT)
            cfg["day_offset"], cfg["surge"]["start"] = day, start
            df, surge, d = experiment_demand(cfg)
            fc = fc or Forecaster().fit(df, train_end_of(df))
            t = summary_table(run(df, fc, d, cfg))
            rows.append({
                "day": f"{d:%a %d %b}", "surge_start": start,
                "vh_saved_vs_selfish": t.loc["selfish", "vehicle_hours"] - t.loc["predictive", "vehicle_hours"],
                "vh_saved_vs_reactive": t.loc["reactive", "vehicle_hours"] - t.loc["predictive", "vehicle_hours"],
                "max_delay_reactive": t.loc["reactive", "app_max_delay_min"],
                "max_delay_predictive": t.loc["predictive", "app_max_delay_min"],
                "A_jammed_min_reactive": t.loc["reactive", "surge_route_jammed_min"],
                "A_jammed_min_predictive": t.loc["predictive", "surge_route_jammed_min"],
            })
    return pd.DataFrame(rows)


def main() -> None:
    import sys
    if "--sweep" in sys.argv:
        out = Path(config.OUTPUT_DIR)
        out.mkdir(parents=True, exist_ok=True)
        table = sweep()
        table.to_csv(out / "reactive_vs_predictive_sweep.csv", index=False)
        print(table.round(1).to_string(index=False))
        wins = (table["vh_saved_vs_reactive"] > 0).sum()
        print(f"\nPredictive beat reactive in {wins} of {len(table)} cases.")
        return
    out = Path(config.OUTPUT_DIR)
    df, surge, day = experiment_demand()
    fc = Forecaster().fit(df, train_end_of(df))
    results = run(df, fc, day)
    table = summary_table(results)
    out.mkdir(parents=True, exist_ok=True)
    table.to_csv(out / "reactive_vs_predictive.csv")
    chart = plot(results, surge, out / "reactive_vs_predictive.png")
    print(f"\n{day:%A %d %b}, surge on route {surge.route} at {surge.start:%H:%M}\n")
    print(table.round(2).to_string())
    print(f"\nSaved {out / 'reactive_vs_predictive.csv'} and {chart}")


if __name__ == "__main__":
    main()
