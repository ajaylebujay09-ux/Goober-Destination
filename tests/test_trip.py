"""Any-trip mode: real-route model (from a fake OSRM answer), router, endpoint."""
import numpy as np
import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from network.trip_network import (
    CLASS_NAMES, Surge, background_vph, build_trip_network, classify_speed, depart_timestamp,
    surge_vph,
)
from routing import osrm_routes
from routing.trip_router import choose, choose_selfish, plan_group
from tests.fake_osrm import response


@pytest.fixture(scope="module")
def routes():
    return osrm_routes.parse_osrm_response(response())


@pytest.fixture(scope="module")
def net(routes):
    return build_trip_network(routes)


def T(hhmm, day="weekday"):
    return depart_timestamp(day, hhmm)


# ------------------------------------------------------------ OSRM details
def test_detailed_params_ask_for_annotations():
    assert "annotations" in osrm_routes.build_osrm_params(detailed=True)
    assert "annotations" not in osrm_routes.build_osrm_params()


def test_segments_parsed_from_annotation(routes):
    segs = routes[0]["segments"]
    assert len(segs) > 10
    assert all(s["key"] is not None and s["distance_m"] > 0 for s in segs)
    assert sum(s["distance_m"] for s in segs) == pytest.approx(routes[0]["distance_m"])


# ------------------------------------------------------------ network
def test_speed_classification():
    names = [CLASS_NAMES[classify_speed(v)] for v in (100, 60, 40, 20)]
    assert names == ["highway", "arterial", "collector", "local"]


def test_shared_pieces_and_access_streets(net, routes):
    shared = net.incidence.sum(axis=0) > 1
    assert shared.any()                                         # common start/end streets
    assert net.access[shared].all()                             # ...which are access streets
    assert net.incidence.sum() > net.incidence.shape[1]         # merged, not double counted
    assert not net.app_incidence[:, net.access].any()           # group cars skip access streets


def test_road_mix_matches_route(net, routes):
    for r in range(net.n_routes):
        assert sum(net.route_mix_km(r).values()) == pytest.approx(routes[r]["distance_m"] / 1000)
    assert net.route_mix_km(0)["highway"] > 20
    assert net.route_mix_km(2)["local"] > 10                    # the cut-through route


def test_background_follows_time_of_day(net):
    night = background_vph(net, T("03:00"), False).sum()
    noon = background_vph(net, T("12:00"), False).sum()
    peak = background_vph(net, T("17:15"), False).sum()
    weekend_peak = background_vph(net, T("17:15", "weekend"), False).sum()
    assert night < noon < peak and weekend_peak < peak
    # "when you get there" differs from "now" while traffic is changing
    assert not np.allclose(background_vph(net, T("16:00"), True), background_vph(net, T("16:00"), False))


def test_surge_only_on_chosen_routes_own_main_road(net):
    s = Surge(0, 2000, T("17:00"), 30)
    on = surge_vph(net, s, T("17:05"), False)
    assert on.max() == 2000
    assert not (on > 0)[net.incidence[1] | net.incidence[2]].any()
    assert surge_vph(net, s, T("16:00"), False).sum() == 0          # not started yet
    assert surge_vph(net, s, T("16:50"), True).sum() > 0             # but arriving drivers meet it
    with pytest.raises(ValueError):
        surge_vph(net, Surge(9, 1, T("17:00"), 5), T("17:00"), False)


def test_depart_validation():
    with pytest.raises(ValueError):
        depart_timestamp("holiday", "17:00")


# ------------------------------------------------------------ router
def test_epsilon_zero_is_selfish(net):
    bg = background_vph(net, T("17:15"), True)
    app = np.zeros_like(bg)
    assert choose(net, bg, app, 0.0, 4.0).route == choose_selfish(net, bg, 4.0).route


