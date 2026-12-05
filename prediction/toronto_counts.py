"""Use REAL City of Toronto traffic counts on a corridor's routes.

Data: City of Toronto Open Data, "Traffic Volumes - Midblock Vehicle Speed,
Volume and Classification Counts" (open.toronto.ca). Download:
  - svc_summary_data.csv            one row per count: id, location, date, lat/lng ...
  - svc_raw_data_volume_YYYY_YYYY.csv  15-minute volumes per direction
    (or svc_raw_data_speed_... which also has volumes)

What this does
  1. finds counts whose location lies ON one of the corridor's routes
     (within MATCH_M metres of the route, same street name if possible)
  2. reads their 15-minute volumes (only those counts, in chunks: files are big)
  3. keeps weekdays, picks the direction of travel of the route
  4. per route: average weekday profile -> "how full is this road" (volume /
     capacity of the counted road piece) -> fits the smooth rush-hour model
     (prediction/calibration.py)
  5. saves the result into the corridor file, so the map, dashboard,
     prediction page and charts use the REAL pattern as background traffic

Column names differ between file versions, so they are guessed. If a guess is
wrong, look at the columns with --inspect and name them with --col-... options.

Run:
  python -m prediction.toronto_counts --inspect data/svc_summary_data.csv data/svc_raw_data_volume_2020_2024.csv
  python -m prediction.toronto_counts data/svc_summary_data.csv data/svc_raw_data_volume_2020_2024.csv
"""
from __future__ import annotations

import argparse
import json
import math
import re
from pathlib import Path

import numpy as np
import pandas as pd

import config
from prediction.calibration import fit_shape

MATCH_M = 80.0              # a count belongs to a route if it is this close (metres)
MATCH_M_NO_NAME = 35.0      # ... or this close if the street name does not match
MIN_YEAR = 2010             # ignore very old counts
CHUNK_ROWS = 500_000
TORONTO_GRID_ROTATION = 17  # degrees: Toronto "north" is ~17° west of true north

GUESS = {
    "id": ("count_id", "count_info_id", "study_id", "countinfo_id", "id"),
    "location": ("location_name", "location", "location_desc", "location_description", "street"),
    "lat": ("latitude", "lat", "y"),
    "lng": ("longitude", "lng", "lon", "long", "x"),
    "date": ("count_date", "date", "count_day", "study_start_date", "start_date"),
    "time": ("time_start", "datetime_bin", "time_bin", "start_time", "timestamp", "time"),
    "volume": ("volume_15min", "volume", "vol", "count", "total_volume"),
    "direction": ("direction", "dir", "travel_direction"),
}


# ------------------------------------------------------------------ columns
def guess(columns, what: str) -> str | None:
    low = {c.lower().strip(): c for c in columns}
    for name in GUESS[what]:
        if name in low:
            return low[name]
    for name in GUESS[what]:
        if len(name) <= 3:                       # short names only as exact matches
            continue
        for c in columns:
            if name in c.lower():
                return c
    return None


def inspect(path: str, rows: int = 3) -> str:
    df = pd.read_csv(path, nrows=rows, low_memory=False)
    found = {w: guess(df.columns, w) for w in GUESS}
    return (f"{path}\n  columns: {list(df.columns)}\n  my guesses: {found}\n"
            f"  first rows:\n{df.head(rows).to_string()}\n")


# ------------------------------------------------------------------ geometry
def _metres(a, b) -> float:
    kx = 111_320 * math.cos(math.radians((a[0] + b[0]) / 2))
    return math.hypot((a[1] - b[1]) * kx, (a[0] - b[0]) * 110_570)


def _point_to_segment_m(p, a, b) -> float:
    kx = 111_320 * math.cos(math.radians(p[0]))
    ax, ay = (a[1] - p[1]) * kx, (a[0] - p[0]) * 110_570
    bx, by = (b[1] - p[1]) * kx, (b[0] - p[0]) * 110_570
    dx, dy = bx - ax, by - ay
    t = 0.0 if dx == dy == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / (dx * dx + dy * dy)))
    return math.hypot(ax + t * dx, ay + t * dy)


