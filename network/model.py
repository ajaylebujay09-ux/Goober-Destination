"""Toy road network: routes, travel times (BPR), CO2, and system totals.

Everything here is a pure function or an immutable dataclass.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import config


@dataclass(frozen=True)
class Route:
    id: str
    name: str
    road_type: str
    length_km: float
    free_flow_min: float
    capacity_vph: float
    background_flow: float
    waypoint: dict
    school_zone: bool = False
    cyclist_route: bool = False

    @property
    def penalty_factor(self) -> float:
        return config.ROAD_TYPE_RULES.get(self.road_type, {}).get("penalty_factor", 1.0)

    @property
    def max_app_vehicles(self) -> float | None:
        return config.ROAD_TYPE_RULES.get(self.road_type, {}).get("max_app_vehicles")


@dataclass(frozen=True)
class Network:
    origin: dict
    destination: dict
    routes: tuple[Route, ...]

    def route(self, route_id: str) -> Route:
        for r in self.routes:
            if r.id == route_id:
                return r
        raise KeyError(route_id)


def load_network(cfg: dict | None = None) -> Network:
    cfg = cfg or config.TOY_NETWORK
    routes = tuple(Route(**r) for r in cfg["routes"])
    if len({r.id for r in routes}) != len(routes):
        raise ValueError("Route ids must be unique")
    return Network(origin=cfg["origin"], destination=cfg["destination"], routes=routes)


# ------------------------------------------------------------ travel time
def bpr_time(free_flow_min: float, flow: float, capacity: float,
             alpha: float = config.BPR_ALPHA, beta: float = config.BPR_BETA) -> float:
    """BPR volume-delay function: minutes to drive the route at this flow."""
    if capacity <= 0:
        raise ValueError("capacity must be > 0")
    return free_flow_min * (1.0 + alpha * (max(flow, 0.0) / capacity) ** beta)


def route_time(route: Route, flow: float) -> float:
    return bpr_time(route.free_flow_min, flow, route.capacity_vph)


# ------------------------------------------------------------ emissions
def co2_g_per_km(speed_kmh: float) -> float:
    """Linear interpolation in config.CO2_G_PER_KM_BY_SPEED (flat beyond the ends)."""
    pts = config.CO2_G_PER_KM_BY_SPEED
    if speed_kmh <= pts[0][0]:
        return pts[0][1]
    for (v0, g0), (v1, g1) in zip(pts, pts[1:]):
        if speed_kmh <= v1:
            return g0 + (g1 - g0) * (speed_kmh - v0) / (v1 - v0)
    return pts[-1][1]


def route_co2_kg(route: Route, flow: float) -> float:
    """Total kg CO2 for `flow` vehicles driving the route in one hour."""
    t = route_time(route, flow)
    speed = route.length_km / (t / 60.0)
    return flow * route.length_km * co2_g_per_km(speed) / 1000.0


# ------------------------------------------------------------ state + totals
@dataclass
class FlowState:
    """New vehicles added on top of background traffic, per route.

    new_vehicles: every new driver in this scenario (app users AND others).
    app_vehicles: only the drivers WE assigned (used for road-type caps).
    """
    network: Network
    new_vehicles: dict = field(default_factory=dict)
    app_vehicles: dict = field(default_factory=dict)
    when: object = None            # pd.Timestamp: clock for time-of-day rules (school zones)
    rules_on: bool = True          # False = ignore road suitability (for comparison)

    def __post_init__(self):
        for r in self.network.routes:
            self.new_vehicles.setdefault(r.id, 0.0)
            self.app_vehicles.setdefault(r.id, 0.0)

    def flow(self, route_id: str) -> float:
        return self.network.route(route_id).background_flow + self.new_vehicles[route_id]

    def time(self, route_id: str, extra: float = 0.0) -> float:
        """Travel time on a route if `extra` more vehicles joined it."""
        return route_time(self.network.route(route_id), self.flow(route_id) + extra)

    def add(self, route_id: str, vehicles: float, by_app: bool) -> None:
        self.new_vehicles[route_id] += vehicles
        if by_app:
            self.app_vehicles[route_id] += vehicles

    def copy(self) -> "FlowState":
        return FlowState(self.network, dict(self.new_vehicles), dict(self.app_vehicles),
                         self.when, self.rules_on)

    def suitability(self, route_id: str):
        """Penalty and cap for extra traffic on this route right now."""
        from network.suitability import Suitability, for_route
        if not self.rules_on:
            return Suitability(1.0, None, ())
        return for_route(self.network.route(route_id), self.when)


def summarize(state: FlowState) -> dict:
    """Per-route numbers and system totals (for one hour of traffic)."""
    routes, total_vh, total_co2_kg, total_flow = [], 0.0, 0.0, 0.0
    for r in state.network.routes:
        flow = state.flow(r.id)
        t = route_time(r, flow)
        speed = r.length_km / (t / 60.0)
        co2_kg = route_co2_kg(r, flow)
        vh = flow * t / 60.0
        total_vh += vh
        total_co2_kg += co2_kg
        total_flow += flow
        suit = state.suitability(r.id)
        routes.append({
            "id": r.id, "name": r.name, "road_type": r.road_type,
            "school_zone": r.school_zone, "cyclist_route": r.cyclist_route,
            "penalty": suit.penalty, "cap_app_vph": suit.cap, "rules": list(suit.reasons),
            "background_flow": r.background_flow,
            "new_vehicles": state.new_vehicles[r.id],
            "app_vehicles": state.app_vehicles[r.id],
            "flow": flow, "capacity_vph": r.capacity_vph,
            "volume_capacity_ratio": flow / r.capacity_vph,
            "free_flow_min": r.free_flow_min,
            "travel_time_min": t, "speed_kmh": speed,
            "vehicle_hours": vh, "co2_kg": co2_kg,
        })
    return {
        "routes": routes,
        "total_flow": total_flow,
        "total_vehicle_hours": total_vh,
        "total_co2_kg": total_co2_kg,
    }
