"""Dashboard + Prediction on "My trip" (the trip planned on the map page)."""
import pytest
from fastapi.testclient import TestClient

import config
from api.app import create_app
from network.trip_network import build_trip_network, depart_timestamp, route_level_view
from routing import osrm_routes
from sim.trip_engine import TripSimulation
from tests.fake_osrm import response

TRIP = {"origin": "Oakville GO Station", "destination": "Union Station Toronto",
        "day": "weekday", "depart": "17:00"}


@pytest.fixture(scope="module")
def routes():
    return osrm_routes.parse_osrm_response(response())


@pytest.fixture(scope="module")
def net(routes):
    return build_trip_network(routes)


@pytest.fixture(scope="module")
def client(routes):
    app = create_app()
    app.state.trips._routes = lambda o, d: routes
    c = TestClient(app)
    return c


@pytest.fixture(scope="module")
def planned(client):
    assert client.post("/trip/plan", json=TRIP).status_code == 200
    return client


# ------------------------------------------------------------ engine
def test_trip_simulation_epsilon_zero_is_selfish(net):
    sim = TripSimulation(net, depart_timestamp("weekday", "17:00"), "a", "b")
    m = sim.run_batch(1500, 0.0, 1.0)
    assert m["coordinated"]["split"] == m["selfish"]["split"]


def test_trip_simulation_beats_selfish_and_keeps_fairness(net):
    sim = TripSimulation(net, depart_timestamp("weekday", "17:00"), "a", "b")
    m = sim.run_batch(2200, 0.10, 0.6)
    assert sum(m["coordinated"]["split"].values()) == 2200
    assert m["coordinated"]["total_vehicle_hours"] < m["selfish"]["total_vehicle_hours"]
    assert m["coordinated"]["delay_app_drivers"]["max_delay_pct"] <= 10.0 + 1e-6
    rows = sim.state()["routes"]
    assert [r["id"] for r in rows] == ["1", "2", "3"]


def test_route_level_view(net):
    rnet, offsets, demand = route_level_view(net)
    ids = [r.id for r in rnet.routes]
    assert ids == ["1", "2", "3"] and set(demand["routes"]) == set(ids)
    assert all(v % config.STEP_MIN == 0 and v > 0 for v in offsets.values())
    assert rnet.route("1").capacity_vph > rnet.route("3").capacity_vph
    # demand scales with the bottleneck: bigger road -> more background traffic
    assert demand["routes"]["1"]["pm_peak_vph"] > demand["routes"]["3"]["pm_peak_vph"]
    assert abs(sum(demand["event_route_weights"].values()) - 1) < 1e-9


# ------------------------------------------------------------ API
def test_no_trip_yet_gives_404():
    c = TestClient(create_app())
    assert c.get("/networks").json()["trip"] is None
    assert c.get("/state?network=trip").status_code == 404
    assert c.get("/forecast/days?network=trip").status_code == 404
    assert c.get("/state?network=mars").status_code == 400


def test_networks_info_after_planning(planned):
    info = planned.get("/networks").json()
    assert info["trip"]["label"] == "Oakville GO Station → Union Station Toronto"
    assert [r["id"] for r in info["trip"]["routes"]] == ["1", "2", "3"]
    d = info["trip"]["defaults"]
    assert d["surge_route"] == "1" and d["surge_start"] == "17:10" and d["day_offset"] == 23
    assert info["trip"]["batch_default"] > info["practice"]["batch_default"]


def test_dashboard_on_trip(planned):
    s = planned.get("/state?network=trip").json()
    assert s["network"]["kind"] == "trip" and s["network"]["origin"]["name"] == TRIP["origin"]
    m = planned.post("/simulate_batch", json={"network": "trip", "n_drivers": 300, "epsilon": 0.1,
                                              "adoption": 0.5}).json()
    assert m["n_drivers"] == 300
    r = planned.post("/route_request", json={"network": "trip", "driver_id": "me",
                                             "origin": "anything", "destination": "anything"})
    assert r.status_code == 200 and r.json()["route"] in {"1", "2", "3"}
    assert r.json()["google_maps_url"].startswith("https://www.google.com/maps/dir/")
    assert planned.post("/route_request", json={"network": "trip", "driver_id": "me",
                                                "origin": "x", "destination": "y"}).status_code == 409
    # practice network is untouched
    assert planned.get("/state").json()["metrics"]["n_drivers"] == 0
    assert planned.post("/reset?network=trip").status_code == 200
    assert planned.get("/state?network=trip").json()["metrics"]["n_drivers"] == 0


def test_prediction_on_trip(planned):
    days = planned.get("/forecast/days?network=trip").json()
    assert len(days) == 7
    s = planned.get("/forecast/series?network=trip&route=1&horizon=20&day_offset=24").json()
    assert len(s["actual"]) > 100
    m = planned.get("/forecast/metrics?network=trip").json()
    assert m["methods"]["model"]["20"]["mae_events"] < m["methods"]["slot_average"]["20"]["mae_events"]
    info = planned.get("/networks").json()["trip"]["defaults"]
    body = {"network": "trip", "surge_route": "1", "surge_start": "17:00",
            "surge_vehicles": info["surge_vehicles"], "app_drivers_per_step": info["app_drivers_per_step"]}
    r = planned.post("/experiment", json=body).json()
    sm = {k: v["summary"] for k, v in r["modes"].items()}
    assert sm["predictive"]["vehicle_hours"] < sm["reactive"]["vehicle_hours"]
    assert sm["predictive"]["app_max_delay_min"] < sm["reactive"]["app_max_delay_min"]
    assert planned.post("/experiment", json={**body, "surge_route": "A"}).status_code == 400


def test_new_trip_replaces_old(planned, routes):
    first = planned.get("/networks").json()["trip"]["label"]
    planned.post("/trip/plan", json={**TRIP, "origin": "Burlington"})
    assert planned.get("/networks").json()["trip"]["label"] != first
    assert planned.get("/state?network=trip").json()["network"]["origin"]["name"] == "Burlington"


def test_pages_have_network_switch(client):
    for page in ("/", "/predict"):
        html = client.get(page).text
        assert 'id="net_switch"' in html and "network-switch.js" in html
    assert client.get("/static/network-switch.js").status_code == 200
