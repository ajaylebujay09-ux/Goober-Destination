"""Hand-off from our system to Google Maps turn-by-turn navigation.

Our system decides WHICH route a driver takes. Google Maps does the actual
navigation. We force Google Maps onto our chosen route by adding a few
waypoints sampled from that route.

Everything here is a pure function (no network, no global state).
"""
from __future__ import annotations

from typing import Sequence
from urllib.parse import urlencode

import config

LatLng = tuple[float, float]


def validate_latlng(point: Sequence[float]) -> LatLng:
    """Return (lat, lng) as floats, or raise ValueError if out of range."""
    if len(point) != 2:
        raise ValueError(f"Expected (lat, lng), got {point!r}")
    lat, lng = float(point[0]), float(point[1])
    if not -90.0 <= lat <= 90.0:
        raise ValueError(f"Latitude out of range: {lat}")
    if not -180.0 <= lng <= 180.0:
        raise ValueError(f"Longitude out of range: {lng}")
    return lat, lng


def sample_waypoints(path: Sequence[Sequence[float]], n: int) -> list[LatLng]:
    """Pick `n` evenly spaced interior points from a route polyline.

    The first and last points (origin / destination) are never returned.
    If the path is too short, fewer points are returned.
    """
    if n <= 0:
        return []
    pts = [validate_latlng(p) for p in path]
    interior = pts[1:-1]
    if len(interior) <= n:
        return interior
    # Evenly spaced positions at fractions 1/(n+1), 2/(n+1), ... n/(n+1).
    step = (len(interior) - 1) / (n + 1)
    return [interior[round(step * (i + 1))] for i in range(n)]


def _fmt(p: LatLng) -> str:
    return f"{p[0]:.6f},{p[1]:.6f}"


def build_maps_url(
    origin: Sequence[float],
    destination: Sequence[float],
    waypoints: Sequence[Sequence[float]] = (),
    travel_mode: str = config.DEFAULT_TRAVEL_MODE,
) -> str:
    """Build a Google Maps directions URL (works on desktop and phones)."""
    if travel_mode not in config.ALLOWED_TRAVEL_MODES:
        raise ValueError(f"Unsupported travel mode: {travel_mode}")
    if len(waypoints) > config.MAX_HANDOFF_WAYPOINTS:
        raise ValueError(
            f"Too many waypoints ({len(waypoints)} > {config.MAX_HANDOFF_WAYPOINTS})"
        )
    params = {
        "api": "1",
        "origin": _fmt(validate_latlng(origin)),
        "destination": _fmt(validate_latlng(destination)),
        "travelmode": travel_mode,
    }
    if waypoints:
        params["waypoints"] = "|".join(_fmt(validate_latlng(w)) for w in waypoints)
    return config.GOOGLE_MAPS_DIR_URL + "?" + urlencode(params, safe=",|")


def handoff_url_for_route(
    path: Sequence[Sequence[float]],
    travel_mode: str = config.DEFAULT_TRAVEL_MODE,
    max_waypoints: int = config.MAX_HANDOFF_WAYPOINTS,
) -> str:
    """Turn a full route polyline into a Google Maps navigation link."""
    if len(path) < 2:
        raise ValueError("A route needs at least an origin and a destination")
    waypoints = sample_waypoints(path, max_waypoints)
    return build_maps_url(path[0], path[-1], waypoints, travel_mode)


# ----------------------------------------------------------- one-point hand-off
# Google Maps links treat every waypoint as a STOP and snap it to the nearest
# address, so several points cause detours. For a real trip we therefore add
# ONE point: the middle of the longest stretch that only this route uses.
def _haversine_km(a, b) -> float:
    import math
    lat1, lng1, lat2, lng2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = (math.sin((lat2 - lat1) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2)
    return 2 * 6371.0 * math.asin(math.sqrt(h))


def point_at_km(path: Sequence[Sequence[float]], km: float) -> LatLng:
    """The point `km` kilometres along a path (linear between path points)."""
    pts = [validate_latlng(p) for p in path]
    done = 0.0
    for a, b in zip(pts, pts[1:]):
        step = _haversine_km(a, b)
        if done + step >= km and step > 0:
            f = (km - done) / step
            return (a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f)
        done += step
    return pts[-1]


def unique_stretch_km(route: dict, others: Sequence[dict], skip_km: float,
                      min_km: float = 0.2) -> tuple[float, float] | None:
    """(start_km, end_km) of the longest part of `route` used by no other
    route, ignoring the first/last skip_km. None if shorter than min_km."""
    other_keys = {s["key"] for o in others for s in o.get("segments", []) if s.get("key") is not None}
    segs = route.get("segments", [])
    total = sum(s["distance_m"] for s in segs) / 1000
    best, cur_start, cum = None, None, 0.0
    for s in segs:
        km = s["distance_m"] / 1000
        unique = (s.get("key") is not None and s["key"] not in other_keys
                  and cum >= skip_km and total - cum - km >= skip_km)
        if unique and cur_start is None:
            cur_start = cum
        if not unique and cur_start is not None:
            if best is None or cum - cur_start > best[1] - best[0]:
                best = (cur_start, cum)
            cur_start = None
        cum += km
    if cur_start is not None and (best is None or cum - cur_start > best[1] - best[0]):
        best = (cur_start, cum)
    if best is None or best[1] - best[0] < min_km:
        return None
    return best


def handoff_url_one_point(route: dict, others: Sequence[dict], skip_km: float = 1.0,
                          travel_mode: str = config.DEFAULT_TRAVEL_MODE) -> str:
    """Google Maps link with at most ONE waypoint, in the middle of the stretch
    that only this route uses (no waypoint if it has none)."""
    path = route["path"]
    if len(path) < 2:
        raise ValueError("A route needs at least an origin and a destination")
    stretch = unique_stretch_km(route, others, skip_km)
    waypoints = []
    if stretch is not None:
        seg_total = sum(s["distance_m"] for s in route.get("segments", [])) / 1000
        path_total = sum(_haversine_km(a, b) for a, b in zip(path, path[1:]))
        scale = path_total / seg_total if seg_total else 1.0      # segment km -> path km
        waypoints = [point_at_km(path, (stretch[0] + stretch[1]) / 2 * scale)]
    return build_maps_url(path[0], path[-1], waypoints, travel_mode)
