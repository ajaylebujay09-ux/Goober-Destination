"""Phase 5: real road network (OSMnx format), calibration, SUMO, corridor charts.

No internet is needed: tests use a small OpenStreetMap-like grid (tests/fake_osm.py).
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

import config
from network import osm_corridor as oc
from network.trip_network import build_trip_network, depart_timestamp
from prediction import calibration as cal
from routing.alternatives import shared_share
from sim.trip_engine import TripSimulation
from tests.fake_osm import DESTINATION, ORIGIN, make_graph


@pytest.fixture(scope="module")
def D():
    return oc.simple_digraph(make_graph())


@pytest.fixture(scope="module")
def routes(D):
    o = oc.nearest_node(D, ORIGIN["lat"], ORIGIN["lng"])
    d = oc.nearest_node(D, DESTINATION["lat"], DESTINATION["lng"])
    return oc.diverse_routes(D, o, d, k=4)


# ------------------------------------------------------------ OSM tags
@pytest.mark.parametrize("tag,cls", [("motorway", "highway"), ("trunk_link", "highway"), ("primary", "arterial"),
                                     ("secondary", "arterial"), ("tertiary", "collector"), ("residential", "local"),
                                     (["residential", "primary"], "arterial"), (None, "local")])
def test_road_class(tag, cls):
    assert oc.road_class(tag) == cls


@pytest.mark.parametrize("lanes,oneway,cls,expected", [
    ("4", False, "arterial", 2), ("3", True, "highway", 3), (None, False, "arterial", 2),
    (["2", "3"], False, "arterial", 2), ("2;3", True, "collector", 2), ("1", False, "local", 1)])
def test_lanes_per_direction(lanes, oneway, cls, expected):
    assert oc.lanes_per_direction(lanes, oneway, cls) == expected


def test_edge_info_capacity_and_flags():
    e = oc.edge_info({"highway": "secondary", "lanes": "2", "length": 500, "travel_time": 45,
                      "cycleway": "lane", "name": "Queen Street West"})
    assert e["road_class"] == "arterial" and e["lanes"] == 1
    assert e["capacity_vph"] == config.CAPACITY_PER_LANE["arterial"]
    assert e["cyclist_route"] and not e["school_zone"]
    assert e["speed_kmh"] == pytest.approx(40, rel=0.01)
    assert oc.edge_info({"highway": "residential", "length": 100, "hazard": "school_zone"})["school_zone"]
    assert not oc.is_cyclist_route({"cycleway": "no"})
    assert oc.is_cyclist_route({"bicycle": "designated"})


def test_bbox_contains_both_points():
    w, s, e, n = oc.bbox_for(ORIGIN, DESTINATION, 1.0)
    for p in (ORIGIN, DESTINATION):
        assert w < p["lng"] < e and s < p["lat"] < n


def test_simple_digraph_keeps_fastest_parallel_edge():
    import networkx as nx
    G = nx.MultiDiGraph(crs="epsg:4326")
    G.add_node(1, x=0.0, y=0.0)
    G.add_node(2, x=0.01, y=0.0)
    G.add_edge(1, 2, highway="residential", length=800, travel_time=100)
    G.add_edge(1, 2, highway="primary", length=800, travel_time=60)
    D = oc.simple_digraph(G)
    assert D[1][2]["duration_s"] == 60 and D[1][2]["road_class"] == "arterial"


# ------------------------------------------------------------ routes
def test_diverse_routes(routes):
    assert 3 <= len(routes) <= 4
    times = [r["duration_s"] for r in routes]
    assert times == sorted(times)
    assert times[-1] <= (1 + config.TRIP_VIA_MAX_STRETCH) * times[0] + 1e-9
    for i, a in enumerate(routes):
        for b in routes[:i]:
            assert shared_share(a, b) <= config.TRIP_VIA_MAX_SHARED + 1e-9
        segs = a["segments"]
        assert all(s1["key"][1] == s2["key"][0] for s1, s2 in zip(segs, segs[1:]))   # connected
        assert a["path"][0] == pytest.approx(list(segs[0]["u"]))
    classes = {s["road_class"] for r in routes for s in r["segments"]}
    assert {"highway", "arterial"} <= classes                    # Gardiner AND main streets


def test_penalty_method_alone_finds_alternatives(D):
    o = oc.nearest_node(D, ORIGIN["lat"], ORIGIN["lng"])
    d = oc.nearest_node(D, DESTINATION["lat"], DESTINATION["lng"])
    rep = {}
    rs = oc.diverse_routes(D, o, d, k=3, yen_candidates=0, report=rep)
    assert len(rs) >= 2 and rep["penalty_kept"] >= 1 and rep["yen_checked"] == 0


def test_corridor_save_and_load(tmp_path):
    c = oc.build_corridor("highpark_union", G=make_graph(), data_dir=str(tmp_path))
    back = oc.load_corridor("highpark_union", data_dir=str(tmp_path))
    assert len(back["routes"]) == len(c["routes"]) >= 3
    assert isinstance(back["routes"][0]["segments"][0]["key"], tuple)
    assert "High Park" in oc.describe(back)
    with pytest.raises(FileNotFoundError):
        oc.load_corridor("waterloo", data_dir=str(tmp_path))


def test_trip_network_uses_real_classes_and_capacity(routes):
    net = build_trip_network(routes)
    hw = net.cls == 0                                   # "highway"
    assert hw.any()
    assert set(np.unique(net.capacity[hw])) == {3 * config.CAPACITY_PER_LANE["highway"]}
    cyc = [s for r in routes for s in r["segments"] if s["cyclist_route"]]
    assert cyc, "Queen Street has bike lanes in the test grid"


# ------------------------------------------------------------ fairness repair + naive
def test_repair_keeps_app_drivers_within_epsilon(routes):
    net = build_trip_network(routes)
    dep = depart_timestamp("weekday", "08:00")
    plain = TripSimulation(net, dep, "a", "b").run_batch(2000, 0.10, 0.6)
    fixed_sim = TripSimulation(net, dep, "a", "b")
    fixed = fixed_sim.run_batch(2000, 0.10, 0.6, repair=True)
    assert fixed["coordinated"]["delay_app_drivers"]["max_delay_pct"] <= 10.0 + 0.01
    assert plain["coordinated"]["delay_app_drivers"]["max_delay_pct"] >= \
        fixed["coordinated"]["delay_app_drivers"]["max_delay_pct"]
    assert sum(fixed["coordinated"]["split"].values()) == 2000


def test_naive_alternates_among_app_drivers():
    from sim.engine import Simulation
    m = Simulation().run_batch(400, 0.1, 0.5)
    split = m["naive"]["split"]
    assert sorted(split.values())[-2] > 50                     # really sends app drivers to a 2nd route


# ------------------------------------------------------------ calibration
def _counts_csv(tmp_path) -> Path:
    rng = np.random.default_rng(3)
    rows = []
    for loc in ("Dufferin St / Queen St W", "Bathurst St / King St W"):
        for day in pd.date_range("2025-06-02", periods=7):           # includes a weekend
            for t in pd.date_range(day + pd.Timedelta(hours=6), day + pd.Timedelta(hours=20), freq="15min"):
                h = t.hour + t.minute / 60
                weekend = day.dayofweek >= 5
                rate = 500 + (0 if weekend else 800 * np.exp(-0.5 * ((h - 8.0) / 0.8) ** 2)
                              + 1000 * np.exp(-0.5 * ((h - 17.5) / 1.0) ** 2))
                q = rate / 4 * rng.normal(1, 0.03)
                rows.append({"location_name": loc, "count_date": day.date(), "time_start": t,
                             "sb_cars_r": q * 0.3, "nb_cars_t": q * 0.5, "eb_truck_t": q * 0.2, "wb_peds": 40})
    p = tmp_path / "counts.csv"
    pd.DataFrame(rows).to_csv(p, index=False)
    return p


def test_calibration_recovers_shape(tmp_path):
    df = pd.read_csv(_counts_csv(tmp_path))
    g = cal.guess_columns(df)
    assert g["time"] == "time_start" and set(g["counts"]) == {"sb_cars_r", "nb_cars_t", "eb_truck_t"}
    prof = cal.weekday_profile(df)
    fit = cal.fit_shape(prof)
    assert fit["am_peak_hour"] == pytest.approx(8.0, abs=0.15)
    assert fit["pm_peak_hour"] == pytest.approx(17.5, abs=0.15)
    assert fit["pm_to_base"] == pytest.approx(2.0, rel=0.15)
    assert fit["r2"] > 0.95
    one = cal.weekday_profile(df, location="Dufferin")
    assert len(one) == len(prof)
    with pytest.raises(ValueError):
        cal.weekday_profile(df, location="Nowhere")


def test_calibration_cli_and_config(tmp_path):
    out = tmp_path / "cal.json"
    cal.main([str(_counts_csv(tmp_path)), "--out", str(out)])
    data = json.loads(out.read_text())
    applied = cal.apply_calibration(config.DEMAND, data)
    assert applied["am_peak_hour"] == pytest.approx(data["am_peak_hour"])
    a = applied["routes"]["A"]
    assert a["pm_peak_vph"] / a["base_vph"] == pytest.approx(data["pm_to_base"])
    # config picks it up through the environment variable
    code = "import config; print(config.DEMAND['pm_peak_hour'])"
    env = {**os.environ, "DEMAND_CALIBRATION": str(out)}
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env,
                         cwd=Path(__file__).resolve().parent.parent)
    assert float(res.stdout.strip()) == pytest.approx(data["pm_peak_hour"])


# ------------------------------------------------------------ SUMO (optional)
@pytest.mark.skipif(not __import__("sim.sumo_validation", fromlist=["x"]).sumo_available(),
                    reason="SUMO not installed (pip install eclipse-sumo)")
def test_sumo_validation_runs(routes, tmp_path):
    from sim.sumo_validation import validate
    df = validate(routes[:1], shares=(0.4, 0.9), seconds=900, folder=tmp_path)
    assert len(df) == 2 and (df.cars_measured > 0).all()
    assert (df.time_diff_pct.abs() < 30).all()                # same ballpark as SUMO
    assert (df.sumo_co2_g_per_car > 0).all()


# ------------------------------------------------------------ charts
def test_corridor_charts(routes, tmp_path, monkeypatch):
    from sim import corridor_charts as cc
    monkeypatch.setattr(cc, "EPSILONS", (0.0, 0.05, 0.10, 0.20))
    monkeypatch.setattr(cc, "ADOPTIONS", (0.0, 0.5, 1.0))
    make, n, title = cc.routes_factory(routes, "Test grid")
    assert n >= 200
    df = cc.run_all(make, n)
    assert set(df.chart) == {"strategies", "fairness", "adoption"}
    f = df[df.chart == "fairness"]
    assert (f.max_delay_ours_pct <= f.epsilon * 100 + 0.1).all()             # promise kept
    a = df[df.chart == "adoption"]
    assert a[a.adoption == 0].vh_saved_ours_pct.iloc[0] == pytest.approx(0)
    paths = cc.plot_all(df, title, tmp_path / "charts_test")
    assert all(p.exists() for p in paths) and len(paths) == 3


# ------------------------------------------------------------ API
def test_corridor_endpoints(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    c = TestClient(create_app := __import__("api.app", fromlist=["create_app"]).create_app())
    assert c.post("/trip/corridor?name=highpark_union", json={"origin": "x", "destination": "x"}).status_code == 404
    oc.build_corridor("highpark_union", G=make_graph(), data_dir=str(tmp_path))
    listing = {x["name"]: x["saved"] for x in c.get("/corridors").json()}
    assert listing == {"highpark_union": True, "waterloo": False}
    r = c.post("/trip/corridor?name=highpark_union", json={"origin": "x", "destination": "x", "depart": "08:00"})
    assert r.status_code == 200
    j = r.json()
    assert len(j["routes"]) >= 3 and "OSMnx" in j["route_search"]["text"]
    assert j["corridor"]["origin_label"].startswith("High Park")
    assert c.get("/networks").json()["trip"]["label"].startswith("High Park")
    m = c.post("/simulate_batch", json={"network": "trip", "n_drivers": 500, "epsilon": 0.1, "adoption": 0.6}).json()
    assert m["n_drivers"] == 500
    assert c.post("/trip/corridor?name=nowhere", json={"origin": "x", "destination": "x"}).status_code == 404
