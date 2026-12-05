"""Address suggestions (Photon), automatic group size, route-search report."""
import pytest
from fastapi.testclient import TestClient

import config
from api.app import create_app
from api.trip_service import estimate_group
from network.trip_network import build_trip_network, depart_timestamp
from routing import geocode, osrm_routes
from routing.alternatives import add_via_alternatives, describe, new_report, via_candidates
from routing.errors import RoutingError
from tests.fake_osrm import response, response_two, via_route

PHOTON = {"type": "FeatureCollection", "features": [
    {"geometry": {"type": "Point", "coordinates": [-79.7123, 43.4501]},
     "properties": {"housenumber": "1437", "street": "Sample Crescent", "city": "Oakville",
                    "state": "Ontario", "countrycode": "CA", "osm_value": "house"}},
    {"geometry": {"type": "Point", "coordinates": [-79.3806, 43.6453]},
     "properties": {"name": "Union Station", "street": "Front Street West", "housenumber": "65",
                    "city": "Toronto", "state": "Ontario", "countrycode": "CA"}},
    {"geometry": {"type": "Point", "coordinates": [-73.0, 40.0]},
     "properties": {"name": "Somewhere", "city": "Elsewhere", "countrycode": "US"}},
]}


class _Resp:
    def __init__(self, status, payload):
        self.status_code, self._p = status, payload

    def json(self):
        return self._p


class _Session:
    def __init__(self, *responses):
        self.responses, self.calls = list(responses), []

    def get(self, url, **kw):
        self.calls.append((url, kw))
        return self.responses.pop(0)


# ------------------------------------------------------------ Photon
def test_parse_photon_labels_and_country_filter():
    out = geocode.parse_photon_response(PHOTON)
    assert [o["label"] for o in out] == ["1437 Sample Crescent, Oakville, Ontario",
                                         "Union Station, 65 Front Street West, Toronto, Ontario"]
    assert out[0]["lat"] == pytest.approx(43.4501) and out[0]["lng"] == pytest.approx(-79.7123)
    assert geocode.parse_photon_response([]) == []


def test_suggest_sends_bias_and_needs_3_letters():
    s = _Session(_Resp(200, PHOTON))
    out = geocode.suggest("1437 sampl", near={"lat": 43.45, "lng": -79.7}, session=s)
    assert len(out) == 2
    url, kw = s.calls[0]
    assert url == config.PHOTON_URL and kw["params"]["lat"] == 43.45 and kw["params"]["q"] == "1437 sampl"
    assert geocode.suggest("ab") == []
    with pytest.raises(RoutingError):
        geocode.suggest("abcd", session=_Session(_Resp(500, {})))


def test_typed_address_uses_photon_first():
    s = _Session(_Resp(200, PHOTON))
    assert geocode.to_latlng("1437 sample", s) == {"lat": 43.4501, "lng": -79.7123}
    assert len(s.calls) == 1


def test_suggest_endpoint(monkeypatch):
    calls = []
    monkeypatch.setattr(geocode, "suggest", lambda q, near: calls.append(q) or [{"label": "X", "lat": 1, "lng": 2}])
    c = TestClient(create_app())
    assert c.get("/geocode/suggest?q=ab").json() == {"results": []}
    assert c.get("/geocode/suggest?q=1437 sample&lat=43.4&lng=-79.7").json()["results"][0]["label"] == "X"
    c.get("/geocode/suggest?q=1437 Sample&lat=43.4&lng=-79.7")
    assert len(calls) == 1                                           # cached

    def boom(q, near):
        raise RoutingError("down")
    monkeypatch.setattr(geocode, "suggest", boom)
    assert c.get("/geocode/suggest?q=something new").status_code == 502


# ------------------------------------------------------------ group size
def test_group_estimate_follows_time_of_day():
    net = build_trip_network(osrm_routes.parse_osrm_response(response()))
    night, _ = estimate_group(net, depart_timestamp("weekday", "03:00"))
    rush, note = estimate_group(net, depart_timestamp("weekday", "17:15"))
    lo, hi = config.TRIP_GROUP_AUTO_RANGE
    assert lo <= night < rush <= hi and "15%" in note


def test_plan_auto_and_manual_group():
    app = create_app()
    routes = osrm_routes.parse_osrm_response(response())
    app.state.trips._routes = lambda o, d: routes
    c = TestClient(app)
    auto = c.post("/trip/plan", json={"origin": "a", "destination": "b", "depart": "17:15"}).json()
    assert auto["group"]["auto"] and auto["group"]["size"] > 50
    assert sum(auto["plan"]["strategies"]["selfish"]["split"]) == auto["group"]["size"]
    manual = c.post("/trip/plan", json={"origin": "a", "destination": "b", "group_size": 37}).json()
    assert manual["group"] == {"size": 37, "auto": False, "note": "set by you"}


def test_plan_keeps_typed_label():
    app = create_app()
    routes = osrm_routes.parse_osrm_response(response())
    app.state.trips._routes = lambda o, d: routes
    c = TestClient(app)
    c.post("/trip/plan", json={"origin": {"lat": 43.45, "lng": -79.71, "label": "1437 Sample Crescent"},
                               "destination": "Union Station"})
    assert c.get("/networks").json()["trip"]["label"] == "1437 Sample Crescent → Union Station"


