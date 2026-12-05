"""Optional Phase 5 check: compare OUR travel-time (BPR) and CO2 estimates with
SUMO, a full traffic simulator with a built-in emissions model.

For each corridor route and several flow levels (config.SUMO_FLOW_SHARES x the
route's narrowest capacity) we:
  1. export the road pieces of all routes to a SUMO network (plain XML ->
     netconvert, traffic lights guessed at junctions)
  2. send that flow along the route for one hour in SUMO
  3. read SUMO's average travel time and CO2 per car (tripinfo + emissions)
  4. compare with our BPR route time and our CO2 curve at the same flow

Install SUMO:  pip install eclipse-sumo     (gives the `sumo` and `netconvert` commands)
Run:          python -m sim.sumo_validation [corridor]
Writes outputs/sumo_validation_<corridor>.csv and .png
"""
from __future__ import annotations

import math
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pandas as pd

import config
from network.trip_network import build_trip_network, piece_co2_kg_per_hour, route_times


def sumo_available() -> bool:
    return bool(shutil.which("sumo") and shutil.which("netconvert"))


# ------------------------------------------------------------------ export
def _xy(lat, lng, lat0, lng0):
    return ((lng - lng0) * 111_320 * math.cos(math.radians(lat0)), (lat - lat0) * 110_570)


def edge_id(key) -> str:
    return f"e{key[0]}_{key[1]}"


def write_network(routes: list[dict], folder: Path) -> Path:
    """Plain SUMO node/edge files for every road piece used by the routes, then netconvert."""
    pieces, nodes = {}, {}
    for r in routes:
        for s in r["segments"]:
            pieces.setdefault(tuple(s["key"]), s)
            nodes[s["key"][0]] = s["u"]
            nodes[s["key"][1]] = s["v"]
    lat0 = float(np.mean([p[0] for p in nodes.values()]))
    lng0 = float(np.mean([p[1] for p in nodes.values()]))
    nod = ET.Element("nodes")
    for n, (lat, lng) in nodes.items():
        x, y = _xy(lat, lng, lat0, lng0)
        ET.SubElement(nod, "node", id=f"n{n}", x=f"{x:.2f}", y=f"{y:.2f}")
    edg = ET.Element("edges")
    for key, s in pieces.items():
        lanes = int(s.get("lanes") or max(1, round(s.get("capacity_vph", 900) / 900)))
        speed = max(s["distance_m"] / max(s["duration_s"], 0.1), 2.0)          # m/s
        ET.SubElement(edg, "edge", id=edge_id(key), attrib={
            "from": f"n{key[0]}", "to": f"n{key[1]}", "numLanes": str(lanes),
            "speed": f"{speed:.2f}", "length": f"{max(s['distance_m'], 1.0):.1f}"})
    folder.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(nod).write(folder / "net.nod.xml")
    ET.ElementTree(edg).write(folder / "net.edg.xml")
    net = folder / "net.net.xml"
    subprocess.run(["netconvert", "--node-files", str(folder / "net.nod.xml"),
                    "--edge-files", str(folder / "net.edg.xml"), "--output-file", str(net),
                    "--tls.guess", "true", "--no-turnarounds", "true", "--no-warnings", "true"],
                   check=True, capture_output=True)
    return net


def run_flow(net: Path, route: dict, vph: float, folder: Path,
             seconds: int = config.SUMO_SIM_SECONDS) -> dict:
    """One SUMO run: `vph` cars/hour along `route`. Returns averages per car."""
    rou = ET.Element("routes")
    ET.SubElement(rou, "vType", id="car", vClass="passenger", emissionClass="HBEFA4/PC_petrol_Euro-6d")
    ET.SubElement(rou, "route", id="r", edges=" ".join(edge_id(s["key"]) for s in route["segments"]))
    ET.SubElement(rou, "flow", id="f", type="car", route="r", begin="0", end=str(seconds),
                  vehsPerHour=f"{vph:.1f}", departLane="best", departSpeed="max")
    rfile, tfile = folder / "run.rou.xml", folder / "tripinfo.xml"
    ET.ElementTree(rou).write(rfile)
    subprocess.run(["sumo", "-n", str(net), "-r", str(rfile), "--end", str(int(seconds * 1.6)),
                    "--tripinfo-output", str(tfile), "--device.emissions.probability", "1",
                    "--no-step-log", "true", "--no-warnings", "true", "--time-to-teleport", "300"],
                   check=True, capture_output=True)
    rows = []
    for t in ET.parse(tfile).getroot().iter("tripinfo"):
        depart = float(t.get("depart"))
        if depart < 0.15 * seconds or depart > 0.85 * seconds:          # steady part of the hour
            continue
        em = t.find("emissions")
        rows.append({"duration_s": float(t.get("duration")),
                     "co2_g": float(em.get("CO2_abs")) / 1000 if em is not None else np.nan})
    df = pd.DataFrame(rows)
    return {"cars": len(df), "time_min": df["duration_s"].mean() / 60 if len(df) else np.nan,
            "co2_g_per_car": df["co2_g"].mean() if len(df) else np.nan}


