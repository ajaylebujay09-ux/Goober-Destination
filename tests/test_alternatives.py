"""Extra route choices (via points) and start/end snapping warnings."""
import math

import pytest
from fastapi.testclient import TestClient

import config
from api.app import create_app
from api.trip_service import TripService, snap_warnings
from routing import osrm_routes
from routing.alternatives import (
    accept, add_via_alternatives, describe, has_loop, new_report, shared_share, via_candidates,
)
from tests.fake_osrm import response_two, via_route

O = {"lat": 43.4675, "lng": -79.6877}
D = {"lat": 43.6453, "lng": -79.3806}


@pytest.fixture
def two():
    return osrm_routes.parse_osrm_response(response_two())


def km(a, b):
    kx = 111.32 * math.cos(math.radians((a["lat"] + b["lat"]) / 2))
    return math.hypot((a["lng"] - b["lng"]) * kx, (a["lat"] - b["lat"]) * 110.57)


# ------------------------------------------------------------ via points
def test_via_candidates_are_beside_the_line():
    vias = via_candidates(O, D, offsets=((0.5, 0.2), (0.5, -0.2)))
    mid = {"lat": (O["lat"] + D["lat"]) / 2, "lng": (O["lng"] + D["lng"]) / 2}
    length = km(O, D)
    for v in vias:
        assert km(v, mid) == pytest.approx(0.2 * length, rel=0.02)     # 20% of the trip to the side
        assert km(v, O) == pytest.approx(km(v, D), rel=0.02)           # level with the middle
    assert km(vias[0], vias[1]) == pytest.approx(0.4 * length, rel=0.02)  # one left, one right
    assert via_candidates(O, O) == []


# ------------------------------------------------------------ filtering
def test_accept_rules(two):
    assert accept(via_route("parallel")[0], two) == (True, "ok")
    assert accept(via_route("slow")[0], two) == (False, "too slow")
    assert accept(via_route("same")[0], two) == (False, "too similar")


def test_shared_share(two):
    assert shared_share(two[0], two[0]) == pytest.approx(1.0)
    assert shared_share(via_route("parallel")[0], two[0]) < 0.2


def test_loop_detection():
    seg = lambda a, b: {"key": (a, b), "distance_m": 100, "duration_s": 5, "speed_kmh": 72}  # noqa: E731
    straight = {"segments": [seg(1, 2), seg(2, 3), seg(3, 4)]}
    u_turn = {"segments": [seg(1, 2), seg(2, 3), seg(3, 2), seg(2, 5)]}
    assert not has_loop(straight) and has_loop(u_turn)
    loop_route = {"duration_s": 10, **u_turn}
    assert accept(loop_route, [{"duration_s": 10, "segments": [seg(7, 8)]}]) == (False, "loop / U-turn")


# ------------------------------------------------------------ adding routes
def test_adds_a_third_route_and_stops(two):
    calls = []

    def fetch(o, v, d):
        calls.append(v)
        return via_route(["same", "slow", "parallel", "parallel"][len(calls) - 1])
    out = add_via_alternatives(O, D, two, fetch, gap_s=0)
    assert len(out) == 3 and len(calls) == 3                   # stopped once it had 3
    assert [r["id"] for r in out] == [0, 1, 2]
    assert [r["duration_s"] for r in out] == sorted(r["duration_s"] for r in out)
    assert sum("via" in r for r in out) == 1


def test_respects_request_limit_and_failures(two):
    calls = []

    def fetch(o, v, d):
        calls.append(v)
        if len(calls) == 1:
            raise RuntimeError("network hiccup")
        return []
    out = add_via_alternatives(O, D, two, fetch, max_requests=4, gap_s=0)
    assert len(out) == 2 and len(calls) == 5          # 4 + one retry of the failed request
    assert calls[-1] == calls[0]                      # the retry asks the same side point again