# ------------------------------------------------------------ route search
O = {"lat": 43.4675, "lng": -79.6877}
D = {"lat": 43.6453, "lng": -79.3806}


def test_side_offsets_are_clamped():
    near = {"lat": 43.47, "lng": -79.69}                  # a ~2 km trip
    vias = via_candidates(O, near, offsets=((0.5, 0.15),))
    import math
    mid = {"lat": (O["lat"] + near["lat"]) / 2, "lng": (O["lng"] + near["lng"]) / 2}
    kx = 111.32 * math.cos(math.radians(43.47))
    side = math.hypot((vias[0]["lng"] - mid["lng"]) * kx, (vias[0]["lat"] - mid["lat"]) * 110.57)
    assert side == pytest.approx(config.TRIP_VIA_SIDE_KM[0], rel=0.05)


def test_avoid_highway_is_tried_first_and_report_filled(monkeypatch):
    monkeypatch.setattr(config, "TRIP_TRY_AVOID_HIGHWAY", True)
    two = osrm_routes.parse_osrm_response(response_two())
    order = []

    def avoid(o, d):
        order.append("avoid")
        return via_route("parallel")

    def via(o, v, d):
        order.append("via")
        return []
    rep = new_report(len(two))
    out = add_via_alternatives(O, D, two, via, avoid, gap_s=0, report=rep)
    assert order == ["avoid"] and len(out) == 3 and out[1]["via"] == "avoid highways"
    assert {k: rep[k] for k in ("osrm_routes", "tried", "kept", "rejected", "errors", "last_error")} == \
        {"osrm_routes": 2, "tried": 1, "kept": 1, "rejected": {}, "errors": 0, "last_error": None}
    assert rep["attempts"][0]["result"] == "kept" and rep["attempts"][0]["kind"] == "avoid highways"


def test_report_explains_rejections(monkeypatch):
    monkeypatch.setattr(config, "TRIP_TRY_AVOID_HIGHWAY", True)
    two = osrm_routes.parse_osrm_response(response_two())
    rep = new_report(2)
    seq = iter(["same", "slow", "same"])

    def avoid(o, d):
        raise RoutingError("exclude not supported")
    add_via_alternatives(O, D, two, lambda o, v, d: via_route(next(seq, "slow")), avoid,
                         max_requests=4, gap_s=0, report=rep)
    assert rep["tried"] == 4 and rep["kept"] == 0 and rep["errors"] == 1
    text = describe(rep)
    assert "OSRM found 2" in text and "too similar" in text and "too slow" in text and "1 request error" in text
    assert describe(new_report(3)) == "OSRM found 3 routes."


def test_avoid_route_request_params():
    class S:
        def __init__(self):
            self.kw = None

        def get(self, url, **kw):
            self.kw = kw
            return _Resp(200, {"code": "InvalidValue", "message": "Exclude flag combination is not supported."})
    s = S()
    with pytest.raises(RoutingError, match="not supported"):
        osrm_routes.fetch_avoid_route(O, D, session=s)
    assert s.kw["params"]["exclude"] == "motorway" and s.kw["params"]["alternatives"] == "false"


def test_attempts_are_logged_with_paths_and_errors(monkeypatch):
    monkeypatch.setattr(config, "TRIP_TRY_AVOID_HIGHWAY", True)
    two = osrm_routes.parse_osrm_response(response_two())
    rep = new_report(2)
    seq = iter(["same", "slow"])

    def avoid(o, d):
        raise RoutingError("exclude not supported")
    add_via_alternatives(O, D, two, lambda o, v, d: via_route(next(seq)), avoid,
                         max_requests=3, gap_s=0, report=rep)
    results = [a["result"] for a in rep["attempts"]]
    assert results[0].startswith("error: ") and results[1:] == ["too similar", "too slow"]
    assert all(len(a["path"]) > 1 for a in rep["attempts"][1:])
    assert all(a["via"]["lat"] for a in rep["attempts"][1:])
    assert "Last error: exclude not supported" in describe(rep)


# ------------------------------------------------------------ Google hand-off: one point
def test_one_point_handoff_is_on_the_routes_own_stretch():
    from urllib.parse import parse_qs, urlparse
    from routing.handoff import _haversine_km, handoff_url_one_point, unique_stretch_km
    rs = osrm_routes.parse_osrm_response(response())
    for i, r in enumerate(rs):
        others = rs[:i] + rs[i + 1:]
        q = {k: v[0] for k, v in parse_qs(urlparse(handoff_url_one_point(r, others)).query).items()}
        wps = q["waypoints"].split("|")
        assert len(wps) == 1                                     # one point only, never 3
        lat, lng = map(float, wps[0].split(","))
        # the point lies on this route's own drawn path
        assert min(_haversine_km((lat, lng), p) for p in r["path"]) < 0.3
        assert unique_stretch_km(r, others, 1.0) is not None


def test_no_waypoint_when_route_has_no_own_stretch():
    from urllib.parse import parse_qs, urlparse
    from routing.handoff import handoff_url_one_point
    rs = osrm_routes.parse_osrm_response(response())
    q = parse_qs(urlparse(handoff_url_one_point(rs[0], [rs[0]])).query)
    assert "waypoints" not in q
