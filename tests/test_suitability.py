"""Phase 4: road suitability (road type, school zone hours, cycling routes)."""
import pandas as pd
import pytest
from fastapi.testclient import TestClient

import config
from api.app import create_app
from network.model import FlowState, load_network
from network.suitability import clock, school_zone_active, suitability
from routing.assign import app_cap_ok, choose_coordinated
from sim.engine import Simulation
from sim.suitability_experiment import run_sweep, summary


# ------------------------------------------------------------ rules
@pytest.mark.parametrize("day,hhmm,active", [
    ("weekday", "06:59", False), ("weekday", "07:00", True), ("weekday", "08:59", True),
    ("weekday", "09:00", False), ("weekday", "12:00", False), ("weekday", "14:00", True),
    ("weekday", "15:59", True), ("weekday", "16:00", False), ("weekend", "08:00", False),
])
def test_school_zone_hours(day, hhmm, active):
    assert school_zone_active(clock(day, hhmm)) is active
    assert school_zone_active(None) is False


def test_rules_combine():
    assert suitability("highway").penalty == 1.0 and suitability("highway").cap is None
    r = suitability("residential")
    assert (r.penalty, r.cap) == (3.0, 30)
    school = suitability("residential", school_zone=True, when=clock("weekday", "08:00"))
    assert school.penalty == 15.0 and school.cap == 0          # penalties multiply, lowest cap wins
    assert "school zone (school hours)" in school.reasons
    noon = suitability("residential", school_zone=True, when=clock("weekday", "12:00"))
    assert (noon.penalty, noon.cap) == (3.0, 30)
    bike = suitability("arterial", cyclist_route=True)
    assert bike.penalty == config.CYCLIST_ROUTE_RULE["penalty_factor"] and bike.cap is None


def test_practice_network_attributes():
    net = load_network()
    assert net.route("D").road_type == "residential" and net.route("D").school_zone
    assert net.route("C").cyclist_route
    assert not net.route("A").school_zone and not net.route("A").cyclist_route


# ------------------------------------------------------------ router
def _heavy_state(when, rules_on=True):
    s = FlowState(load_network(), when=when, rules_on=rules_on)
    for rid, extra in (("A", 1500), ("B", 800), ("C", 700)):
        s.add(rid, extra, by_app=False)                         # main roads jammed
    return s


def test_school_hours_no_app_cars_on_D():
    s = _heavy_state(clock("weekday", "08:00"))
    for _ in range(300):
        d = choose_coordinated(s, epsilon=1.0)
        s.add(d.route_id, 1, by_app=True)
    assert s.app_vehicles["D"] == 0
    assert not app_cap_ok(s, "D")


def test_noon_cap_on_D_is_respected(monkeypatch):
    # switch the residential penalty off so only the hard cap can stop the router
    monkeypatch.setitem(config.ROAD_TYPE_RULES, "residential", {"penalty_factor": 1.0, "max_app_vehicles": 30})
    s = _heavy_state(clock("weekday", "12:00"))
    for _ in range(500):
        d = choose_coordinated(s, epsilon=1.0)
        s.add(d.route_id, 1, by_app=True)
    assert s.app_vehicles["D"] == 30                            # used up to the cap, never above


def test_rules_off_uses_D_freely():
    s = _heavy_state(clock("weekday", "08:00"), rules_on=False)
    for _ in range(500):
        d = choose_coordinated(s, epsilon=1.0)
        s.add(d.route_id, 1, by_app=True)
    assert s.app_vehicles["D"] > 30


def test_set_clock_resets_and_changes_rules():
    sim = Simulation(when=clock("weekday", "12:00"))
    sim.run_batch(100, 0.1, 1.0)
    sim.set_clock("weekday", "08:00")
    assert sim.n_drivers == 0
    d = [r for r in sim.state()["routes"] if r["id"] == "D"][0]
    assert d["cap_app_vph"] == 0 and "school zone (school hours)" in d["rules"]
    assert sim.state()["network"]["clock"] == {"day": "weekday", "time": "08:00"}


# ------------------------------------------------------------ experiment
@pytest.fixture(scope="module")
def sweep():
    return run_sweep("weekday", "12:00", ns=(500, 1500, 2000, 3000))


def test_selfish_floods_D_ours_stays_under_cap(sweep):
    s = summary(sweep)
    assert s.loc[3000, "D_selfish"] > 200                       # user equilibrium floods D
    assert (s["D_ours"] <= 30 + 1e-9).all()                      # ours never above the cap
    assert s.loc[2000, "D_selfish"] > s.loc[2000, "D_ours"]
    assert s["D_selfish"].is_monotonic_increasing


def test_cost_of_protecting_D_is_small(sweep):
    s = summary(sweep)
    assert (s["vh_cost_of_rules_pct"] < 6).all()
    assert s.loc[1500, "vh_ours_vs_selfish_pct"] < 0            # at moderate traffic ours still beats selfish


def test_fairness_kept_in_sweep(sweep):
    # measured after ALL drivers are placed; later drivers can add a little (same as Phase 2)
    ours = sweep[sweep.strategy == "ours"]
    assert (ours["max_delay_pct"] <= 10 + 0.5).all()


# ------------------------------------------------------------ API + dashboard
def test_settings_and_state():
    c = TestClient(create_app())
    st = c.get("/state").json()
    assert st["network"]["clock"] == config.PRACTICE_CLOCK
    assert c.post("/settings", json={"day": "weekday", "time": "12:00"}).status_code == 200
    d = [r for r in c.get("/state").json()["routes"] if r["id"] == "D"][0]
    assert d["cap_app_vph"] == 30 and d["rules"] == ["residential"]
    assert c.post("/settings", json={"day": "monday", "time": "12:00"}).status_code == 422
    assert c.post("/settings?network=trip", json={"day": "weekday", "time": "12:00"}).status_code == 400


def test_suitability_endpoint():
    c = TestClient(create_app())
    j = c.get("/suitability?day=weekday&time=08:00").json()
    n = len(j["n_drivers"])
    assert j["cap"] == 0 and n > 5
    assert all(len(v) == n for v in j["d_cars"].values())
    assert max(j["d_cars"]["ours"]) == 0 and max(j["d_cars"]["selfish"]) > 100
    assert c.get("/suitability?time=25:00").status_code == 422


def test_dashboard_has_phase4_parts():
    html = TestClient(create_app()).get("/").text
    for part in ('id="d_card"', 'id="clock_time"', "residBands", "Rules for our app"):
        assert part in html
