"""Calibrate the rush-hour SHAPE of the synthetic demand with real counts.

Input: a CSV of intersection counts, e.g. the City of Toronto open dataset
"Traffic Volumes at Intersections for All Modes" (download it from
open.toronto.ca). Column names differ between files and years, so we guess:
  time  : a column like time_start / start_time / count_time / datetime_bin
  date  : count_date / date (optional; used to keep weekdays only)
  cars  : every number column whose name mentions cars / truck / bus / veh
          (not peds / bike). They are added up per row.
You can name the columns yourself: --time-col, --date-col, --count-cols a,b,c
and keep only some intersections with --location "Dufferin".

What is fitted (scipy curve_fit) to the average weekday profile:
  rate(h) = base * day_level(h) + am * g(h; am_hour, am_width) + pm * g(h; pm_hour, pm_width)
The result is saved as JSON. To use it:  DEMAND_CALIBRATION=data/demand_calibrated.json
(config.py then replaces the peak hours, widths and peak-to-base ratios).

Run:  python -m prediction.calibration counts.csv [--location "Bathurst"]
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.optimize import curve_fit

import config

TIME_NAMES = ("time_start", "start_time", "count_time", "datetime_bin", "time_bin", "time", "timestamp")
DATE_NAMES = ("count_date", "date", "count_day")
VEHICLE_WORDS = ("car", "truck", "bus", "veh", "auto")
NOT_VEHICLE = ("ped", "bike", "cycl", "bicycle", "other", "id", "px", "lat", "lon", "lng")
LOCATION_NAMES = ("location_name", "location", "intersection", "main", "street", "location_desc")


def _find(cols, names):
    low = {c.lower(): c for c in cols}
    for n in names:
        if n in low:
            return low[n]
    for c in cols:
        if any(n in c.lower() for n in names):
            return c
    return None


def guess_columns(df: pd.DataFrame) -> dict:
    time_col = _find(df.columns, TIME_NAMES)
    date_col = _find(df.columns, DATE_NAMES)
    counts = [c for c in df.columns
              if pd.api.types.is_numeric_dtype(df[c])
              and any(w in c.lower() for w in VEHICLE_WORDS)
              and not any(w in c.lower() for w in NOT_VEHICLE)]
    return {"time": time_col, "date": date_col, "counts": counts,
            "location": _find(df.columns, LOCATION_NAMES)}


def weekday_profile(df: pd.DataFrame, time_col: str | None = None, date_col: str | None = None,
                    count_cols: list | None = None, location: str | None = None) -> pd.Series:
    """Average weekday vehicles/hour by time of day (hours as float index)."""
    g = guess_columns(df)
    time_col, date_col = time_col or g["time"], date_col or g["date"]
    count_cols = count_cols or g["counts"]
    if not time_col or not count_cols:
        raise ValueError(f"Could not find time / vehicle-count columns. Found: {g}. "
                         f"Use --time-col and --count-cols.")
    d = df.copy()
    if location:
        loc_col = g["location"]
        if not loc_col:
            raise ValueError("No location column found to filter on")
        d = d[d[loc_col].astype(str).str.contains(location, case=False, na=False)]
        if d.empty:
            raise ValueError(f"No rows match location {location!r}")
    t = pd.to_datetime(d[time_col].astype(str), errors="coerce", format="mixed")
    if t.isna().all():
        raise ValueError(f"Column {time_col!r} does not contain times")
    if date_col and date_col in d:
        dates = pd.to_datetime(d[date_col], errors="coerce")
        weekday = dates.dt.dayofweek < 5
    else:
        weekday = t.dt.dayofweek < 5
    d = d.assign(_hour=(t.dt.hour + t.dt.minute / 60).round(2), _veh=d[count_cols].sum(axis=1))
    d = d[weekday.fillna(True).values & t.notna().values]
    # bin size from the data (15-min counts -> x4 to get per hour)
    step_h = np.median(np.diff(np.sort(d["_hour"].unique()))) if d["_hour"].nunique() > 1 else 0.25
    per_hour = d.groupby("_hour")["_veh"].mean() / step_h
    # several intersections: average over them happens through the mean above
    return per_hour.sort_index()


def _gauss(h, c, w):
    return np.exp(-0.5 * ((h - c) / w) ** 2)


def _model(h, base, am, am_h, am_w, pm, pm_h, pm_w):
    night = config.DEMAND["night_factor"]
    level = np.where(h < 5, night, np.where(h < 6, night + (1 - night) * (h - 5),
                     np.where(h < 22, 1.0, np.where(h < 23, 1 - (1 - night) * (h - 22), night))))
    return base * level + am * _gauss(h, am_h, am_w) + pm * _gauss(h, pm_h, pm_w)


def fit_shape(profile: pd.Series) -> dict:
    """Fit the demand shape to a weekday profile (vehicles/hour by hour)."""
    h = profile.index.to_numpy(dtype=float)
    y = profile.to_numpy(dtype=float)
    peak = float(y.max())
    p0 = [0.35 * peak, 0.6 * peak, 8.0, 1.0, 0.6 * peak, 17.0, 1.2]
    lower = [0, 0, 6.0, 0.4, 0, 15.0, 0.4]
    upper = [peak * 2, peak * 3, 10.5, 3.0, peak * 3, 19.5, 3.0]
    params, _ = curve_fit(_model, h, y, p0=p0, bounds=(lower, upper), maxfev=20000)
    base, am, am_h, am_w, pm, pm_h, pm_w = (float(x) for x in params)
    fitted = _model(h, *params)
    r2 = 1 - ((y - fitted) ** 2).sum() / max(((y - y.mean()) ** 2).sum(), 1e-9)
    return {"base_vph": base, "am_peak_vph": am, "am_peak_hour": am_h, "am_width_h": am_w,
            "pm_peak_vph": pm, "pm_peak_hour": pm_h, "pm_width_h": pm_w,
            "am_to_base": am / base if base else None, "pm_to_base": pm / base if base else None,
            "r2": float(r2), "n_points": int(len(h))}


def apply_calibration(demand: dict, cal: dict) -> dict:
    """New DEMAND dict: calibrated peak hours/widths, and each route's am/pm peak
    re-scaled to the calibrated peak-to-base ratios (route size is kept)."""
    import copy
    out = copy.deepcopy(demand)
    for k in ("am_peak_hour", "am_width_h", "pm_peak_hour", "pm_width_h"):
        out[k] = cal[k]
    if cal.get("am_to_base") and cal.get("pm_to_base"):
        for r in out["routes"].values():
            r["am_peak_vph"] = r["base_vph"] * cal["am_to_base"]
            r["pm_peak_vph"] = r["base_vph"] * cal["pm_to_base"]
    out["calibrated_from"] = cal.get("source", "counts")
    return out


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("csv")
    ap.add_argument("--location")
    ap.add_argument("--time-col")
    ap.add_argument("--date-col")
    ap.add_argument("--count-cols", help="comma-separated")
    ap.add_argument("--out", default=str(Path(config.DATA_DIR) / "demand_calibrated.json"))
    a = ap.parse_args(argv)
    df = pd.read_csv(a.csv, low_memory=False)
    print("Columns found:", guess_columns(df))
    prof = weekday_profile(df, a.time_col, a.date_col,
                           a.count_cols.split(",") if a.count_cols else None, a.location)
    cal = fit_shape(prof)
    cal["source"] = Path(a.csv).name + (f" ({a.location})" if a.location else "")
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(cal, indent=2))
    print(f"Weekday profile from {len(prof)} time bins. Fit R² = {cal['r2']:.2f}")
    print(f"  morning peak {cal['am_peak_hour']:.2f} h (spread {cal['am_width_h']:.2f} h), "
          f"evening peak {cal['pm_peak_hour']:.2f} h (spread {cal['pm_width_h']:.2f} h)")
    print(f"  peak / all-day level: morning ×{cal['am_to_base']:.2f}, evening ×{cal['pm_to_base']:.2f}")
    print(f"Saved {a.out}.  Use it with:  DEMAND_CALIBRATION={a.out} python -m prediction.evaluate")


if __name__ == "__main__":
    main()
