"""Any-trip planning for the map page: real OSRM routes + simulated traffic.

OSRM answers are cached per (origin, destination), so changing the time, group
size or epsilon on the page does not ask the free OSRM server again.
"""
from __future__ import annotations

import json
import math
import threading
from collections import OrderedDict


import config
import numpy as np

from network.trip_network import (
    CLASS_NAMES, Surge, background_vph, build_trip_network, depart_timestamp,
)
from routing import osrm_routes
from routing.alternatives import add_via_alternatives, describe, new_report
from routing.geocode import to_latlng
from routing.handoff import handoff_url_one_point
from routing.trip_router import plan_group

CACHE_SIZE = 50


class TripService:
    def __init__(self):
        self._cache: OrderedDict = OrderedDict()
        self._reports: dict = {}                # how the routes were found, per trip
        self._lock = threading.Lock()
        self.current: dict | None = None      # the last trip planned on the map page
        self._jobs: dict = {}                   # our own OSM route searches running in the background
        self._finder = None                     # route finder for those searches (tests swap it)
        self.sensors = None                     # ESP32 readings store (set by the app)

    def _routes(self, origin, destination) -> list[dict]:
        """Routes for a trip: OSRM, then side points, then (if still too few) our own
        search on the OpenStreetMap roads, so there is almost never just one.

        Our own search can take a while the first time (it downloads the area's
        roads), so it runs in the background: it starts as soon as OSRM gives too
        few routes, the page gets the routes we already have at once, and the extra
        routes are added on a later call (the page asks again every few seconds)."""
        key = _key(origin, destination)
        with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                self._collect(key)
                return self._cache[key]
        o, d = to_latlng(origin), to_latlng(destination)
        routes = osrm_routes.fetch_routes(o, d, detailed=True)
        report = new_report(len(routes))
        job = None
        if len(routes) < config.TRIP_MIN_ROUTES and config.TRIP_OSM_FALLBACK:
            job = self._start_osm(key, o, d)            # download in parallel with the side points
        routes = add_via_alternatives(o, d, routes, osrm_routes.fetch_via_route,
                                      osrm_routes.fetch_avoid_route, report=report,
                                      parallel=config.TRIP_VIA_PARALLEL, budget_s=config.TRIP_SEARCH_BUDGET_S)
        if job is not None and len(routes) < config.TRIP_MIN_ROUTES:
            job["thread"].join(timeout=config.TRIP_OSM_WAIT_S)     # often ready by now (cached area)
        with self._lock:
            self._reports[key] = report
            self._cache[key] = routes
            while len(self._cache) > CACHE_SIZE:
                self._cache.popitem(last=False)
            if job is not None:
                if len(routes) >= config.TRIP_MIN_ROUTES:
                    self._jobs.pop(key, None)           # enough already; the download still warms the cache
                elif not self._collect(key):
                    report["pending"] = True
                    report["osm"] = "Looking for more routes on the OpenStreetMap roads…"
            return self._cache[key]

    def _road_conditions(self) -> dict:
        """Current road conditions from the ESP32 sensor(s); normal if there are none."""
        normal = {"level": "normal", "capacity_factor": 1.0, "message": None, "fresh_sensors": 0}
        if self.sensors is None:
            return normal
        from sensors.hazards import road_conditions
        from sensors.store import now
        try:
            return road_conditions(self.sensors.latest(), now())
        except Exception:                       # sensor storage down: plan without it
            return normal

    def _start_osm(self, key: str, o: dict, d: dict) -> dict:
        job = {"done": False, "found": [], "problem": None}

        def work():
            job["found"], job["problem"] = osm_search(o, d, self._finder)
            job["done"] = True
        job["thread"] = threading.Thread(target=work, daemon=True)
        with self._lock:
            self._jobs[key] = job
        job["thread"].start()
        return job

    def _collect(self, key: str) -> bool:
        """If our own search for this trip has finished, merge its routes. Caller holds the lock.
        Returns True when there is nothing left to wait for."""
        job = self._jobs.get(key)
        if job is None:
            return True
        if not job["done"]:
            return False
        self._jobs.pop(key, None)
        report = self._reports.setdefault(key, new_report(len(self._cache.get(key, []))))
        if key in self._cache:
            self._cache[key] = merge_osm_routes(self._cache[key], job["found"], job["problem"], report)
        return True

    def plan(self, req) -> dict:
        routes = self._routes(req.origin, req.destination)
        if not routes:
            raise ValueError("No route found between these places")
        net = build_trip_network(routes)
        depart = depart_timestamp(req.day, req.depart)
        surge = None
        if req.surge is not None:
            if req.surge.route_index >= net.n_routes:
                raise ValueError(f"There are only {net.n_routes} routes")
            surge = Surge(req.surge.route_index, req.surge.extra_vph,
                          depart_timestamp(req.day, req.surge.start), req.surge.duration_min)
        # live ESP32 sensor: wet / flooded / icy roads carry fewer cars
        roads = self._road_conditions()
        if roads["capacity_factor"] < 1.0:
            net.capacity_factor = roads["capacity_factor"]
        auto = req.group_size is None
        group_size, group_note = (estimate_group(net, depart) if auto else (req.group_size, "set by you"))
        plan = plan_group(net, depart, group_size, req.epsilon, surge)
        self.current = {
            "key": _key(req.origin, req.destination),
            "origin": _label(req.origin), "destination": _label(req.destination),
            "day": req.day, "depart": req.depart, "net": net,
        }

        out_routes = []
        for r, route in enumerate(routes):
            main = net.app_incidence[r]
            out_routes.append({
                "index": r,
                "summary": route["summary"],
                "distance_km": round(route["distance_m"] / 1000, 1),
                "free_flow_min": round(float(net.t0_min[net.incidence[r]].sum()), 1),
                "now_min": plan["route_now_min"][r],
                "at_arrival_min": plan["route_at_arrival_min"][r],
                "road_mix_km": {k: round(v, 1) for k, v in net.route_mix_km(r).items()},
                "narrowest_capacity_vph": int(net.capacity[main].min()) if main.any() else None,
                "path": route["path"],
                "maps_url": (handoff_url_one_point(route, routes[:r] + routes[r + 1:], config.TRIP_ACCESS_KM)
                             if len(route["path"]) >= 2 else None),
                "extra": "via" in route,       # found by us (via point), not by OSRM directly
                "source": ("own search" if route.get("via") == "osm" else
                           "looser rules" if route.get("relaxed") else
                           "side point" if "via" in route else "OSRM"),
            })
        snapped = next((r["snapped"] for r in routes if r.get("snapped")), None)   # OSRM routes have it
        report = self._reports.get(_key(req.origin, req.destination))
        return {"routes": out_routes, "plan": plan, "road_classes": CLASS_NAMES,
                "group": {"size": group_size, "auto": auto, "note": group_note},
                "route_search": {"report": report, "text": describe(report),
                                 "pending": bool(report and report.get("pending"))},
                "snapped": snapped, "warnings": snap_warnings(snapped),
                "road_conditions": roads,
                "shared_km": round(float(net.length_km[net.incidence.sum(axis=0) > 1].sum()), 1),
                "note": "Real roads from OpenStreetMap (via OSRM). Traffic is SIMULATED from "
                        "road type and time of day; capacities are estimates."}


