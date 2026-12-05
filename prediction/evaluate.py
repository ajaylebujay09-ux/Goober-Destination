"""Train on weeks 1-3, test on week 4: MAE of the model vs baselines + chart.

Run:  python -m prediction.evaluate
Writes outputs/forecast_mae.csv and outputs/forecast_vs_actual.png
"""
from __future__ import annotations

from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402

import config  # noqa: E402
from prediction import baselines as B  # noqa: E402
from prediction.features import build_features, target_times  # noqa: E402
from prediction.model import Forecaster  # noqa: E402
from sim.demand import generate_demand, routes_in  # noqa: E402

# Chart palette (validated categorical order; text stays in ink colours)
INK, INK2, GRID = "#191919", "#666666", "#e7e7e7"
COLORS = {"model": "#257de0", "slot_average": "#f47230",
          "last_week": "#00b894", "persistence": "#f2a600"}
LABELS = {"model": "Gradient boosting (ours)", "slot_average": "Historical average for slot",
          "last_week": "Same time last week", "persistence": "No change (now)"}


def train_end_of(df: pd.DataFrame) -> pd.Timestamp:
    return df.index[0] + pd.Timedelta(weeks=config.FORECAST_TRAIN_WEEKS)


def predictions(df: pd.DataFrame, fc: Forecaster, route: str, h: int,
                train_end: pd.Timestamp) -> pd.DataFrame:
    """Test-period table: actual, event flag, and every method's forecast,
    indexed by the forecast time."""
    X, y = build_features(df, route, h)
    test = target_times(X.index, h) >= train_end
    idx = X.index[test]
    table = B.slot_average_table(df[df.index < train_end], route)
    return pd.DataFrame({
        "actual": y[test],
        "event": X.loc[test, "event_target"].astype(int),
        "model": fc.predict(df, route, h).reindex(idx),
        "slot_average": B.slot_average(df, route, h, table).reindex(idx),
        "last_week": B.last_week(df, route, h).reindex(idx),
        "persistence": B.persistence(df, route, h).reindex(idx),
    })


def mae_table(df: pd.DataFrame, fc: Forecaster, train_end: pd.Timestamp) -> pd.DataFrame:
    rows = []
    for route in routes_in(df):
        for h in fc.horizons:
            p = predictions(df, fc, route, h, train_end)
            ev = p["event"] == 1
            for m in LABELS:
                err = (p[m] - p["actual"]).abs()
                rows.append({"route": route, "horizon_min": h, "method": m,
                             "mae_all": err.mean(),
                             "mae_events": err[ev].mean() if ev.any() else float("nan"),
                             "n_event_steps": int(ev.sum())})
    return pd.DataFrame(rows)


def _style(ax):
    ax.spines[["top", "right", "left"]].set_visible(False)
    ax.spines["bottom"].set_color("#c2c2c2")
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    ax.tick_params(colors=INK2, labelsize=9)


def plot(df: pd.DataFrame, fc: Forecaster, mae: pd.DataFrame, train_end: pd.Timestamp,
         route: str, path: Path, horizon: int | None = None) -> Path:
    horizon = horizon or max(fc.horizons)
    events = [e for e in df.attrs.get("events", []) if e.route == route and e.start >= train_end]
    day = events[0].start.normalize() if events else train_end + pd.Timedelta(days=2)
    p = predictions(df, fc, route, horizon, train_end)
    p.index = target_times(p.index, horizon)                 # plot at the TARGET time
    p = p.loc[day + pd.Timedelta(hours=6): day + pd.Timedelta(hours=22)]
    per_hour = 60 / config.STEP_MIN

    fig = plt.figure(figsize=(12, 7.5), layout="constrained")
    gs = fig.add_gridspec(2, 2, height_ratios=[1.4, 1])
    ax = fig.add_subplot(gs[0, :])
    for e in events:
        if e.start.normalize() == day:
            ax.axvspan(e.start, e.start + pd.Timedelta(minutes=e.duration_min),
                       color="#efefef", zorder=0)
            ax.text(e.start, 0.98, " event surge", transform=ax.get_xaxis_transform(),
                    va="top", fontsize=9, color=INK2)
    ax.plot(p.index, p["actual"] * per_hour, color=INK, lw=2, label="Actual")
    for m in ("model", "slot_average", "last_week"):
        ax.plot(p.index, p[m] * per_hour, color=COLORS[m], lw=2, label=f"{LABELS[m]}")
    ax.set_title(f"Route {route}: forecast made {horizon} min ahead vs. actual  ·  {day:%a %d %b} (test week)",
                 loc="left", fontsize=12, color=INK)
    ax.set_ylabel("vehicles / hour entering route", color=INK2, fontsize=9)
    ax.legend(frameon=False, fontsize=9, loc="upper center", bbox_to_anchor=(0.47, 0.97), ncols=2)
    ax.xaxis.set_major_formatter(matplotlib.dates.DateFormatter("%H:%M"))
    _style(ax)

    avg = mae.groupby(["horizon_min", "method"])[["mae_all", "mae_events"]].mean().reset_index()
    for col, (key, title) in enumerate([("mae_all", "MAE, all test times"),
                                        ("mae_events", "MAE, during event surges")]):
        axb = fig.add_subplot(gs[1, col])
        methods = list(LABELS)
        width = 0.8 / len(methods)
        for i, m in enumerate(methods):
            sub = avg[avg["method"] == m].set_index("horizon_min").reindex(fc.horizons)
            xs = [j + (i - (len(methods) - 1) / 2) * width for j in range(len(fc.horizons))]
            bars = axb.bar(xs, sub[key] * per_hour, width * 0.92, color=COLORS[m], label=LABELS[m])
            if m == "model":
                axb.bar_label(bars, fmt="%.0f", fontsize=8, color=INK, padding=2)
        axb.set_xticks(range(len(fc.horizons)), [f"+{h} min" for h in fc.horizons])
        axb.set_title(title + " (veh/h, avg over routes)", loc="left", fontsize=11, color=INK)
        _style(axb)
        if col == 0:
            axb.legend(frameon=False, fontsize=8, ncols=2, loc="upper left")
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=130)
    plt.close(fig)
    return path


def main() -> None:
    out = Path(config.OUTPUT_DIR)
    df = generate_demand()
    train_end = train_end_of(df)
    fc = Forecaster().fit(df, train_end)
    mae = mae_table(df, fc, train_end)
    out.mkdir(parents=True, exist_ok=True)
    mae.to_csv(out / "forecast_mae.csv", index=False)
    chart = plot(df, fc, mae, train_end, "A", out / "forecast_vs_actual.png")

    per_hour = 60 / config.STEP_MIN
    print("\nMAE in vehicles/hour (test = week 4), average over routes")
    summary = mae.groupby(["horizon_min", "method"])[["mae_all", "mae_events"]].mean() * per_hour
    print(summary.round(1).unstack("horizon_min").to_string())
    print(f"\nSaved {out / 'forecast_mae.csv'} and {chart}")


if __name__ == "__main__":
    main()
