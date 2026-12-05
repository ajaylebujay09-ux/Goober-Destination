"""Find more route choices when OSRM returns fewer than we want.

Two simple, common tricks, tried in this order:
  1. the same trip with highways excluded (often the "main street" option)
  2. routes forced through a "via point" placed to the left or right of the
     straight start->end line, which pushes the route onto another corridor
A new route is kept only if it is:
  - not much slower than the fastest route (config.TRIP_VIA_MAX_STRETCH)
  - really different: shares at most TRIP_VIA_MAX_SHARED of its length with
    every route we already have (ignoring the first/last TRIP_ACCESS_KM,
    which all routes share anyway)
  - clean: never drives the same road piece twice (no loop / U-turn detour)
Everything tried is counted in a small report, shown on the map page.
"""
from __future__ import annotations

import math
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

import config


def new_report(osrm_routes: int) -> dict:
    return {"osrm_routes": osrm_routes, "tried": 0, "kept": 0, "rejected": {}, "errors": 0,
            "last_error": None, "attempts": []}


def _thin(path: list, max_points: int = 80) -> list:
    if len(path) <= max_points:
        return [list(p) for p in path]
    step = len(path) / max_points
    out = [list(path[int(i * step)]) for i in range(max_points)]
    return out + [list(path[-1])]


def _log(report: dict, kind: str, via, result: str, route: dict | None = None) -> None:
    report["attempts"].append({
        "kind": kind, "via": via, "result": result,
        "minutes": round(route["duration_s"] / 60, 1) if route else None,
        "path": _thin(route["path"]) if route and route.get("path") else [],
    })


def via_candidates(origin: dict, destination: dict,
                   offsets: tuple = config.TRIP_VIA_OFFSETS,
                   side_km: tuple = config.TRIP_VIA_SIDE_KM) -> list[dict]:
    """Via points beside the straight start->end line (lat/lng dicts).

    offsets: (position along the trip 0..1, sideways distance as a share of
    the trip length; + = left of the travel direction, - = right). The
    sideways distance is kept within side_km (min, max) kilometres.
    """
    lat0 = math.radians((origin["lat"] + destination["lat"]) / 2)
    kx = 111.32 * math.cos(lat0)                     # km per degree of longitude here
    ky = 110.57                                      # km per degree of latitude
    dx = (destination["lng"] - origin["lng"]) * kx
    dy = (destination["lat"] - origin["lat"]) * ky
    length = math.hypot(dx, dy)
    if length < 1e-6:
        return []
    px, py = -dy / length, dx / length               # unit vector to the left
    lo, hi = side_km
    out = []
    for along, side in offsets:
        dist = math.copysign(min(max(abs(side) * length, lo), hi), side)
        x = origin["lng"] * kx + dx * along + px * dist
        y = origin["lat"] * ky + dy * along + py * dist
        out.append({"lat": y / ky, "lng": x / kx})
    return out


def _middle_lengths(route: dict, skip_km: float) -> dict:
    """{piece key: metres} for the route without its first/last skip_km."""
    segs = [s for s in route.get("segments", []) if s.get("key") is not None]
    total = sum(s["distance_m"] for s in segs) / 1000
    out, cum = {}, 0.0
    for s in segs:
        km = s["distance_m"] / 1000
        if cum >= skip_km and total - cum - km >= skip_km:
            out[s["key"]] = s["distance_m"]
        cum += km
    if not out:                                     # very short trip: use everything
        out = {s["key"]: s["distance_m"] for s in segs}
    return out


def shared_share(candidate: dict, other: dict, skip_km: float = config.TRIP_ACCESS_KM) -> float:
    """Share of the candidate's length (middle part) that is also on `other` (0..1)."""
    mine = _middle_lengths(candidate, skip_km)
    total = sum(mine.values())
    if total <= 0:
        return 1.0
    theirs = {s["key"] for s in other.get("segments", []) if s.get("key") is not None}
    return sum(d for k, d in mine.items() if k in theirs) / total


def has_loop(route: dict) -> bool:
    """True if the route drives a road piece twice or turns back on itself."""
    seen = set()
    for s in route.get("segments", []):
        k = s.get("key")
        if k is None:
            continue
        a, b = k
        if (a, b) in seen or (b, a) in seen:
            return True
        seen.add((a, b))
    return False


def accept(candidate: dict, kept: list[dict],
           max_stretch: float = config.TRIP_VIA_MAX_STRETCH,
           max_shared: float = config.TRIP_VIA_MAX_SHARED) -> tuple[bool, str]:
    if not candidate.get("segments"):
        return False, "no road details"
    fastest = min(r["duration_s"] for r in kept)
    if candidate["duration_s"] > (1 + max_stretch) * fastest:
        return False, "too slow"
    if has_loop(candidate):
        return False, "loop / U-turn"
    for r in kept:
        if shared_share(candidate, r) > max_shared:
            return False, "too similar"
    return True, "ok"