def _key(origin, destination) -> str:
    """Cache key: coordinates (labels ignored) or the typed text."""
    def norm(p):
        return {"lat": round(float(p["lat"]), 6), "lng": round(float(p["lng"]), 6)} \
            if isinstance(p, dict) else str(p).strip().lower()
    return json.dumps([norm(origin), norm(destination)], sort_keys=True)


def _label(place) -> str:
    if isinstance(place, dict):
        if place.get("label"):
            return str(place["label"])
        return f"{float(place['lat']):.4f}, {float(place['lng']):.4f}"
    return str(place)


def estimate_group(net, depart) -> tuple[int, str]:
    """App users likely heading this way in the next window (simulated):
    cars passing the busiest point of the fastest route x our app share."""
    fastest = int(np.argmin([net.t0_min[net.incidence[r]].sum() for r in range(net.n_routes)]))
    pieces = net.app_incidence[fastest] if net.app_incidence[fastest].any() else net.incidence[fastest]
    flow = float(background_vph(net, depart, at_arrival=False)[pieces].max())   # busiest point
    cars = flow * config.TRIP_GROUP_WINDOW_MIN / 60
    lo, hi = config.TRIP_GROUP_AUTO_RANGE
    n = int(min(max(round(cars * config.TRIP_APP_SHARE / 10) * 10, lo), hi))
    note = (f"estimated: about {cars:,.0f} cars pass the busiest point of route {fastest + 1} "
            f"in the next {config.TRIP_GROUP_WINDOW_MIN} min at this time (simulated); "
            f"we assume {config.TRIP_APP_SHARE:.0%} use the app")
    return n, note