def bearing(a, b) -> float:
    """Compass bearing a -> b in degrees (0 = north, 90 = east)."""
    kx = math.cos(math.radians((a[0] + b[0]) / 2))
    return math.degrees(math.atan2((b[1] - a[1]) * kx, b[0] - a[0])) % 360


_ABBR = {"street": "st", "avenue": "ave", "road": "rd", "boulevard": "blvd", "drive": "dr", "west": "w",
         "east": "e", "north": "n", "south": "s", "crescent": "cres", "parkway": "pkwy", "expressway": "expy",
         "lane": "ln", "court": "crt", "place": "pl", "gardens": "gdns", "trail": "trl"}


def norm_street(s: str) -> str:
    words = re.findall(r"[a-z0-9]+", str(s).lower())
    return " ".join(_ABBR.get(w, w) for w in words)


def name_matches(location: str, street: str) -> bool:
    """Does a count's location text mention this street ('QUEEN ST W btwn ...' vs 'Queen Street West')?"""
    if not street:
        return False
    loc, st = norm_street(location), norm_street(street)
    core = " ".join(w for w in st.split() if w not in ("w", "e", "n", "s", "st", "ave", "rd", "blvd"))
    return bool(st and st in loc) or bool(core and len(core) > 2 and re.search(rf"\b{re.escape(core)}\b", loc))


# ------------------------------------------------------------------ matching
def match_counts(summary: pd.DataFrame, routes: list[dict], cols: dict) -> pd.DataFrame:
    """Rows of the summary that lie on a route, with the matching road piece."""
    s = summary.dropna(subset=[cols["lat"], cols["lng"]]).copy()
    if cols.get("date"):
        years = pd.to_datetime(s[cols["date"]], errors="coerce").dt.year
        s = s[years.isna() | (years >= MIN_YEAR)]
    lats = [p[0] for r in routes for p in r["path"]]
    lngs = [p[1] for r in routes for p in r["path"]]
    pad = 0.002
    s = s[(s[cols["lat"]].between(min(lats) - pad, max(lats) + pad))
          & (s[cols["lng"]].between(min(lngs) - pad, max(lngs) + pad))]
    out = []
    for _, row in s.iterrows():
        p = (float(row[cols["lat"]]), float(row[cols["lng"]]))
        loc = str(row[cols["location"]]) if cols.get("location") else ""
        for r_idx, route in enumerate(routes):
            best = None
            for k, seg in enumerate(route["segments"]):
                if "u" not in seg:
                    continue
                d = _point_to_segment_m(p, seg["u"], seg["v"])
                if best is None or d < best[0]:
                    best = (d, k)
            if best is None:
                continue
            d, k = best
            seg = route["segments"][k]
            named = name_matches(loc, seg.get("name", ""))
            if d <= (MATCH_M if named else MATCH_M_NO_NAME):
                out.append({"route": r_idx, "count_id": row[cols["id"]], "location": loc,
                            "lat": p[0], "lng": p[1], "distance_m": round(d, 1), "name_match": named,
                            "piece": k, "road": seg.get("name", ""), "road_class": seg.get("road_class"),
                            "capacity_vph": seg.get("capacity_vph"),
                            "bearing": bearing(seg["u"], seg["v"]),
                            "date": str(row[cols["date"]]) if cols.get("date") else ""})
    return pd.DataFrame(out)


# ------------------------------------------------------------------ volumes
def _direction_bearing(label) -> float | None:
    s = str(label).strip().lower()
    for key, b in (("north", 0), ("south", 180), ("east", 90), ("west", 270),
                   ("nb", 0), ("sb", 180), ("eb", 90), ("wb", 270),
                   ("n", 0), ("s", 180), ("e", 90), ("w", 270)):
        if s == key or s.startswith(key):
            return (b - TORONTO_GRID_ROTATION) % 360
    return None


def same_direction(label, route_bearing: float, tolerance: float = 60) -> bool | None:
    b = _direction_bearing(label)
    if b is None:
        return None
    diff = abs((b - route_bearing + 180) % 360 - 180)
    return diff <= tolerance


