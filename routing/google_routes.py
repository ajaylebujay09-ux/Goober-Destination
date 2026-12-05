"""OPTIONAL: alternative routes from the Google Routes API (needs a paid key).

Split into pure functions (build request, parse response, decode polyline)
that are easy to test, plus one small function that does the network call.
"""
from __future__ import annotations

from typing import Any

import requests

import config
from routing.errors import RoutingError
from routing.polyline import decode_polyline  # noqa: F401 (re-exported)

LatLng = tuple[float, float]


# ---------------------------------------------------------------- pure helpers
def _waypoint(place: str | dict) -> dict:
    """Accept an address string or {"lat":..,"lng":..}."""
    if isinstance(place, dict):
        return {"location": {"latLng": {
            "latitude": float(place["lat"]), "longitude": float(place["lng"])}}}
    if isinstance(place, str) and place.strip():
        return {"address": place.strip()}
    raise ValueError("Origin/destination must be an address or {lat, lng}")


def build_routes_request(origin: str | dict, destination: str | dict) -> dict:
    """Request body for computeRoutes, asking for alternative routes."""
    body: dict[str, Any] = {
        "origin": _waypoint(origin),
        "destination": _waypoint(destination),
        "travelMode": "DRIVE",
        "computeAlternativeRoutes": True,
        "languageCode": "en-US",
        "units": "METRIC",
    }
    if config.ROUTES_TRAFFIC_AWARE:
        body["routingPreference"] = "TRAFFIC_AWARE"
    return body


def _seconds(value: str | None) -> float | None:
    """Google returns durations like "754s"."""
    if not value:
        return None
    return float(value.rstrip("s"))


def parse_routes_response(data: dict) -> list[dict]:
    """Turn Google's response into a simple list of routes, fastest first."""
    routes = []
    for r in data.get("routes", []):
        encoded = r.get("polyline", {}).get("encodedPolyline", "")
        routes.append({
            "summary": r.get("description", ""),
            "labels": r.get("routeLabels", []),
            "distance_m": r.get("distanceMeters", 0),
            "duration_s": _seconds(r.get("duration")),             # with traffic
            "free_flow_duration_s": _seconds(r.get("staticDuration")),  # no traffic
            "path": decode_polyline(encoded),
        })
    routes.sort(key=lambda x: x["duration_s"] if x["duration_s"] is not None else 1e18)
    for i, route in enumerate(routes):
        route["id"] = i
    return routes


# --------------------------------------------------------------- network call
class RoutesApiError(RoutingError):
    pass


def fetch_routes(origin: str | dict, destination: str | dict,
                 api_key: str = config.GOOGLE_MAPS_API_KEY,
                 session: requests.Session | None = None) -> list[dict]:
    if not api_key:
        raise RoutesApiError("GOOGLE_MAPS_API_KEY is not set")
    http = session or requests
    resp = http.post(
        config.ROUTES_API_URL,
        json=build_routes_request(origin, destination),
        headers={
            "Content-Type": "application/json",
            "X-Goog-Api-Key": api_key,
            "X-Goog-FieldMask": config.ROUTES_FIELD_MASK,
        },
        timeout=config.ROUTES_REQUEST_TIMEOUT_S,
    )
    if resp.status_code != 200:
        try:
            msg = resp.json().get("error", {}).get("message", resp.text)
        except ValueError:
            msg = resp.text
        raise RoutesApiError(f"Routes API error {resp.status_code}: {msg}")
    return parse_routes_response(resp.json())