def _line_route(keys, minutes):
    """A straight test route: 1 km pieces with the given keys (first/last piece = access)."""
    segs = [{"key": k, "distance_m": 1000.0, "duration_s": minutes * 60 / len(keys), "speed_kmh": 50.0}
            for k in keys]
    return {"summary": "t", "distance_m": 1000.0 * len(keys), "duration_s": minutes * 60,
            "path": [[0, 0], [0, 1]], "segments": segs}


def test_relaxed_rules_fill_up_to_target():
    """A candidate 80% shared with route 1 is too similar for the strict rule (70%) but is
    used with the looser rule (85%) when nothing better turns up."""
    import config
    from routing.alternatives import shared_share
    a = _line_route([("s", 0)] + [("a", i) for i in range(10)] + [("e", 0)], 10)
    b = _line_route([("s", 0)] + [("b", i) for i in range(10)] + [("e", 0)], 11)
    c = _line_route([("s", 0)] + [("a", i) for i in range(8)] + [("c", i) for i in range(2)] + [("e", 0)], 10.5)
    assert config.TRIP_VIA_MAX_SHARED < shared_share(c, a) <= config.TRIP_RELAXED_SHARED
    out = add_via_alternatives(O, D, [a, b], lambda o, v, d: [dict(c)], max_requests=2, gap_s=0)
    assert len(out) == 3 and sum(bool(r.get("relaxed")) for r in out) == 1

def test_nothing_to_do_when_osrm_gave_enough(two):
    three = two + via_route("parallel")
    called = []
    assert add_via_alternatives(O, D, three, lambda *a: called.append(1) or [], gap_s=0) == three
    assert called == []


# ------------------------------------------------------------ OSRM details
def test_via_url_and_params():
    url = osrm_routes.build_osrm_url(O, D, via={"lat": 43.5, "lng": -79.5})
    assert url.count(";") == 2 and "-79.500000,43.500000" in url
    p = osrm_routes.build_osrm_params(detailed=True, alternatives=False)
    assert p["alternatives"] == "false" and p["continue_straight"] == "true"


def test_snapped_points_parsed(two):
    s = two[0]["snapped"]
    assert s["origin"]["road"] == "Cross Avenue" and s["destination"]["distance_m"] == 8.0
    assert s["origin"]["lat"] == pytest.approx(O["lat"])


def test_fetch_via_route_with_fake_session():
    class Resp:
        status_code = 200

        def __init__(self, data):
            self._d = data

        def json(self):
            return self._d

    class Session:
        def __init__(self, data):
            self.data, self.urls = data, []

        def get(self, url, **kw):
            self.urls.append(url)
            return Resp(self.data)
    from tests.fake_osrm import VIA
    s = Session(VIA["parallel"])
    got = osrm_routes.fetch_via_route(O, {"lat": 43.6, "lng": -79.6}, D, session=s)
    assert len(got) == 1 and got[0]["segments"]
    assert osrm_routes.fetch_via_route(O, O, D, session=Session({"code": "NoRoute"})) == []


# ------------------------------------------------------------ warnings
@pytest.mark.parametrize("road,dist,expect", [
    ("Cross Avenue", 10, False),
    ("Bayview-Bloor Ramp", 10, True),
    ("Don Valley Parkway", 5, True),
    ("", 5, True),                         # driveway / parking lot
    ("Cross Avenue", 350, True),           # far from the click
])
def test_snap_warnings(road, dist, expect):
    snapped = {"origin": {"road": road, "distance_m": dist, "lat": 0, "lng": 0},
               "destination": {"road": "Front Street West", "distance_m": 5, "lat": 0, "lng": 0}}
    w = snap_warnings(snapped)
    assert bool(w) == expect
    if expect:
        assert w[0].startswith("Your start")
    assert snap_warnings(None) == []


# ------------------------------------------------------------ end to end
def test_trip_service_gets_three_routes(monkeypatch, two):
    calls = []
    monkeypatch.setattr(osrm_routes, "fetch_routes", lambda o, d, detailed=False: [dict(r) for r in two])
    monkeypatch.setattr(osrm_routes, "fetch_via_route",
                        lambda o, v, d: calls.append(1) or via_route("parallel"))
    monkeypatch.setattr(config, "OSRM_REQUEST_GAP_S", 0)
    svc = TripService()
    routes = svc._routes(O, D)
    n = len(calls)
    assert len(routes) == 3 and 1 <= n <= config.TRIP_VIA_PARALLEL   # one batch of side points at once
    svc._routes(O, D)
    assert len(calls) == n                                    # cached


