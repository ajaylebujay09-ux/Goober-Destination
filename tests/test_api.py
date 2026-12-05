"""API tests with FastAPI's TestClient (Phase 1 + Phase 2 endpoints)."""
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

import config
from api.app import create_app
from routing import google_routes, osrm_routes
from routing.errors import RoutingError

O = config.TOY_NETWORK["origin"]["name"]
D = config.TOY_NETWORK["destination"]["name"]


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(config, "ROUTING_PROVIDER", "osrm")
    return TestClient(create_app())


def ask(client, driver_id="d1", epsilon=0.05, **kw):
    body = {"driver_id": driver_id, "origin": O, "destination": D, "epsilon": epsilon, **kw}
    return client.post("/route_request", json=body)


# ------------------------------------------------------------- Phase 2
def test_dashboard_page(client):
    res = client.get("/")
    assert res.status_code == 200
    assert "chart.umd.min.js" in res.text and "Goober Dashers" in res.text


def test_goober_theme_on_every_page(client):
    for path in ("/", "/predict", "/map"):
        html = client.get(path).text
        assert "/static/goober.css" in html and "/static/shell.js" in html and 'id="shell"' in html, path
        assert client.get(path).headers["cache-control"] == "no-cache", path
    assert "map--dark" in client.get("/map").text and "cartocdn" not in client.get("/map").text
    for asset in ("/static/goober.css", "/static/theme.css", "/static/shell.js", "/static/manifest.json",
                  "/static/img/icon-192.png", "/static/img/icon-180.png", "/static/img/icon-512.png"):
        assert client.get(asset).status_code == 200, asset


def test_route_request_returns_route_and_google_url(client):
    res = ask(client)
    assert res.status_code == 200
    body = res.json()
    assert body["route"] in {r["id"] for r in config.TOY_NETWORK["routes"]}
    assert body["delay_vs_fastest_min"] >= 0
    q = {k: v[0] for k, v in parse_qs(urlparse(body["google_maps_url"]).query).items()}
    assert body["google_maps_url"].startswith("https://www.google.com/maps/dir/?api=1")
    assert q["travelmode"] == "driving"
    assert len(q["waypoints"].split("|")) == 1          # exactly 1 waypoint forces the route
    wp = next(r["waypoint"] for r in config.TOY_NETWORK["routes"] if r["id"] == body["route"])
    assert q["waypoints"] == f"{wp['lat']:.6f},{wp['lng']:.6f}"


def test_route_request_respects_fairness_cap(client):
    client.post("/simulate_batch", json={"n_drivers": 800, "epsilon": 0.2, "adoption": 0.5})
    for i in range(30):
        body = ask(client, driver_id=f"x{i}", epsilon=0.05).json()
        assert body["expected_time_min"] <= 1.05 * body["fastest_time_min"] + 1e-6


def test_route_request_validation(client):
    assert ask(client, epsilon=-0.1).status_code == 422
    assert ask(client, epsilon=5).status_code == 422
    assert client.post("/route_request", json={"driver_id": "a"}).status_code == 422
    res = client.post("/route_request", json={"driver_id": "a", "origin": "Mars", "destination": D})
    assert res.status_code == 400


def test_duplicate_driver_is_rejected(client):
    assert ask(client, driver_id="same").status_code == 200
    assert ask(client, driver_id="same").status_code == 409


def test_state_counts_assignments_and_reset(client):
    ask(client, driver_id="a")
    ask(client, driver_id="b")
    state = client.get("/state").json()
    assert state["metrics"]["n_drivers"] == 2
    assert state["metrics"]["n_app_drivers"] == 2
    assert sum(r["app_vehicles"] for r in state["routes"]) == 2
    for key in ("total_vehicle_hours", "total_co2_kg", "split"):
        assert key in state["metrics"]["coordinated"]
    assert client.post("/reset").json() == {"status": "reset"}
    assert client.get("/state").json()["metrics"]["n_drivers"] == 0


def test_simulate_batch_metrics(client):
    res = client.post("/simulate_batch", json={"n_drivers": 900, "epsilon": 0.1, "adoption": 0.6})
    assert res.status_code == 200
    m = res.json()
    assert m["n_drivers"] == 900 and m["n_app_drivers"] == 540
    for name in ("coordinated", "selfish", "naive"):
        assert sum(m[name]["split"].values()) == pytest.approx(900)
    # our router beats everyone-selfish on total time and keeps its promise
    assert m["coordinated"]["total_vehicle_hours"] < m["selfish"]["total_vehicle_hours"]
    assert m["coordinated"]["delay_app_drivers"]["max_delay_pct"] <= 10.0 + 1e-6


def test_simulate_batch_validation(client):
    assert client.post("/simulate_batch", json={"n_drivers": 0}).status_code == 422
    assert client.post("/simulate_batch", json={"n_drivers": 5, "adoption": 1.5}).status_code == 422