# ------------------------------------------------------------------ compare
def our_estimate(routes: list[dict], r: int, vph: float) -> dict:
    """Our model for the same experiment: only this flow on the route (no background)."""
    net = build_trip_network(routes)
    flows = vph * net.incidence[r].astype(float)
    t = route_times(net, flows)[r]
    co2 = piece_co2_kg_per_hour(net, flows)[net.incidence[r]].sum() / vph * 1000 if vph else np.nan
    return {"time_min": float(t), "co2_g_per_car": float(co2)}


def validate(routes: list[dict], shares=config.SUMO_FLOW_SHARES, seconds: int = config.SUMO_SIM_SECONDS,
             folder: Path | None = None) -> pd.DataFrame:
    if not sumo_available():
        raise RuntimeError("SUMO not found: pip install eclipse-sumo")
    folder = folder or Path(tempfile.mkdtemp(prefix="sumo_"))
    net = write_network(routes, folder)
    tnet = build_trip_network(routes)
    rows = []
    for r, route in enumerate(routes):
        main = tnet.app_incidence[r] if tnet.app_incidence[r].any() else tnet.incidence[r]
        cap = float(tnet.capacity[main].min())
        for share in shares:
            vph = share * cap
            sim = run_flow(net, route, vph, folder, seconds)
            ours = our_estimate(routes, r, vph)
            rows.append({"route": r + 1, "summary": route.get("summary", ""), "share_of_capacity": share,
                         "flow_vph": round(vph), "cars_measured": sim["cars"],
                         "ours_time_min": ours["time_min"], "sumo_time_min": sim["time_min"],
                         "ours_co2_g_per_car": ours["co2_g_per_car"], "sumo_co2_g_per_car": sim["co2_g_per_car"]})
    df = pd.DataFrame(rows)
    df["time_diff_pct"] = (df.ours_time_min / df.sumo_time_min - 1) * 100
    df["co2_diff_pct"] = (df.ours_co2_g_per_car / df.sumo_co2_g_per_car - 1) * 100
    return df


def plot(df: pd.DataFrame, title: str, path: Path) -> Path:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    ink, ink2, grid = "#191919", "#666666", "#e7e7e7"
    colors = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac"]
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(12.5, 4.6), layout="constrained")
    for i, (r, d) in enumerate(df.groupby("route")):
        c = colors[i % len(colors)]
        a1.plot(d.share_of_capacity * 100, d.ours_time_min, color=c, lw=2, label=f"Route {r}: ours (BPR)")
        a1.plot(d.share_of_capacity * 100, d.sumo_time_min, color=c, lw=0, marker="o", ms=7,
                label=f"Route {r}: SUMO")
        a2.plot(d.share_of_capacity * 100, d.ours_co2_g_per_car, color=c, lw=2)
        a2.plot(d.share_of_capacity * 100, d.sumo_co2_g_per_car, color=c, lw=0, marker="o", ms=7)
    a1.set_title("Travel time per car (min): line = ours, dots = SUMO", loc="left", fontsize=11, color=ink)
    a2.set_title("CO₂ per car (g): line = ours, dots = SUMO", loc="left", fontsize=11, color=ink)
    for a in (a1, a2):
        a.set_xlabel("flow, % of the route's narrowest capacity", color=ink2, fontsize=9)
        a.spines[["top", "right", "left"]].set_visible(False)
        a.grid(axis="y", color=grid)
        a.tick_params(colors=ink2, labelsize=9)
        a.set_ylim(bottom=0)
    a1.legend(frameon=False, fontsize=8, ncols=2, loc="lower left")
    fig.suptitle(title, x=0.01, ha="left", fontsize=12, color=ink)
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=130)
    plt.close(fig)
    return path


def main() -> None:
    from network.osm_corridor import load_corridor
    name = sys.argv[1] if len(sys.argv) > 1 else config.DEFAULT_CORRIDOR
    c = load_corridor(name)
    df = validate(c["routes"])
    out = Path(config.OUTPUT_DIR)
    out.mkdir(parents=True, exist_ok=True)
    df.to_csv(out / f"sumo_validation_{name}.csv", index=False)
    plot(df, f"Our model vs SUMO · {c['title']}", out / f"sumo_validation_{name}.png")
    print(df.round(1).to_string(index=False))
    print(f"\nMean difference (ours vs SUMO): travel time {df.time_diff_pct.mean():+.0f}%, "
          f"CO2 {df.co2_diff_pct.mean():+.0f}%")


if __name__ == "__main__":
    main()