def read_volumes(paths: list[str], count_ids: set, cols: dict) -> pd.DataFrame:
    """15-minute rows for the matched counts only (reads big files in chunks)."""
    parts = []
    for path in paths:
        for chunk in pd.read_csv(path, chunksize=CHUNK_ROWS, low_memory=False):
            idc = cols.get("raw_id") or guess(chunk.columns, "id")
            if idc is None:
                raise ValueError(f"No count id column in {path}. Columns: {list(chunk.columns)}")
            keep = chunk[chunk[idc].isin(count_ids)]
            if not keep.empty:
                parts.append(keep.rename(columns={idc: "_id"}))
    if not parts:
        return pd.DataFrame()
    return pd.concat(parts, ignore_index=True)


def to_profile(raw: pd.DataFrame, matched_row: pd.Series, cols: dict) -> pd.Series | None:
    """Weekday average cars/hour by hour-of-day (float), in the route's direction."""
    d = raw[raw["_id"] == matched_row["count_id"]].copy()
    if d.empty:
        return None
    tcol = cols.get("time") or guess(d.columns, "time")
    vcol = cols.get("volume") or guess(d.columns, "volume")
    dcol = cols.get("raw_date") or guess(d.columns, "date")
    dircol = cols.get("direction") or guess(d.columns, "direction")
    if tcol is None or vcol is None:
        raise ValueError(f"Need a time and a volume column. Columns: {list(d.columns)}")
    times = d[tcol].astype(str)
    has_date = times.str.contains(r"\d{4}-\d|\d/\d", regex=True).all()
    if not has_date and dcol and dcol != tcol:                 # time only -> add the date column
        times = d[dcol].astype(str).str[:10] + " " + times
    t = pd.to_datetime(times, errors="coerce", format="mixed")
    d["_t"] = t
    d = d[d["_t"].notna() & (d["_t"].dt.dayofweek < 5)]
    if d.empty:
        return None
    two_way = True
    if dircol and d[dircol].notna().any():
        ok = d[dircol].map(lambda lab: same_direction(lab, matched_row["bearing"]))
        if ok.eq(True).any():
            d, two_way = d[ok.eq(True)], False
    d["_h"] = (d["_t"].dt.hour + d["_t"].dt.minute / 60).round(2)
    step = np.median(np.diff(np.sort(d["_h"].unique()))) if d["_h"].nunique() > 1 else 0.25
    per_slot = d.groupby([d["_t"].dt.date, "_h"])[vcol].sum()          # all lanes of the direction
    profile = per_slot.groupby(level="_h").mean() / step               # cars per hour
    return profile / 2 if two_way else profile                         # both directions counted -> one


def route_observations(matches: pd.DataFrame, raw: pd.DataFrame, n_routes: int, cols: dict) -> list:
    """Per route: fitted rush-hour model in v/c units (how full the counted road is)."""
    out = [None] * n_routes
    for r in range(n_routes):
        rows = matches[matches.route == r]
        if rows.empty:
            continue
        vc_profiles, used = [], []
        for _, m in rows.sort_values(["name_match", "distance_m"], ascending=[False, True]).iterrows():
            prof = to_profile(raw, m, cols)
            if prof is None or len(prof) < 8:
                continue
            vc_profiles.append(prof / float(m["capacity_vph"] or 900))
            used.append({k: (v.item() if hasattr(v, "item") else v) for k, v in m.items()})
        if not vc_profiles:
            continue
        vc = pd.concat(vc_profiles, axis=1).mean(axis=1).sort_index()
        try:
            fit = fit_shape(vc)
        except Exception:
            continue
        out[r] = {"fit_vc": {k: fit[k] for k in ("base_vph", "am_peak_vph", "am_peak_hour", "am_width_h",
                                                 "pm_peak_vph", "pm_peak_hour", "pm_width_h")},
                  "r2": fit["r2"], "profile_hours": [float(h) for h in vc.index],
                  "profile_vc": [float(x) for x in vc.values], "counts": used,
                  "road_class": used[0]["road_class"]}
    return out