def test_each_app_has_its_own_state():
    a, b = TestClient(create_app()), TestClient(create_app())
    ask(a)
    assert b.get("/state").json()["metrics"]["n_drivers"] == 0


# ------------------------------------------------------------- Phase 1
def test_map_page_uses_leaflet(client):
    res = client.get("/map")
    assert res.status_code == 200
    assert "leaflet" in res.text and "maps.googleapis.com" not in res.text


def test_health(client):
    assert client.get("/api/health").json() == {"status": "ok", "phase": 3, "routing_provider": "osrm"}


def test_handoff_ok_and_bad(client):
    path = [[43.0 + i * 0.01, -79.0] for i in range(10)]
    assert client.post("/api/handoff", json={"path": path}).json()["url"].startswith(
        "https://www.google.com/maps/dir/?api=1")
    assert client.post("/api/handoff", json={"path": [[43, -79]]}).status_code == 400
    assert client.post("/api/handoff", json={"path": [[999, 0], [1, 1]]}).status_code == 400
    assert client.post("/api/handoff", json={"path": "nope"}).status_code == 422


FAKE = [{"id": 0, "summary": "X", "distance_m": 1000, "duration_s": 60.0,
         "free_flow_duration_s": 60.0, "labels": [],
         "path": [(43.0, -79.0), (43.01, -79.01), (43.02, -79.02)]}]


def test_real_routes_osrm_and_google(client, monkeypatch):
    monkeypatch.setattr(osrm_routes, "fetch_routes", lambda o, d: [dict(r) for r in FAKE])
    body = client.post("/api/routes", json={"origin": "a", "destination": "b"}).json()
    assert body["provider"] == "osrm" and body["routes"][0]["maps_url"]
    monkeypatch.setattr(config, "ROUTING_PROVIDER", "google")
    monkeypatch.setattr(google_routes, "fetch_routes", lambda o, d: [dict(r) for r in FAKE])
    assert client.post("/api/routes", json={"origin": "a", "destination": "b"}).json()["has_traffic"]


def test_real_routes_errors(client, monkeypatch):
    def boom(o, d):
        raise RoutingError("Address not found")
    monkeypatch.setattr(osrm_routes, "fetch_routes", boom)
    assert client.post("/api/routes", json={"origin": "a", "destination": "b"}).status_code == 502


def test_real_routes_bad_input(client):
    # empty origin is rejected before any network call
    assert client.post("/api/routes", json={"origin": "", "destination": "b"}).status_code == 400


# ------------------------------------------------------------- Phase 3 (web)
@pytest.fixture(scope="module")
def p3client():
    return TestClient(create_app())


def test_predict_page(p3client):
    res = p3client.get("/predict")
    assert res.status_code == 200 and "Reactive vs predictive" in res.text


def test_forecast_days_and_metrics(p3client):
    days = p3client.get("/forecast/days").json()
    assert [d["day_offset"] for d in days] == list(range(21, 28))
    m = p3client.get("/forecast/metrics").json()
    assert m["methods"]["model"]["20"]["mae_all"] < m["methods"]["last_week"]["20"]["mae_all"]


def test_forecast_series(p3client):
    s = p3client.get("/forecast/series?route=A&horizon=20&day_offset=24").json()
    assert len(s["times"]) == len(s["actual"]) == len(s["model"]) > 100
    assert p3client.get("/forecast/series?route=Z").status_code == 400
    assert p3client.get("/forecast/series?horizon=15").status_code == 400
    assert p3client.get("/forecast/series?day_offset=3").status_code == 400


def test_experiment_endpoint_default(p3client):
    r = p3client.post("/experiment", json={}).json()
    s = {m: r["modes"][m]["summary"] for m in ("selfish", "reactive", "predictive")}
    assert s["predictive"]["vehicle_hours"] < s["reactive"]["vehicle_hours"]
    assert r["predictive_diverts_at"] < r["jam_at"]           # diverts BEFORE the jam
    assert len(r["modes"]["predictive"]["share"]["times"]) == 36   # 3 hours of 5-min steps


def test_experiment_endpoint_other_route_and_validation(p3client):
    assert p3client.post("/experiment", json={"surge_route": "B", "surge_start": "08:00"}).status_code == 200
    assert p3client.post("/experiment", json={"surge_route": "Q"}).status_code == 400
    assert p3client.post("/experiment", json={"surge_start": "03:00"}).status_code == 400
    assert p3client.post("/experiment", json={"surge_start": "17:02"}).status_code == 400
    assert p3client.post("/experiment", json={"surge_start": "5pm"}).status_code == 422
    assert p3client.post("/experiment", json={"surge_duration_min": 7}).status_code == 422
    assert p3client.post("/experiment", json={"day_offset": 2}).status_code == 400