def snap_warnings(snapped: dict | None) -> list[str]:
    """Plain-language warnings when the start or end landed somewhere odd."""
    if not snapped:
        return []
    out = []
    for which, label in (("origin", "start"), ("destination", "end")):
        p = snapped.get(which)
        if not p:
            continue
        road = (p.get("road") or "").strip()
        lower = road.lower()
        far = p.get("distance_m", 0) > config.SNAP_WARN_DISTANCE_M
        big_road = any(w in lower for w in config.SNAP_WARN_ROAD_WORDS)
        where = f"“{road}”" if road else "an unnamed road (driveway, parking lot or service road)"
        if big_road or not road or far:
            msg = f"Your {label} was placed on {where}"
            if far:
                msg += f", {p['distance_m']:.0f} m from where you clicked"
            msg += ". For a realistic trip, click on a normal street or type an address."
            out.append(msg)
    return out


def _trip_km(o: dict, d: dict) -> float:
    return math.hypot((d["lat"] - o["lat"]) * 110.57,
                      (d["lng"] - o["lng"]) * 111.32 * math.cos(math.radians(o["lat"])))


def osm_search(o: dict, d: dict, finder=None) -> tuple[list[dict], str | None]:
    """Our own route search on the OSM roads. Returns (routes, problem message or None)."""
    if _trip_km(o, d) > config.TRIP_OSM_MAX_KM:
        return [], f"Trip too long ({_trip_km(o, d):.0f} km) for our own road search."
    try:
        if finder is None:
            from routing.osm_fallback import find_routes as finder
        return finder(o, d, config.TRIP_MIN_ROUTES + 1), None
    except ImportError as exc:        # osmnx / networkx not installed in this Python
        return [], (f"Our own road search is not available ({exc}). Start the website in the "
                    "'routing' environment: conda activate routing.")
    except Exception as exc:          # no internet, ... -> keep what we have
        return [], f"Our own road search failed ({str(exc)[:120]})."


def merge_osm_routes(routes: list[dict], found: list[dict], problem: str | None, report: dict) -> list[dict]:
    """Add routes from our own search until there are TRIP_MIN_ROUTES."""
    from routing.alternatives import accept
    report.pop("pending", None)
    if problem:
        report["osm"] = problem
        return routes
    kept = [dict(r) for r in routes]
    added = 0
    for r in found:
        if len(kept) >= config.TRIP_MIN_ROUTES:
            break
        if kept:
            ok, _ = accept(r, kept, max_stretch=config.TRIP_RELAXED_STRETCH,
                           max_shared=config.TRIP_RELAXED_SHARED)
            if not ok:
                continue
        r = dict(r, via="osm")
        kept.append(r)
        added += 1
    report["osm_added"] = added
    report["osm"] = (f"Added {added} route{'s' if added != 1 else ''} from our own search on the "
                     "OpenStreetMap roads." if added else "Our own road search found no other sensible route.")
    kept.sort(key=lambda r: r["duration_s"])
    for i, r in enumerate(kept):
        r["id"] = i
    return kept


def add_osm_routes(o: dict, d: dict, routes: list[dict], report: dict, finder=None) -> list[dict]:
    """Search and merge in one go (no background thread)."""
    if not config.TRIP_OSM_FALLBACK:
        return routes
    found, problem = osm_search(o, d, finder)
    return merge_osm_routes(routes, found, problem, report)

