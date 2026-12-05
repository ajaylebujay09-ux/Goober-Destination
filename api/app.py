"""FastAPI web server.

Pages:
  /         Dashboard (Phase 2)   - practice network or your trip
  /predict  Prediction (Phase 3)  - practice network or your trip
  /map      Any trip              - plan any trip; it becomes "your trip"

Most endpoints take `network` = "practice" (default) or "trip" (the last trip
planned on the map page).

Run from the project root:
    python -m api.app          (or: uvicorn api.app:app --reload)
"""
from __future__ import annotations

import logging
import threading
import traceback
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

import config
from api.networks import Networks, NoTripError
from api.schemas import (
    BatchRequest, ClockRequest, ExperimentRequest, HandoffRequest, RouteRequest, RouteResponse, RoutesRequest,
    TripPlanRequest, SensorReading,
)
from api.trip_service import TripService
from routing import geocode, providers
from routing.errors import RoutingError
from routing.handoff import build_maps_url, handoff_url_for_route
from sim.engine import Simulation

HERE = Path(__file__).parent


def _same_place(given: str, place: dict) -> bool:
    return given.strip().lower() == place["name"].strip().lower()


def google_maps_url_for(network, route_id: str) -> str:
    """Practice network: origin -> 1 route waypoint -> destination."""
    o, d = network.origin, network.destination
    wp = network.route(route_id).waypoint
    return build_maps_url((o["lat"], o["lng"]), (d["lat"], d["lng"]),
                          [(wp["lat"], wp["lng"])], "driving")


