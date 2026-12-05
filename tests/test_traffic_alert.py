"""Traffic alert: when a jam is likely in the next hour, push the route that avoids it."""
import pandas as pd
import pytest

from network.trip_network import Surge, build_trip_network, depart_timestamp
from routing.osm_fallback import find_routes
from routing.trip_router import plan_group
from tests.fake_osm import DESTINATION, ORIGIN, make_graph


@pytest.fixture(scope="module")
def net():
    return build_trip_network(find_routes(ORIGIN, DESTINATION, k=4, G=make_graph()))


def test_quiet_night_has_no_alert(net):
    p = plan_group(net, depart_timestamp("weekend", "03:00"), 10, 0.1)
    t = p["traffic"]
    assert not any(r["traffic_likely"] for r in t["routes"])
    assert t["recommended"] is None and t["message"] is None


def test_event_jam_makes_the_clear_route_highly_recommended(net):
    depart = depart_timestamp("weekday", "17:00")
    usual = plan_group(net, depart, 10, 0.1)["traffic"]["usual_route"]
    surge = Surge(usual, 6000, depart, 60)               # big event on the usual route, starting now
    p = plan_group(net, depart, 10, 0.1, surge)
    t = p["traffic"]
    assert t["routes"][usual]["traffic_likely"] and t["routes"][usual]["jam_at"]
    rec = t["recommended"]
    assert rec is not None and rec != usual and not t["routes"][rec]["traffic_likely"]
    assert f"Route {usual + 1}" in t["message"] and f"Route {rec + 1} avoids it" in t["message"]
    if t["within_fairness"]:
        assert p["you"]["route"] == rec and "avoids the traffic" in p["you"]["reason"]


def test_jam_later_than_the_horizon_is_ignored(net, monkeypatch):
    import config
    depart = depart_timestamp("weekday", "17:00")
    usual = plan_group(net, depart, 10, 0.1)["traffic"]["usual_route"]
    surge = Surge(usual, 6000, depart, 60)
    monkeypatch.setattr(config, "TRIP_ALERT_HORIZON_MIN", -1)     # nothing is "within the horizon"
    monkeypatch.setattr(config, "TRIP_JAM_DELAY_SHARE", 99)        # and whole-route slowness off
    t = plan_group(net, depart, 10, 0.1, surge)["traffic"]
    assert not t["routes"][usual]["traffic_likely"]


def test_api_returns_traffic_outlook(monkeypatch, tmp_path):
    import config
    import network.osm_corridor as oc
    from fastapi.testclient import TestClient
    from api.app import create_app
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    oc.build_corridor("highpark_union", G=make_graph(), data_dir=str(tmp_path))
    j = TestClient(create_app()).post("/trip/corridor?name=highpark_union", json={
        "origin": "x", "destination": "x", "depart": "17:00",
        "surge": {"route_index": 0, "extra_vph": 6000, "start": "17:00", "duration_min": 60}}).json()
    t = j["plan"]["traffic"]
    assert len(t["routes"]) == len(j["routes"]) and t["routes"][0]["traffic_likely"]