def add_via_alternatives(origin: dict, destination: dict, routes: list[dict],
                         fetch_via: Callable[[dict, dict, dict], list[dict]],
                         fetch_avoid: Callable[[dict, dict], list[dict]] | None = None,
                         target: int = config.TRIP_TARGET_ROUTES,
                         max_requests: int = config.TRIP_VIA_MAX_REQUESTS,
                         gap_s: float = config.OSRM_REQUEST_GAP_S,
                         report: dict | None = None,
                         parallel: int = 1,
                         budget_s: float | None = None) -> list[dict]:
    """Return `routes` plus up to (target - len(routes)) extra sensible routes,
    fastest first. fetch_via(origin, via, destination) and
    fetch_avoid(origin, destination) each return 0 or 1 route.
    If `report` (from new_report) is given, it is filled in."""
    report = report if report is not None else new_report(len(routes))
    kept = list(routes)
    if not kept or len(kept) >= target:
        return kept

    attempts: list[tuple[str, object]] = []
    if fetch_avoid is not None and config.TRIP_TRY_AVOID_HIGHWAY:
        attempts.append(("avoid highways", None))
    attempts += [("via", v) for v in via_candidates(origin, destination)]

    pool: list[tuple[dict, object]] = []          # candidates rejected by the strict rules
    retry: list[tuple[str, object]] = []          # requests that failed (server busy)

    def ask(kind, via, wait):
        if report["tried"] and wait:
            time.sleep(wait)
        report["tried"] += 1
        try:
            return fetch_avoid(origin, destination) if kind == "avoid highways" \
                else fetch_via(origin, via, destination)
        except Exception as exc:              # one failed request should not break planning
            report["errors"] += 1
            report["last_error"] = str(exc)[:200]
            _log(report, kind, via, f"error: {str(exc)[:120]}")
            return None

    def consider(kind, via, found):
        if found is None:
            if kind == "via":                 # a refused option ("avoid highways") will not work later either
                retry.append((kind, via))
            return
        if not found:
            report["rejected"]["no route"] = report["rejected"].get("no route", 0) + 1
            _log(report, kind, via, "no route")
            return
        ok, why = accept(found[0], kept)
        if ok:
            found[0]["via"] = via if via is not None else kind
            kept.append(found[0])
            report["kept"] += 1
            _log(report, kind, via, "kept", found[0])
        else:
            report["rejected"][why] = report["rejected"].get(why, 0) + 1
            _log(report, kind, via, why, found[0])
            if why in ("too slow", "too similar"):
                pool.append((found[0], via if via is not None else kind))

    deadline = time.monotonic() + budget_s if budget_s else None

    def time_left() -> bool:
        return deadline is None or time.monotonic() < deadline

    i = 0
    while i < len(attempts) and len(kept) < target and report["tried"] < max_requests and time_left():
        n = max(1, min(parallel, max_requests - report["tried"], len(attempts) - i))
        batch = attempts[i:i + n]
        i += n
        if n == 1:
            results = [ask(*batch[0], gap_s)]
        else:                                     # a few requests at once, then a short pause
            if report["tried"] and gap_s:
                time.sleep(gap_s)
            with ThreadPoolExecutor(max_workers=n) as ex:
                results = list(ex.map(lambda kv: ask(kv[0], kv[1], 0), batch))
        for (kind, via), found in zip(batch, results):
            if len(kept) < target:
                consider(kind, via, found)
    if not time_left():
        report["out_of_time"] = True

    # failed requests: the public server was busy, so wait longer and try them once more
    wait = config.OSRM_RETRY_WAIT_S if gap_s else 0
    while retry and len(kept) < target and time_left():
        kind, via = retry.pop(0)
        found = ask(kind, via, wait)
        if found is not None:
            consider(kind, via, found)

    # still too few: take the best candidates we already have, with looser rules
    relax_routes(kept, pool, target, report)
    kept.sort(key=lambda r: r["duration_s"])
    for i, r in enumerate(kept):
        r["id"] = i
    return kept


def relax_routes(kept: list[dict], pool: list[tuple[dict, object]], target: int, report: dict) -> None:
    """Add candidates that the strict rules turned away, most different first."""
    def overlap(r):
        return max(shared_share(r, k) for k in kept)
    while len(kept) < target and pool:
        pool.sort(key=lambda item: overlap(item[0]))
        route, via = pool.pop(0)
        ok, _ = accept(route, kept, max_stretch=config.TRIP_RELAXED_STRETCH,
                       max_shared=config.TRIP_RELAXED_SHARED)
        if ok:
            route["via"] = via
            route["relaxed"] = True
            kept.append(route)
            report["kept"] += 1
            report["relaxed"] = report.get("relaxed", 0) + 1


def describe(report: dict | None) -> str:
    """One plain sentence for the page, e.g. why there are only 2 routes."""
    if not report:
        return ""
    n = report["osrm_routes"]
    if report["tried"] == 0:
        return f"OSRM found {n} route{'s' if n != 1 else ''}."
    parts = [f"{v} {k}" for k, v in report["rejected"].items()]
    if report["errors"]:
        parts.append(f"{report['errors']} request error{'s' if report['errors'] > 1 else ''}")
    text = (f"OSRM found {n}; we tried {report['tried']} extra route"
            f"{'s' if report['tried'] > 1 else ''} and kept {report['kept']}")
    text += f" (rejected: {', '.join(parts)})." if parts else "."
    if report.get("out_of_time"):
        text += " (Stopped early: the route server was slow.)"
    if report.get("relaxed"):
        text += f" {report['relaxed']} of them with looser rules (more similar or slower)."
    if report.get("osm"):
        text += f" {report['osm']}"
    if report.get("last_error"):
        text += f" Last error: {report['last_error']}"
    return text
