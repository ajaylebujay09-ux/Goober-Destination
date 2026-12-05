"""The Phase 2/3 decision rule on real routes for ANY trip.

Same rule as routing.assign.choose_coordinated, but each route is a chain of
road pieces (some shared with other routes):
  1. skip a route if it would push a local cut-through street over its app cap
  2. fairness cap: route time <= (1 + epsilon) x fastest allowed route
  3. pick the route that adds the least total cost for everybody
     (extra vehicle-minutes + CO2 weight x extra kg CO2, x road-type penalty)

A group of drivers is planned three ways (as in Phase 3):
  selfish    : everyone takes the fastest route for traffic NOW (Google today)
  reactive   : our rule with traffic NOW, counting our own drivers
  predictive : our rule with traffic predicted for WHEN each driver reaches
               each road piece, counting our own drivers
The result is measured with the traffic that really happens at arrival.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

import config
from network.trip_network import (
    Surge, TripNetwork, background_vph, piece_co2_kg_per_hour, piece_times, route_times,
    surge_vph,
)

STRATEGIES = ("selfish", "reactive", "predictive")
TOL = 1e-9


@dataclass(frozen=True)
class TripDecision:
    route: int
    expected_time_min: float
    fastest_time_min: float
    reason: str


def _route_flows(net: TripNetwork, base: np.ndarray, r: int, delta: float) -> np.ndarray:
    return base + delta * net.app_incidence[r]


def choose(net: TripNetwork, background: np.ndarray, app: np.ndarray, epsilon: float,
           delta: float) -> TripDecision:
    """Our rule for one more driver (adds `delta` cars/hour to the chosen route)."""
    if not 0.0 <= epsilon <= config.EPSILON_MAX:
        raise ValueError(f"epsilon must be between 0 and {config.EPSILON_MAX}")
    base = background + app
    times = np.array([route_times(net, _route_flows(net, base, r, delta))[r] for r in range(net.n_routes)])
    allowed = [r for r in range(net.n_routes)
               if np.all(app[net.app_incidence[r]] + delta <= net.max_app[net.app_incidence[r]] + TOL)]
    if not allowed:
        allowed = list(range(net.n_routes))
    fastest = min(times[r] for r in allowed)
    fair = [r for r in allowed if times[r] <= (1 + epsilon) * fastest + TOL]

    t_before = piece_times(net, base)
    co2_before = piece_co2_kg_per_hour(net, base)

    def cost(r):
        after = _route_flows(net, base, r, delta)
        m = net.app_incidence[r]
        d_vmin = (after * piece_times(net, after) - base * t_before)[m]
        d_co2 = (piece_co2_kg_per_hour(net, after) - co2_before)[m]
        return (float(((d_vmin + config.CO2_WEIGHT_MIN_PER_KG * d_co2) * net.penalty[m]).sum()) / delta,
                times[r])

    best = min(fair, key=cost)
    reason = ("fastest route" if times[best] <= fastest + TOL
              else f"less total delay and CO2, within {epsilon:.0%} of fastest")
    return TripDecision(best, float(times[best]), float(fastest), reason)


def choose_selfish(net: TripNetwork, background: np.ndarray, delta: float) -> TripDecision:
    times = np.array([route_times(net, _route_flows(net, background, r, delta))[r]
                      for r in range(net.n_routes)])
    r = int(np.argmin(times))
    return TripDecision(r, float(times[r]), float(times[r]), "fastest route now")


def plan_group(net: TripNetwork, depart: pd.Timestamp, n_drivers: int, epsilon: float,
               surge: Surge | None = None) -> dict:
    if not 1 <= n_drivers <= config.TRIP_MAX_GROUP:
        raise ValueError(f"group size must be 1-{config.TRIP_MAX_GROUP}")
    window_h = config.TRIP_GROUP_WINDOW_MIN / 60
    delta = 1 / window_h                                  # one car in the window, as cars/hour
    now = background_vph(net, depart, False) + surge_vph(net, surge, depart, False)
    truth = background_vph(net, depart, True) + surge_vph(net, surge, depart, True)
    predicted = truth          # time-of-day pattern + scheduled event = the forecast here

    t_bg = piece_times(net, truth)
    bg_cost = truth * t_bg
    bg_co2 = piece_co2_kg_per_hour(net, truth)
    cut = net.cut_through_mask()

    results, final_apps = {}, {}
    for strat in STRATEGIES:
        app = np.zeros_like(truth)
        picks = []
        for _ in range(n_drivers):
            if strat == "selfish":
                d = choose_selfish(net, now, delta)
            elif strat == "reactive":
                d = choose(net, now, app, epsilon, delta)
            else:
                d = choose(net, predicted, app, epsilon, delta)
            app += delta * net.app_incidence[d.route]
            picks.append(d.route)
        flows = truth + app
        rt = route_times(net, flows)
        main_fastest = float(rt.min())
        times = rt[picks]
        extra_vh = float((flows * piece_times(net, flows) - bg_cost).sum() / 60 * window_h)
        extra_co2 = float((piece_co2_kg_per_hour(net, flows) - bg_co2).sum() * window_h)
        results[strat] = {
            "split": [int(np.sum(np.array(picks) == r)) for r in range(net.n_routes)],
            "route_times_min": [round(float(x), 2) for x in rt],
            "avg_trip_min": float(times.mean()),
            "max_delay_min": float((times - main_fastest).max()),
            "max_delay_pct": float((times - main_fastest).max() / main_fastest * 100),
            "extra_vehicle_hours": extra_vh,
            "extra_co2_kg": extra_co2,
            "cut_through_cars": int(round(float((app[cut].max() if cut.any() else 0) * window_h))),
        }
        final_apps[strat] = app

    you = choose(net, predicted, final_apps["predictive"], epsilon, delta)
    you_info = {"route": you.route, "expected_time_min": you.expected_time_min,
                "fastest_time_min": you.fastest_time_min, "reason": you.reason}
    # traffic alert: is a jam likely on a route during this trip? then push the route that avoids it
    from routing.traffic_alert import traffic_outlook
    outlook = traffic_outlook(net, depart, now, predicted + final_apps["predictive"], epsilon)
    rec = outlook["recommended"]
    if rec is not None and outlook["within_fairness"]:
        t_rec = (you.expected_time_min if rec == you.route
                 else round(float(route_times(net, predicted + final_apps["predictive"])[rec]), 1))
        you_info = {"route": rec, "expected_time_min": t_rec,
                    "fastest_time_min": you.fastest_time_min,
                    "reason": f"avoids the traffic expected on Route {outlook['jammed_route'] + 1}"}
    return {
        "depart": f"{depart:%H:%M}",
        "window_min": config.TRIP_GROUP_WINDOW_MIN,
        "route_now_min": [round(float(x), 2) for x in route_times(net, now)],
        "route_at_arrival_min": [round(float(x), 2) for x in route_times(net, truth)],
        "strategies": results,
        "you": you_info,
        "traffic": outlook,
    }