def test_plan_response_has_warnings_and_extra_flag(two):
    app = create_app()
    routes = two + via_route("parallel")
    routes[2]["via"] = {"lat": 43.6, "lng": -79.6}
    for r in routes:
        r["snapped"] = {"origin": {"road": "Bayview-Bloor Ramp", "distance_m": 40, "lat": O["lat"], "lng": O["lng"]},
                        "destination": {"road": "Front Street West", "distance_m": 5, "lat": D["lat"], "lng": D["lng"]}}
    app.state.trips._routes = lambda o, d: routes
    j = TestClient(app).post("/trip/plan", json={"origin": "a", "destination": "b"}).json()
    assert len(j["routes"]) == 3 and [r["extra"] for r in j["routes"]].count(True) == 1
    assert j["warnings"] and "Bayview-Bloor Ramp" in j["warnings"][0]
    assert j["snapped"]["origin"]["road"] == "Bayview-Bloor Ramp"


# ------------------------------------------------------------ two-leg via routes
def _two_leg_response():
    """A via route whose via point sits in the middle of road piece (12, 13):
    leg 1 ends with half of it, leg 2 starts with the other half."""
    from tests.fake_osrm import encode
    pts = [(43.60 + i * 0.001, -79.50) for i in range(6)]
    return {"code": "Ok", "waypoints": [], "routes": [{
        "duration": 50.0, "distance": 500.0, "geometry": encode(pts),
        "legs": [
            {"summary": "Christie Street", "annotation": {
                "nodes": [10, 11, 12, 13], "distance": [100, 100, 40],
                "duration": [10, 10, 4], "speed": [10, 10, 10]}},
            {"summary": "Christie Street, St Clair Avenue West", "annotation": {
                "nodes": [12, 13, 14, 15], "distance": [60, 100, 100],
                "duration": [6, 10, 10], "speed": [10, 10, 10]}},
        ]}]}


def test_two_leg_route_is_not_a_false_u_turn():
    r = osrm_routes.parse_osrm_response(_two_leg_response())[0]
    keys = [s["key"] for s in r["segments"]]
    assert keys == [(10, 11), (11, 12), (12, 13), (13, 14), (14, 15)]   # (12,13) joined once
    joined = r["segments"][2]
    assert joined["distance_m"] == 100 and joined["duration_s"] == 10
    assert sum(s["distance_m"] for s in r["segments"]) == 500
    assert not has_loop(r)
    assert r["summary"] == "Christie Street, St Clair Avenue West"


def test_real_u_turn_still_detected():
    seg = lambda a, b: {"key": (a, b), "distance_m": 100, "duration_s": 5, "speed_kmh": 72}  # noqa: E731
    assert has_loop({"segments": [seg(1, 2), seg(2, 3), seg(3, 2), seg(2, 1)]})


def test_avoid_highway_off_by_default():
    assert config.TRIP_TRY_AVOID_HIGHWAY is False
    two = osrm_routes.parse_osrm_response(response_two())
    called = []
    add_via_alternatives(O, D, two, lambda o, v, d: [], lambda o, d: called.append(1) or [],
                         max_requests=2, gap_s=0)
    assert called == []



def test_slow_route_server_is_cut_off_by_the_time_budget(two):
    import time as _t
    calls = []

    def slow(o, v, d):
        calls.append(1)
        _t.sleep(0.2)
        return []
    t0 = _t.monotonic()
    rep = new_report(2)
    add_via_alternatives(O, D, two, slow, gap_s=0, parallel=3, budget_s=0.3, report=rep)
    assert _t.monotonic() - t0 < 1.0 and rep.get("out_of_time") and len(calls) <= 6
    assert "Stopped early" in describe(rep)
