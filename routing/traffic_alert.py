"""Traffic alert for the map page: is a jam likely on a route during this trip
(in the next hour), and which route avoids it?

For every route we look at the traffic the forecast expects AT THE MOMENT the
driver reaches each road piece (the same forecast the predictive router uses,
including scheduled events and the group of app drivers). A route has
"traffic likely" when, within TRIP_ALERT_HORIZON_MIN minutes of leaving,

  - a main road piece on it is at least TRIP_JAM_VC full (cars / capacity), or
  - the whole route is at least TRIP_JAM_DELAY_SHARE slower than with no traffic,

and the driver would lose at least TRIP_JAM_MIN_LOSS_MIN minutes to it.

If the route a normal navigation app would pick (fastest right now) has traffic
likely, the fastest route WITHOUT traffic likely becomes "highly recommended",
as long as it is not more than TRIP_AVOID_MAX_EXTRA_MIN slower than driving
into the jam. Pure functions: numbers in, plain dict out.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

import config
from network.trip_network import TripNetwork, piece_times, route_times


def route_outlook(net: TripNetwork, r: int, flows: np.ndarray, depart: pd.Timestamp) -> dict:
    """Traffic forecast for route r (flows = cars/hour on each piece when the driver gets there)."""
    pieces = np.flatnonzero(net.incidence[r])
    t = piece_times(net, flows)
    free = float(net.t0_min[pieces].sum())
    with_traffic = float(t[pieces].sum())
    loss = with_traffic - free
    vc = flows / net.effective_capacity
    main = pieces[~net.access[pieces]] if (~net.access[pieces]).any() else pieces
    soon = main[net.offset_min[main] <= config.TRIP_ALERT_HORIZON_MIN]
    jam_pieces = soon[vc[soon] >= config.TRIP_JAM_VC]
    slow_route = with_traffic >= (1 + config.TRIP_JAM_DELAY_SHARE) * free
    likely = bool((len(jam_pieces) or slow_route) and loss >= config.TRIP_JAM_MIN_LOSS_MIN)
    out = {"traffic_likely": likely, "free_min": round(free, 1), "with_traffic_min": round(with_traffic, 1),
           "loss_min": round(loss, 1), "worst_fullness": round(float(vc[soon].max()) if len(soon) else 0.0, 2),
           "jam_at": None, "jam_in_min": None}
    if likely:
        # where it starts: the first piece that is jammed, or else the fullest piece
        first = jam_pieces[np.argmin(net.offset_min[jam_pieces])] if len(jam_pieces) else \
            soon[np.argmax(vc[soon])] if len(soon) else main[0]
        minutes = float(net.offset_min[first])
        out["jam_in_min"] = round(minutes)
        out["jam_at"] = f"{depart + pd.Timedelta(minutes=minutes):%H:%M}"
    return out


def traffic_outlook(net: TripNetwork, depart: pd.Timestamp, flows_now: np.ndarray,
                    flows_arrival: np.ndarray, epsilon: float) -> dict:
    """Per-route outlook + which route (if any) is highly recommended, and why."""
    routes = [route_outlook(net, r, flows_arrival, depart) for r in range(net.n_routes)]
    now = route_times(net, flows_now)
    arrival = route_times(net, flows_arrival)
    usual = int(np.argmin(now))                 # what a normal navigation app picks right now
    result = {"routes": routes, "usual_route": usual, "recommended": None, "message": None,
              "within_fairness": None}
    if not any(r["traffic_likely"] for r in routes):
        return result
    clear = [r for r in range(net.n_routes) if not routes[r]["traffic_likely"]]
    jammed = [r for r in range(net.n_routes) if routes[r]["traffic_likely"]]
    if not clear:
        worst = max(jammed, key=lambda r: routes[r]["loss_min"])
        result["message"] = (f"Heavy traffic is likely on every route (up to +{routes[worst]['loss_min']:.0f} min). "
                             f"Leaving a bit earlier or later may help.")
        return result
    target = usual if routes[usual]["traffic_likely"] else min(jammed, key=lambda r: arrival[r])
    best = min(clear, key=lambda r: arrival[r])
    extra = float(arrival[best] - arrival[target])
    if extra > config.TRIP_AVOID_MAX_EXTRA_MIN:
        result["message"] = (f"Traffic is likely on Route {target + 1} around {routes[target]['jam_at']} "
                             f"(+{routes[target]['loss_min']:.0f} min), but the clear routes take much longer.")
        return result
    result["recommended"] = best
    result["jammed_route"] = target
    result["within_fairness"] = bool(arrival[best] <= (1 + epsilon) * float(arrival.min()) + 1e-9)
    gain = -extra
    result["message"] = (
        f"Traffic is likely on Route {target + 1} around {routes[target]['jam_at']} "
        f"(about +{routes[target]['loss_min']:.0f} min). Route {best + 1} avoids it"
        + (f" and is {gain:.0f} min faster." if gain >= 0.5 else
           " for about the same time." if gain > -0.5 else f" for only {-gain:.0f} min more."))
    return result
