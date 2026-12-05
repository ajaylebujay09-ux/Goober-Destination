"""'Never just one route': retries, looser rules, then our own OSM search."""
import config
from api.trip_service import add_osm_routes
from routing.alternatives import new_report
from routing.osm_fallback import find_routes
from tests.fake_osm import DESTINATION, ORIGIN, make_graph


def test_own_search_on_osm_graph_finds_several_routes():
    routes = find_routes(ORIGIN, DESTINATION, k=4, G=make_graph())
    assert len(routes) >= 3
    assert all(r["segments"] and r["path"] for r in routes)
    assert [r["duration_s"] for r in routes] == sorted(r["duration_s"] for r in routes)


def test_fallback_fills_up_when_osrm_gives_one():
    G = make_graph()
    all_routes = find_routes(ORIGIN, DESTINATION, k=4, G=G)
    one = [all_routes[0]]                      # pretend OSRM gave only this one
    rep = new_report(1)
    out = add_osm_routes(ORIGIN, DESTINATION, one, rep, finder=lambda o, d, k: find_routes(o, d, k, G=G))
    assert len(out) >= config.TRIP_MIN_ROUTES
    assert rep["osm_added"] == len(out) - 1 and "own search" in rep["osm"]
    assert sum(r.get("via") == "osm" for r in out) == rep["osm_added"]


def test_fallback_failure_keeps_what_we_have(monkeypatch):
    rep = new_report(1)
    one = find_routes(ORIGIN, DESTINATION, k=1, G=make_graph())

    def broken(o, d, k):
        raise OSError("no internet")
    assert add_osm_routes(ORIGIN, DESTINATION, one, rep, finder=broken) == one
    assert "failed" in rep["osm"]
    monkeypatch.setattr(config, "TRIP_OSM_FALLBACK", False)
    assert add_osm_routes(ORIGIN, DESTINATION, one, new_report(1), finder=broken) == one


def test_very_long_trip_skips_download():
    rep = new_report(1)
    far = {"lat": ORIGIN["lat"] + 2, "lng": ORIGIN["lng"]}
    assert add_osm_routes(ORIGIN, far, [], rep, finder=lambda *a: 1 / 0) == []
    assert "too long" in rep["osm"]


def _one_route_service(monkeypatch, finder):
    import routing.alternatives as alt
    from api.trip_service import TripService
    from routing import osrm_routes
    first = find_routes(ORIGIN, DESTINATION, k=1, G=make_graph())
    monkeypatch.setattr(osrm_routes, "fetch_routes", lambda o, d, detailed=True: [dict(first[0])])

    def busy(o, v, d):
        raise RuntimeError("429 Too Many Requests")
    monkeypatch.setattr(osrm_routes, "fetch_via_route", busy)
    monkeypatch.setattr(alt.time, "sleep", lambda s: None)
    svc = TripService()
    svc._finder = finder
    return svc


def test_trip_service_uses_fallback(monkeypatch):
    import routing.alternatives as alt
    G = make_graph()
    svc = _one_route_service(monkeypatch, lambda o, d, k: find_routes(o, d, k, G=G))
    monkeypatch.setattr(config, "TRIP_OSM_WAIT_S", 30)
    routes = svc._routes(ORIGIN, DESTINATION)
    assert len(routes) >= 3
    rep = next(iter(svc._reports.values()))
    assert rep["errors"] >= 1 and rep["osm_added"] >= 2 and not rep.get("pending")
    assert "own search" in alt.describe(rep)


def test_slow_search_answers_now_and_adds_routes_later(monkeypatch):
    """The page gets the routes we have at once; the extra ones arrive on a later call."""
    import threading
    G = make_graph()
    go = threading.Event()

    def slow(o, d, k):
        go.wait(10)                        # e.g. downloading the area's roads
        return find_routes(o, d, k, G=G)
    svc = _one_route_service(monkeypatch, slow)
    monkeypatch.setattr(config, "TRIP_OSM_WAIT_S", 0.05)
    first = svc._routes(ORIGIN, DESTINATION)
    rep = next(iter(svc._reports.values()))
    assert len(first) == 1 and rep["pending"] and "Looking for more" in rep["osm"]
    go.set()
    next(iter(svc._jobs.values()))["thread"].join(5)
    later = svc._routes(ORIGIN, DESTINATION)            # the page asks again
    assert len(later) >= 3 and not rep.get("pending") and not svc._jobs

def test_unexpected_error_is_readable_json(monkeypatch):
    from fastapi.testclient import TestClient
    from api.app import create_app
    from api.trip_service import TripService

    def boom(self, req):
        raise KeyError("speed_kmh")
    monkeypatch.setattr(TripService, "plan", boom)
    c = TestClient(create_app(), raise_server_exceptions=False)
    r = c.post("/trip/plan", json={"origin": "a", "destination": "b"})
    assert r.status_code == 500 and "KeyError" in r.json()["detail"]
