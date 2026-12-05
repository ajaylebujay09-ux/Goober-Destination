"""Phase 3 router change: decide with the traffic EXPECTED when the driver
reaches each route, not the traffic right now.

For a driver leaving at time t, route r is judged at t + offset_r
(config.BOTTLENECK_OFFSET_MIN), using:
    predicted background flow at t + offset_r      (from the forecaster)
  + our own app drivers already scheduled to be there then   (self-aware)
The decision rule itself (fairness cap, road caps, least total cost) is the
same Phase 2 rule in routing.assign.choose_coordinated.
"""
from __future__ import annotations

from dataclasses import replace

import config
from network.model import FlowState, Network
from routing.assign import Decision, choose_coordinated, choose_selfish

STEPS_PER_HOUR = 60 / config.STEP_MIN
VEHICLE_VPH = STEPS_PER_HOUR      # one vehicle in a 5-min step = 12 vehicles/hour


def state_from_rates(network: Network, background_vph: dict, app_vph: dict) -> FlowState:
    """A FlowState where each route's background flow and app flow are given
    as vehicles/hour (e.g. predicted for a future moment)."""
    routes = tuple(replace(r, background_flow=float(background_vph[r.id])) for r in network.routes)
    net = Network(network.origin, network.destination, routes)
    return FlowState(net, {k: float(v) for k, v in app_vph.items()},
                     {k: float(v) for k, v in app_vph.items()})


def choose_reactive(network: Network, observed_now_vph: dict, app_pending_vph: dict,
                    epsilon: float) -> Decision:
    """Our Phase 2 rule with background traffic as it is NOW (no forecast)."""
    return choose_coordinated(state_from_rates(network, observed_now_vph, app_pending_vph),
                              epsilon, VEHICLE_VPH)


def choose_predictive(network: Network, predicted_at_arrival_vph: dict,
                      app_pending_at_arrival_vph: dict, epsilon: float) -> Decision:
    """Our Phase 2 rule on flows PREDICTED for when the driver gets there."""
    return choose_coordinated(
        state_from_rates(network, predicted_at_arrival_vph, app_pending_at_arrival_vph),
        epsilon, VEHICLE_VPH)


def choose_selfish_now(network: Network, observed_now_vph: dict, app_now_vph: dict) -> Decision:
    """Baseline: fastest route right now (what navigation apps do)."""
    return choose_selfish(state_from_rates(network, observed_now_vph, app_now_vph), VEHICLE_VPH)