def create_app() -> FastAPI:
    app = FastAPI(title="Collective Routing", version="0.3.0")
    app.state.lock = threading.Lock()     # endpoints run in a thread pool
    app.state.trips = TripService()
    app.state.networks = Networks(app.state.trips)
    from sensors.store import make_store
    app.state.sensors = make_store()
    app.state.trips.sensors = app.state.sensors
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")

    @app.exception_handler(Exception)
    async def readable_errors(request: Request, exc: Exception):
        """Unexpected errors: print the full details in the terminal, and send the page a
        short readable message (instead of plain 'Internal Server Error')."""
        logging.getLogger("collective-routing").error("Error on %s\n%s", request.url.path,
                                                      "".join(traceback.format_exception(exc)))
        return JSONResponse(status_code=500, content={
            "detail": f"Server error ({type(exc).__name__}: {str(exc)[:200]}). "
                      "The terminal running the website shows the full details."})

    @app.middleware("http")
    async def no_stale_pages(request: Request, call_next):
        """Pages and their CSS/JS change while we build: make the browser check for
        a new version every time (it still reuses its copy when nothing changed)."""
        response = await call_next(request)
        if request.url.path in ("/", "/predict", "/map", "/sensors") or request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache"
        return response
    templates = Jinja2Templates(directory=HERE / "templates")

    def get_sim(network: str):
        try:
            return app.state.networks.sim(network)
        except NoTripError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    def get_prediction(network: str):
        try:
            return app.state.networks.prediction(network)
        except NoTripError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    # ------------------------------------------------------------ pages
    @app.get("/", response_class=FileResponse, include_in_schema=False)
    def dashboard():
        return FileResponse(HERE / "static" / "dashboard.html")

    @app.get("/predict", response_class=FileResponse, include_in_schema=False)
    def predict_page():
        return FileResponse(HERE / "static" / "predict.html")

    @app.get("/map", response_class=HTMLResponse, include_in_schema=False)
    def map_page(request: Request):
        return templates.TemplateResponse(request, "index.html", {
            "center": config.MAP_DEFAULT_CENTER,
            "zoom": config.MAP_DEFAULT_ZOOM,
            "tile_url": config.MAP_TILE_URL,
            "tile_attribution": config.MAP_TILE_ATTRIBUTION,
            "dark_map": config.MAP_DARK,
            "provider": config.ROUTING_PROVIDER,
            "has_traffic": providers.HAS_TRAFFIC.get(config.ROUTING_PROVIDER, False),
            "window_min": config.TRIP_GROUP_WINDOW_MIN,
        })

    @app.get("/networks")
    def networks():
        """The practice network and (if planned) your trip: labels, routes, defaults."""
        return app.state.networks.info()

    # ------------------------------------------------------------ Phase 2 (dashboard)
    @app.post("/route_request", response_model=RouteResponse)
    def route_request(req: RouteRequest):
        sim = get_sim(req.network)
        with app.state.lock:
            if isinstance(sim, Simulation):
                net = sim.network
                if not (_same_place(req.origin, net.origin) and _same_place(req.destination, net.destination)):
                    raise HTTPException(400, f"The practice network only has '{net.origin['name']}' -> "
                                             f"'{net.destination['name']}'.")
                taken = any(d.driver_id == req.driver_id for d in sim.scenarios["coordinated"].drivers)
            else:
                taken = sim.has_driver(req.driver_id)
            if taken:
                raise HTTPException(409, f"driver_id {req.driver_id!r} already has a route")
            decision = sim.add_driver(req.driver_id, req.epsilon, uses_app=True)
        if isinstance(sim, Simulation):
            name = sim.network.route(decision.route_id).name
            url = google_maps_url_for(sim.network, decision.route_id)
        else:
            name = sim.net.routes[sim.ids.index(decision.route_id)].get("summary") or f"Route {decision.route_id}"
            url = sim.maps_url(decision.route_id)
        return RouteResponse(
            driver_id=req.driver_id, route=decision.route_id, route_name=name,
            expected_time_min=round(decision.expected_time_min, 2),
            fastest_time_min=round(decision.fastest_time_min, 2),
            delay_vs_fastest_min=round(decision.delay_vs_fastest_min, 2),
            reason=decision.reason, google_maps_url=url,
        )

    @app.get("/state")
    def state(network: str = "practice"):
        sim = get_sim(network)
        with app.state.lock:
            data = sim.state()
        data["config"] = {"epsilon_default": config.EPSILON_DEFAULT, "epsilon_max": config.EPSILON_MAX}
        data["network_kind"] = network
        return data

    @app.post("/reset")
    def reset(network: str = "practice"):
        sim = get_sim(network)
        with app.state.lock:
            sim.reset()
        return {"status": "reset"}

    @app.post("/simulate_batch")
    def simulate_batch(req: BatchRequest, network: str = "practice"):
        sim = get_sim(req.network if req.network != "practice" else network)
        with app.state.lock:
            return sim.run_batch(req.n_drivers, req.epsilon, req.adoption)

    # ------------------------------------------------------------ Phase 4 (road suitability)
    @app.post("/settings")
    def settings(req: ClockRequest, network: str = "practice"):
        """Set the practice network's clock (school-zone hours). Restarts its drivers."""
        if network != "practice":
            raise HTTPException(400, "Your trip uses the day and time chosen on the map page.")
        sim = get_sim("practice")
        with app.state.lock:
            sim.set_clock(req.day, req.time)
        return {"status": "ok", "clock": {"day": req.day, "time": req.time}}

    suitability_cache: dict = {}

    @app.get("/suitability")
    def suitability_experiment(day: str = "weekday", time: str = "12:00", epsilon: float = 0.10):
        """Phase 4 experiment on the practice network: cars on residential shortcut D
        for more and more drivers (selfish vs ours without / with suitability rules)."""
        from sim.suitability_experiment import cap_for, run_sweep, summary
        try:
            ClockRequest(day=day, time=time)
        except Exception as exc:
            raise HTTPException(422, "day must be weekday/weekend and time HH:MM") from exc
        if not 0 <= epsilon <= config.EPSILON_MAX:
            raise HTTPException(422, "bad epsilon")
        key = (day, time, round(epsilon, 3))
        if key not in suitability_cache:
            df = run_sweep(day, time, epsilon=epsilon)
            summ = summary(df)
            suitability_cache[key] = {
                "clock": {"day": day, "time": time}, "epsilon": epsilon,
                "route": "D", "cap": cap_for(day, time),
                "n_drivers": [int(n) for n in summ.index],
                "d_cars": {k: [float(x) for x in summ[f"D_{k}"]] for k in ("selfish", "ours", "ours_no_rules")},
                "vh_ours_vs_selfish_pct": [float(x) for x in summ["vh_ours_vs_selfish_pct"]],
                "vh_cost_of_rules_pct": [float(x) for x in summ["vh_cost_of_rules_pct"]],
            }
        return suitability_cache[key]

    # ------------------------------------------------------------ Phase 3 (prediction)
    @app.get("/forecast/days")
    def forecast_days(network: str = "practice"):
        return get_prediction(network).test_days()

    @app.get("/forecast/metrics")
    def forecast_metrics(network: str = "practice"):
        return get_prediction(network).metrics()

    @app.get("/forecast/series")
    def forecast_series(route: str = "A", horizon: int = 20, day_offset: int = 24,
                        network: str = "practice"):
        try:
            return get_prediction(network).series(route, horizon, day_offset)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/experiment")
    def experiment(req: ExperimentRequest):
        pred = get_prediction(req.network)
        args = req.model_dump(exclude={"network"})
        try:
            return pred.experiment(**args)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    # ------------------------------------------------------------ Any trip (map page)
    @app.post("/trip/plan")
    def trip_plan(req: TripPlanRequest):
        try:
            return app.state.trips.plan(req)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except RoutingError as exc:
            raise HTTPException(502, str(exc)) from exc

    suggest_cache: dict = {}

    @app.get("/geocode/suggest")
    def geocode_suggest(q: str = "", lat: float | None = None, lng: float | None = None):
        """Address suggestions while typing (Photon, OpenStreetMap data)."""
        q = q.strip()
        if len(q) < 3:
            return {"results": []}
        near = {"lat": lat, "lng": lng} if lat is not None and lng is not None else config.MAP_DEFAULT_CENTER
        key = (q.lower(), round(near["lat"], 1), round(near["lng"], 1))
        if key in suggest_cache:
            return {"results": suggest_cache[key]}
        try:
            results = geocode.suggest(q, near)
        except RoutingError as exc:
            raise HTTPException(502, str(exc)) from exc
        if len(suggest_cache) > 500:
            suggest_cache.clear()
        suggest_cache[key] = results
        return {"results": results}

    # ------------------------------------------------------------ Phase 5: real corridor (OSMnx)
    @app.get("/corridors")
    def corridors():
        """Real corridors from config, and whether they were downloaded already."""
        from pathlib import Path
        return [{"name": n, "title": c["title"],
                 "saved": (Path(config.DATA_DIR) / f"corridor_{n}.json").exists()}
                for n, c in config.CORRIDORS.items()]

    @app.post("/trip/corridor")
    def trip_corridor(name: str = config.DEFAULT_CORRIDOR, req: TripPlanRequest | None = None):
        """Use a saved real corridor (OSMnx routes) as 'My trip' and plan it."""
        from network.osm_corridor import load_corridor
        from api.trip_service import _key
        if name not in config.CORRIDORS:
            raise HTTPException(404, f"Unknown corridor {name!r}")
        try:
            c = load_corridor(name)
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        o = {**c["origin"]}
        d = {**c["destination"]}
        trips = app.state.trips
        key = _key(o, d)
        with trips._lock:
            trips._cache[key] = c["routes"]
            trips._reports[key] = None
        base = req.model_dump() if req is not None else {}
        base.update(origin=o, destination=d)
        try:
            out = trips.plan(TripPlanRequest(**base))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        s = c.get("search", {})
        out["corridor"] = {"name": name, "title": c["title"], "graph": c["graph"], "search": s,
                           "origin_label": c["origin"].get("label", "Start"),
                           "destination_label": c["destination"].get("label", "End")}
        out["route_search"] = {"report": None, "text":
                               f"Real road network from OpenStreetMap (OSMnx): {c['graph']['edges']:,} road pieces. "
                               f"Routes: k-shortest kept {s.get('yen_kept', 0)} of {s.get('yen_checked', 0)} checked, "
                               f"penalty method kept {s.get('penalty_kept', 0)}. Capacities from road type and lanes."}
        real = [i + 1 for i, r in enumerate(c["routes"]) if r.get("observed")]
        out["corridor"]["observed_routes"] = real
        if real:
            src = c.get("observed_source", {})
            out["route_search"]["text"] += (f" Traffic on route(s) {', '.join(map(str, real))}: REAL City of Toronto "
                                            f"counts ({src.get('matched_counts', 0)} count location(s)).")
            out["note"] = ("Real roads from OpenStreetMap. Weekday traffic on route(s) "
                           f"{', '.join(map(str, real))} comes from REAL City of Toronto midblock counts; "
                           "other routes and weekends are simulated from road type and time of day.")
        else:
            out["note"] = ("Real roads, road types and lanes from OpenStreetMap (OSMnx). Traffic is SIMULATED "
                           "from road type and time of day (add Toronto counts: python -m prediction.toronto_counts).")
        return out

    # ------------------------------------------------------------ Phase 1 helpers
    # ------------------------------------------------------------ ESP32 sensors
    @app.get("/sensors", response_class=FileResponse, include_in_schema=False)
    def sensors_page():
        return FileResponse(HERE / "static" / "sensors.html")

    @app.post("/sensors/reading")
    def sensor_reading(reading: SensorReading, request: Request):
        """The ESP32 sends its readings here (JSON) every few seconds."""
        from sensors.hazards import condition
        from sensors.store import now
        if config.DEVICE_KEY and request.headers.get("x-device-key") != config.DEVICE_KEY:
            raise HTTPException(401, "Wrong or missing device key (header X-Device-Key)")
        r = reading.model_dump()
        r["received_at"] = now()
        app.state.sensors.save(r, config.SENSOR_HISTORY)
        return {"ok": True, "condition": condition(r, r["received_at"])}

    @app.get("/sensors/latest")
    def sensors_latest():
        """Latest reading of every sensor, and the road conditions they mean for all trips."""
        from sensors.hazards import condition, road_conditions
        from sensors.store import now
        t = now()
        readings = app.state.sensors.latest()
        return {"store": app.state.sensors.kind,
                "sensors": [{**r, "condition": condition(r, t)} for r in readings],
                "roads": road_conditions(readings, t),
                "thresholds": {"flood_warn_pct": config.FLOOD_WARN_PCT, "flood_pct": config.FLOOD_PCT,
                               "ice_temp_c": config.ICE_TEMP_C, "ice_humidity_pct": config.ICE_HUMIDITY_PCT,
                               "factor_wet": config.CAPACITY_FACTOR_WET,
                               "factor_flooded": config.CAPACITY_FACTOR_FLOODED,
                               "factor_ice": config.CAPACITY_FACTOR_ICE}}

    @app.get("/sensors/history")
    def sensors_history(device_id: str = "esp32-1"):
        from sensors.hazards import water_percent
        rows = app.state.sensors.history(device_id)
        return {"device_id": device_id, "readings": [{**r, "water_level_pct": water_percent(r)} for r in rows]}

    @app.get("/api/health")
    def health():
        return {"status": "ok", "phase": 3, "routing_provider": config.ROUTING_PROVIDER}

    @app.post("/api/routes")
    def real_routes(req: RoutesRequest):
        try:
            found = providers.get_route_fetcher()(req.origin, req.destination)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except RoutingError as exc:
            raise HTTPException(502, str(exc)) from exc
        for r in found:
            r["maps_url"] = handoff_url_for_route(r["path"]) if len(r["path"]) >= 2 else None
            r.pop("segments", None)
        return {"provider": config.ROUTING_PROVIDER,
                "has_traffic": providers.HAS_TRAFFIC.get(config.ROUTING_PROVIDER, False),
                "routes": found}

    @app.post("/api/handoff")
    def handoff(req: HandoffRequest):
        try:
            return {"url": handoff_url_for_route(req.path, travel_mode=req.travel_mode)}
        except (ValueError, TypeError) as exc:
            raise HTTPException(400, str(exc)) from exc

    return app


app = create_app()

if __name__ == "__main__":
    import uvicorn
    print(f"Dashboard: http://{config.HOST}:{config.PORT}   Prediction: /predict   "
          f"Any trip: /map   API docs: /docs")
    uvicorn.run("api.app:app", host=config.HOST, port=config.PORT, reload=config.DEBUG)