def test_fairness_cap(net):
    bg = background_vph(net, T("17:15"), True) + 2500 * net.app_incidence[0]
    d = choose(net, bg, np.zeros_like(bg), 0.10, 4.0)
    assert d.expected_time_min <= 1.10 * d.fastest_time_min + 1e-6


def test_cut_through_cap_respected(net):
    bg = background_vph(net, T("17:15"), True) + 20000 * net.app_incidence[0] + 20000 * net.app_incidence[1]
    app = np.zeros_like(bg)
    for _ in range(300):
        d = choose(net, bg, app, 1.0, 4.0)
        app += 4.0 * net.app_incidence[d.route]
    cut = net.cut_through_mask()
    assert (app[cut] <= net.max_app[cut] + 1e-9).all()


def test_group_split_sums_and_predictive_wins_with_surge(net):
    p = plan_group(net, T("16:50"), 200, 0.10, Surge(0, 2000, T("17:00"), 30))
    for s in p["strategies"].values():
        assert sum(s["split"]) == 200
    pred, react = p["strategies"]["predictive"], p["strategies"]["reactive"]
    assert pred["extra_vehicle_hours"] < react["extra_vehicle_hours"]
    assert pred["split"][1] > react["split"][1]                   # diverts to the alternative
    assert pred["max_delay_pct"] <= 10.0 + 1e-6
    assert p["route_at_arrival_min"][0] > p["route_now_min"][0]   # surge seen ahead


def test_group_quiet_time_all_same(net):
    p = plan_group(net, T("03:00"), 50, 0.10)
    assert p["strategies"]["predictive"]["split"] == p["strategies"]["selfish"]["split"]


def test_group_size_validation(net):
    with pytest.raises(ValueError):
        plan_group(net, T("17:00"), 0, 0.1)


# ------------------------------------------------------------ endpoint
@pytest.fixture
def client(routes):
    app = create_app()
    calls = []

    def fake(o, d):
        calls.append((o, d))
        return routes
    app.state.trips._routes = fake
    return TestClient(app), calls


def test_trip_plan_endpoint(client):
    c, _ = client
    body = {"origin": "Oakville", "destination": "Union", "depart": "16:50", "epsilon": 0.1,
            "group_size": 200, "surge": {"route_index": 0, "extra_vph": 2000, "start": "17:00"}}
    r = c.post("/trip/plan", json=body)
    assert r.status_code == 200
    j = r.json()
    assert len(j["routes"]) == 3 and j["routes"][0]["maps_url"].startswith("https://www.google.com/maps/dir/")
    assert set(j["plan"]["strategies"]) == {"selfish", "reactive", "predictive"}
    assert "SIMULATED" in j["note"]
    assert 0 <= j["plan"]["you"]["route"] < 3


def test_trip_plan_validation(client):
    c, _ = client
    base = {"origin": "a", "destination": "b"}
    assert c.post("/trip/plan", json={**base, "day": "holiday"}).status_code == 422
    assert c.post("/trip/plan", json={**base, "depart": "25:00"}).status_code == 422
    assert c.post("/trip/plan", json={**base, "group_size": 0}).status_code == 422
    assert c.post("/trip/plan", json={**base, "surge": {"route_index": 7, "start": "17:00"}}).status_code == 400


def test_osrm_answers_are_cached(monkeypatch, routes):
    from api.trip_service import TripService
    calls = []
    import api.trip_service as ts
    monkeypatch.setattr(ts, "to_latlng", lambda place: {"lat": 43.5, "lng": -79.5 - len(place) / 100})
    monkeypatch.setattr(osrm_routes, "fetch_routes",
                        lambda o, d, detailed=False: calls.append(1) or routes)
    svc = TripService()
    svc._routes("a", "b")
    svc._routes("a", "b")
    svc._routes("a", "c")
    assert len(calls) == 2


def test_map_page_has_trip_controls():
    res = TestClient(create_app()).get("/map")
    assert res.status_code == 200
    assert 'id="group"' in res.text and 'id="s_on"' in res.text
