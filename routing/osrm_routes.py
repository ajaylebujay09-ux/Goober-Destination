"""Get alternative driving routes from OSRM (free, OpenStreetMap-based).

Note: OSRM times assume normal speeds; there is NO live traffic.
"""
from __future__ import annotations

import requests

import config
from routing.errors import RoutingError
from routing.geocode import to_latlng
from routing.polyline import decode_polyline


def build_osrm_url(origin: dict, destination: dict, via: dict | None = None) -> str:
    """OSRM wants coordinates as lng,lat (longitude first!)."""
    points = [origin] + ([via] if via else []) + [destination]
    coords = ";".join(f"{p['lng']:.6f},{p['lat']:.6f}" for p in points)
    return f"{config.OSRM_BASE_URL}/route/v1/{config.OSRM_PROFILE}/{coords}"


def build_osrm_params(detailed: bool = False, alternatives: bool = True) -> dict:
    params = {
        "alternatives": str(config.OSRM_MAX_ALTERNATIVES) if alternatives else "false",
        "overview": "full",
        "geometries": "polyline",
        "steps": "false",
    }
    if not alternatives:
        params["continue_straight"] = "true"     # no U-turn at the via point
    if detailed:
        # per road piece: OSM node ids, length (m), time (s), speed (m/s)
        params["annotations"] = "nodes,distance,duration,speed"
    return params


def _segments(route: dict) -> list[dict]:
    """Road pieces between consecutive OSM nodes (only with detailed=True).

    A route through a via point comes in two legs. The via point usually lies
    in the middle of a road piece, so that piece ends leg 1 AND starts leg 2.
    Those two halves are joined back into one piece here (otherwise the same
    piece would appear twice and look like a U-turn).
    """
    segs: list[dict] = []
    for leg in route.get("legs", []):
        ann = leg.get("annotation")
        if not ann:
            continue
        nodes = ann.get("nodes", [])
        leg_segs = []
        for i, (dist, dur) in enumerate(zip(ann.get("distance", []), ann.get("duration", []))):
            a = nodes[i] if i < len(nodes) else None
            b = nodes[i + 1] if i + 1 < len(nodes) else None
            speed = ann["speed"][i] if i < len(ann.get("speed", [])) else (dist / dur if dur else 0.0)
            leg_segs.append({"key": (a, b) if a is not None and b is not None else None,
                             "distance_m": float(dist), "duration_s": float(dur),
                             "speed_kmh": float(speed) * 3.6})
        if segs and leg_segs and leg_segs[0]["key"] is not None and leg_segs[0]["key"] == segs[-1]["key"]:
            first, last = leg_segs.pop(0), segs[-1]
            last["distance_m"] += first["distance_m"]
            last["duration_s"] += first["duration_s"]
            hours = last["duration_s"] / 3600
            last["speed_kmh"] = (last["distance_m"] / 1000) / hours if hours else last["speed_kmh"]
        segs.extend(leg_segs)
    return segs


def parse_snapped(data: dict) -> dict | None:
    """Where OSRM really started and ended: the nearest road to each point."""
    wps = data.get("waypoints") or []
    if len(wps) < 2:
        return None

    def one(w):
        lng, lat = w.get("location", [None, None])
        return {"road": w.get("name", ""), "lat": lat, "lng": lng,
                "distance_m": float(w.get("distance", 0.0))}
    return {"origin": one(wps[0]), "destination": one(wps[-1])}


def parse_osrm_response(data: dict) -> list[dict]:
    """Turn OSRM's reply into our route list (same shape as the Google one)."""
    if data.get("code") != "Ok":
        raise RoutingError(f"OSRM: {data.get('message') or data.get('code', 'unknown error')}")
    snapped = parse_snapped(data)
    routes = []
    for r in data.get("routes", []):
        names = [n.strip() for leg in r.get("legs", []) for n in (leg.get("summary") or "").split(",")]
        summary = ", ".join(dict.fromkeys(n for n in names if n))
        routes.append({
            "summary": summary,
            "labels": [],
            "distance_m": r.get("distance", 0),
            "duration_s": float(r.get("duration", 0)),
            "free_flow_duration_s": float(r.get("duration", 0)),  # no traffic data
            "path": decode_polyline(r.get("geometry", "")),
            "segments": _segments(r),
            "snapped": snapped,
        })
    routes.sort(key=lambda x: x["duration_s"])
    for i, route in enumerate(routes):
        route["id"] = i
    return routes


def _get(url: str, params: dict, session, timeout: float | None = None) -> dict:
    http = session or requests
    try:
        resp = http.get(url, params=params, headers={"User-Agent": config.HTTP_USER_AGENT},
                        timeout=timeout or config.HTTP_TIMEOUT_S)
    except requests.RequestException as exc:
        raise RoutingError(f"Could not reach OSRM: {exc}") from exc
    try:
        return resp.json()
    except ValueError:
        raise RoutingError(f"OSRM error {resp.status_code}") from None


def fetch_routes(origin, destination, session: requests.Session | None = None,
                 detailed: bool = False) -> list[dict]:
    o = to_latlng(origin, session)
    d = to_latlng(destination, session)
    return parse_osrm_response(_get(build_osrm_url(o, d), build_osrm_params(detailed), session))


def fetch_via_route(origin: dict, via: dict, destination: dict,
                    session: requests.Session | None = None) -> list[dict]:
    """One route forced through `via` (detailed). Empty list if OSRM finds none.
    Shorter timeout than usual: it is only an extra option, the page should not wait for it."""
    data = _get(build_osrm_url(origin, destination, via),
                build_osrm_params(detailed=True, alternatives=False), session,
                timeout=config.TRIP_VIA_TIMEOUT_S)
    if data.get("code") != "Ok":
        return []
    return parse_osrm_response(data)[:1]


def fetch_avoid_route(origin: dict, destination: dict, exclude: str = "motorway",
                      session: requests.Session | None = None) -> list[dict]:
    """The same trip with a road class excluded (e.g. no highways). Empty list if
    OSRM finds none or the server does not support this exclude."""
    params = build_osrm_params(detailed=True, alternatives=False)
    params.pop("continue_straight", None)
    params["exclude"] = exclude
    data = _get(build_osrm_url(origin, destination), params, session)
    if data.get("code") != "Ok":
        raise RoutingError(f"OSRM: {data.get('message') or data.get('code')}")
    return parse_osrm_response(data)[:1]