from network.trip_network import observed_vc  # noqa: E402  (one formula, used by the app too)


# ------------------------------------------------------------------ main
def attach_to_corridor(name: str, summary_path: str, raw_paths: list[str], cols: dict | None = None,
                       data_dir: str | None = None) -> dict:
    from network.osm_corridor import load_corridor
    cols = dict(cols or {})
    data_dir = data_dir or config.DATA_DIR
    c = load_corridor(name, data_dir)
    summary = pd.read_csv(summary_path, low_memory=False)
    for what in ("id", "location", "lat", "lng", "date"):
        cols.setdefault(what, guess(summary.columns, what))
    missing = [w for w in ("id", "lat", "lng") if not cols.get(w)]
    if missing:
        raise ValueError(f"Summary file: could not find {missing}. Columns: {list(summary.columns)}. "
                         f"Use --col-id / --col-lat / --col-lng.")
    matches = match_counts(summary, c["routes"], cols)
    if matches.empty:
        raise ValueError("No count locations lie on the corridor's routes (try a different years file, "
                         "or check the lat/lng columns with --inspect).")
    raw = read_volumes(raw_paths, set(matches["count_id"]), cols)
    obs = route_observations(matches, raw, len(c["routes"]), cols)
    for route, o in zip(c["routes"], obs):
        route["observed"] = o
    c["observed_source"] = {"summary": Path(summary_path).name, "raw": [Path(p).name for p in raw_paths],
                            "matched_counts": int(len(matches))}
    path = Path(data_dir) / f"corridor_{name}.json"
    path.write_text(json.dumps(c, default=list))
    return c


def report(c: dict) -> str:
    lines = [f"{c['title']}: real counts on {sum(1 for r in c['routes'] if r.get('observed'))} "
             f"of {len(c['routes'])} routes"]
    for i, r in enumerate(c["routes"]):
        o = r.get("observed")
        if not o:
            lines.append(f"  {i + 1}. {r['summary']}: no count on this route -> simulated traffic")
            continue
        f = o["fit_vc"]
        peak = max(observed_vc(o, np.arange(0, 24, 0.25)))
        where = "; ".join(f"{x['location']} ({x['date'][:10]}, {x['distance_m']:.0f} m)" for x in o["counts"][:3])
        lines.append(f"  {i + 1}. {r['summary']}: {len(o['counts'])} count(s): {where}")
        lines.append(f"      fullness at peak {peak:.0%} of capacity · morning peak {f['am_peak_hour']:.2f} h, "
                     f"evening peak {f['pm_peak_hour']:.2f} h · fit R² {o['r2']:.2f}")
    return "\n".join(lines)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="Use City of Toronto midblock counts on a corridor")
    ap.add_argument("summary", help="svc_summary_data.csv")
    ap.add_argument("raw", nargs="+", help="svc_raw_data_volume_*.csv (one or more)")
    ap.add_argument("--corridor", default=config.DEFAULT_CORRIDOR)
    ap.add_argument("--inspect", action="store_true", help="only print the columns and my guesses")
    for w in ("id", "location", "lat", "lng", "date", "time", "volume", "direction"):
        ap.add_argument(f"--col-{w}")
    ap.add_argument("--col-raw-id", help="count id column in the raw file (if different)")
    a = ap.parse_args(argv)
    if a.inspect:
        for p in [a.summary] + a.raw:
            print(inspect(p))
        return
    cols = {w: getattr(a, f"col_{w}") for w in ("id", "location", "lat", "lng", "date", "time", "volume",
                                                "direction") if getattr(a, f"col_{w}")}
    if a.col_raw_id:
        cols["raw_id"] = a.col_raw_id
    c = attach_to_corridor(a.corridor, a.summary, a.raw, cols)
    print(report(c))
    print(f"\nSaved into data/corridor_{a.corridor}.json. Load the corridor on the map page (or run "
          f"python -m sim.corridor_charts) to use the real traffic pattern.")


if __name__ == "__main__":
    main()
