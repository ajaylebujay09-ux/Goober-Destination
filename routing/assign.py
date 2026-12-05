"""Route choice strategies for one new driver.

- choose_coordinated: OUR router. Constrained system-optimal, greedy version:
    1. Only routes whose suitability cap is not full (residential streets,
       school zones in school hours, cycling routes - network/suitability.py).
    2. Fairness cap: route time <= (1 + epsilon) * fastest allowed route time.
    3. Among those, pick the route that adds the LEAST total cost to everybody
       (extra vehicle-minutes + weighted extra CO2), times the road-type penalty.
  It is self-aware: times include every driver we already assigned.
- choose_selfish: what Google/Waze do: the fastest route for this driver.
- choose_naive: baseline "send every other driver to the 2nd-best route".

All functions read a FlowState and never change it.
"""
from __future__ import annotations

from dataclasses import dataclass

import config
from network.model import FlowState, route_co2_kg

TOL = 1e-9


@dataclass(frozen=True)
class Decision:
    route_id: str
    expected_time_min: float      # time on the chosen route (including this driver)
    fastest_time_min: float       # fastest route this driver could have had
    reason: str

    @property
    def delay_vs_fastest_min(self) -> float:
        return max(0.0, self.expected_time_min - self.fastest_time_min)


def _times_with_driver(state: FlowState, vehicles: float) -> dict:
    return {r.id: state.time(r.id, extra=vehicles) for r in state.network.routes}


def marginal_cost(state: FlowState, route_id: str,
                  vehicles: float = config.VEHICLES_PER_REQUEST) -> float:
    """Extra vehicle-minutes for EVERYONE on the route if `vehicles` join it,
    per added vehicle (own time + the delay they cause to others)."""
    flow = state.flow(route_id)
    before = flow * state.time(route_id)
    after = (flow + vehicles) * state.time(route_id, extra=vehicles)
    return (after - before) / vehicles


def marginal_co2_kg(state: FlowState, route_id: str,
                    vehicles: float = config.VEHICLES_PER_REQUEST) -> float:
    """Extra kg CO2 on the route (everyone) per added vehicle."""
    route = state.network.route(route_id)
    flow = state.flow(route_id)
    return (route_co2_kg(route, flow + vehicles) - route_co2_kg(route, flow)) / vehicles


def social_cost(state: FlowState, route_id: str,
                vehicles: float = config.VEHICLES_PER_REQUEST) -> float:
    """What our router minimises for one added vehicle on a route."""
    cost = (marginal_cost(state, route_id, vehicles)
            + config.CO2_WEIGHT_MIN_PER_KG * marginal_co2_kg(state, route_id, vehicles))
    return cost * state.suitability(route_id).penalty


def app_cap_ok(state: FlowState, route_id: str,
               vehicles: float = config.VEHICLES_PER_REQUEST) -> bool:
    cap = state.suitability(route_id).cap
    return cap is None or state.app_vehicles[route_id] + vehicles <= cap + TOL


def choose_selfish(state: FlowState,
                   vehicles: float = config.VEHICLES_PER_REQUEST) -> Decision:
    times = _times_with_driver(state, vehicles)
    best = min(times, key=times.get)
    return Decision(best, times[best], times[best], "fastest route")


def choose_naive(state: FlowState, driver_index: int,
                 vehicles: float = config.VEHICLES_PER_REQUEST) -> Decision:
    times = _times_with_driver(state, vehicles)
    ranked = sorted(times, key=times.get)
    if driver_index % 2 == 1 and len(ranked) > 1:
        return Decision(ranked[1], times[ranked[1]], times[ranked[0]], "every 2nd driver -> 2nd-best")
    return Decision(ranked[0], times[ranked[0]], times[ranked[0]], "fastest route")


def choose_coordinated(state: FlowState, epsilon: float = config.EPSILON_DEFAULT,
                       vehicles: float = config.VEHICLES_PER_REQUEST) -> Decision:
    if not 0.0 <= epsilon <= config.EPSILON_MAX:
        raise ValueError(f"epsilon must be between 0 and {config.EPSILON_MAX}")
    times = _times_with_driver(state, vehicles)

    allowed = [rid for rid in times if app_cap_ok(state, rid, vehicles)]
    if not allowed:                       # every route capped: never strand a driver
        allowed = list(times)
    fastest = min(times[rid] for rid in allowed)
    fair = [rid for rid in allowed if times[rid] <= (1.0 + epsilon) * fastest + TOL]

    def score(rid):
        return (social_cost(state, rid, vehicles), times[rid])

    best = min(fair, key=score)
    reason = ("fastest route" if times[best] <= fastest + TOL
              else f"lower total delay, within {epsilon:.0%} of fastest")
    return Decision(best, times[best], fastest, reason)
