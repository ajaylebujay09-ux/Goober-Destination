"""Phase 2 dashboard engine for a REAL trip (the one planned on the map page).

Same interface and same three strategies as sim.engine.Simulation
(coordinated / selfish / naive), but the roads are the trip's real routes,
made of road pieces (shared pieces are shared), with simulated background
traffic for the trip's day and departure time. Like Phase 2, this is one
static hour: each driver adds 1 car/hour to the road pieces of their route.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

import config
from network.trip_network import (
    CLASS_NAMES, TripNetwork, _bottleneck_piece, background_vph, piece_co2_kg_per_hour, piece_times, route_times,
)
from routing.assign import Decision
from routing.trip_router import choose, choose_selfish
from sim.engine import STRATEGIES, is_app_user

VEH = config.VEHICLES_PER_REQUEST          # cars/hour added per driver


def route_ids(n: int) -> list[str]:
    return [str(i + 1) for i in range(n)]


class TripSimulation:
    def __init__(self, net: TripNetwork, depart: pd.Timestamp, origin_label: str, destination_label: str):
        self.net = net
        self.depart = depart
        self.ids = route_ids(net.n_routes)
        self.origin_label, self.destination_label = origin_label, destination_label
        self.background = background_vph(net, depart, at_arrival=False)
        self.reset()

    # ------------------------------------------------------------ driving
    def reset(self) -> None:
        S = self.net.incidence.shape[1]
        self.scenarios = {s: {"new": np.zeros(S), "app": np.zeros(S), "drivers": []} for s in STRATEGIES}
        self.n_drivers = 0

    def _times_with_one_more(self, base: np.ndarray) -> np.ndarray:
        return np.array([route_times(self.net, base + VEH * self.net.app_incidence[r])[r]
                         for r in range(self.net.n_routes)])

    def add_driver(self, driver_id: str, epsilon: float = config.EPSILON_DEFAULT,
                   uses_app: bool = True) -> Decision:
        if not 0.0 <= epsilon <= config.EPSILON_MAX:
            raise ValueError(f"epsilon must be between 0 and {config.EPSILON_MAX}")
        ours = None
        for name, sc in self.scenarios.items():
            if name == "coordinated" and uses_app:
                d = choose(self.net, self.background + sc["new"] - sc["app"], sc["app"], epsilon, VEH)
                r, exp, fast, why = d.route, d.expected_time_min, d.fastest_time_min, d.reason
            elif name == "naive" and uses_app:
                times = self._times_with_one_more(self.background + sc["new"])
                ranked = list(np.argsort(times))
                app_index = sum(1 for x in sc["drivers"] if x[2])      # alternate among APP drivers
                r = int(ranked[1]) if app_index % 2 == 1 and len(ranked) > 1 else int(ranked[0])
                exp, fast, why = times[r], times[ranked[0]], "every 2nd driver -> 2nd-best"
            else:
                d = choose_selfish(self.net, self.background + sc["new"], VEH)
                r, exp, fast, why = d.route, d.expected_time_min, d.fastest_time_min, "fastest route"
            by_app = uses_app and name != "selfish"
            sc["new"] += VEH * self.net.app_incidence[r]
            if by_app:
                sc["app"] += VEH * self.net.app_incidence[r]
            sc["drivers"].append((driver_id, r, by_app))
            if name == "coordinated":
                ours = Decision(self.ids[r], float(exp), float(fast), why)
        self.n_drivers += 1
        return ours

    def run_batch(self, n_drivers: int, epsilon: float, adoption: float, repair: bool = False) -> dict:
        start = self.n_drivers
        for i in range(n_drivers):
            self.add_driver(f"sim-{start + i}", epsilon, uses_app=is_app_user(i, adoption))
        if repair:
            self.repair_fairness(epsilon)
        return self.metrics()

    def repair_fairness(self, epsilon: float, rounds: int = 5) -> int:
        """Final check before departure: an app driver whose route ended up more
        than epsilon slower than the fastest route is moved to the fastest route
        that still respects the road caps. Returns how many drivers moved."""
        sc = self.scenarios["coordinated"]
        inc = self.net.app_incidence.astype(float)
        ref = self._reference()
        moved = 0
        for _ in range(rounds):
            changed = False
            for idx, (did, r, by_app) in enumerate(sc["drivers"]):
                if not by_app:
                    continue
                times = route_times(self.net, self.background + sc["new"])
                if times[r] <= (1 + epsilon) * times[ref].min() + 1e-9:
                    continue
                for alt in np.argsort(times):
                    alt = int(alt)
                    if alt == r:
                        break
                    m = self.net.app_incidence[alt]
                    if np.all(sc["app"][m] + VEH <= self.net.max_app[m] + 1e-9):
                        sc["new"] += VEH * (inc[alt] - inc[r])
                        sc["app"] += VEH * (inc[alt] - inc[r])
                        sc["drivers"][idx] = (did, alt, by_app)
                        moved += 1
                        changed = True
                        break
            if not changed:
                break
        return moved

    def has_driver(self, driver_id: str) -> bool:
        return any(d[0] == driver_id for d in self.scenarios["coordinated"]["drivers"])

    # ------------------------------------------------------------ measuring
    def _summary(self, sc: dict) -> dict:
        flows = self.background + sc["new"]
        t = piece_times(self.net, flows)
        co2 = piece_co2_kg_per_hour(self.net, flows)
        rt = route_times(self.net, flows)
        counts = [sum(1 for d in sc["drivers"] if d[1] == r) for r in range(self.net.n_routes)]
        cut = self.net.cut_through_mask()
        return {"flows": flows, "piece_t": t, "co2": co2, "route_t": rt, "counts": counts,
                "total_vh": float((flows * t).sum() / 60), "total_co2": float(co2.sum()),
                "residential": float(sc["new"][cut].max()) if cut.any() else 0.0}

    def _reference(self) -> np.ndarray:
        """Routes we promise to compare against: those without capped cut-through
        streets (like 'main roads' on the practice network). Fallback: all."""
        ok = np.array([not np.isfinite(self.net.max_app[self.net.app_incidence[r]]).any()
                       for r in range(self.net.n_routes)])
        return ok if ok.any() else np.ones(self.net.n_routes, dtype=bool)

    def _delays(self, sc: dict, route_t: np.ndarray, app_only: bool) -> dict:
        fastest = float(route_t[self._reference()].min())
        delays = [route_t[r] - fastest for _, r, by_app in sc["drivers"] if by_app or not app_only]
        if not delays:
            return {"count": 0, "avg_delay_min": 0.0, "max_delay_min": 0.0, "max_delay_pct": 0.0}
        return {"count": len(delays), "avg_delay_min": float(np.mean(delays)),
                "max_delay_min": float(max(delays)), "max_delay_pct": float(max(delays) / fastest * 100)}

    def metrics(self) -> dict:
        out = {}
        for name, sc in self.scenarios.items():
            s = self._summary(sc)
            out[name] = {
                "residential_new_vehicles": s["residential"],
                "total_vehicle_hours": s["total_vh"],
                "total_co2_kg": s["total_co2"],
                "split": {rid: float(c) for rid, c in zip(self.ids, s["counts"])},
                "travel_time_min": {rid: float(x) for rid, x in zip(self.ids, s["route_t"])},
                "delay_all_new_drivers": self._delays(sc, s["route_t"], False),
                "delay_app_drivers": self._delays(sc, s["route_t"], True),
            }
        base, coord = out["selfish"], out["coordinated"]
        pct = lambda b, n: (b - n) / b * 100 if b else 0.0  # noqa: E731
        out["vs_selfish"] = {
            "vehicle_hours_saved": base["total_vehicle_hours"] - coord["total_vehicle_hours"],
            "vehicle_hours_saved_pct": pct(base["total_vehicle_hours"], coord["total_vehicle_hours"]),
            "co2_kg_saved": base["total_co2_kg"] - coord["total_co2_kg"],
            "co2_saved_pct": pct(base["total_co2_kg"], coord["total_co2_kg"]),
        }
        out["n_drivers"] = self.n_drivers
        out["n_app_drivers"] = sum(1 for d in self.scenarios["coordinated"]["drivers"] if d[2])
        return out

    def _route_rows(self, sc: dict) -> list[dict]:
        s = self._summary(sc)
        rows = []
        for r, rid in enumerate(self.ids):
            main = self.net.app_incidence[r]
            pieces = main if main.any() else self.net.incidence[r]
            narrow = _bottleneck_piece(self.net, np.flatnonzero(pieces))
            mix = self.net.route_mix_km(r)
            route = self.net.routes[r]
            rows.append({
                "id": rid, "name": route.get("summary") or f"Route {rid}",
                "road_type": max(mix, key=mix.get),
                "background_flow": float(self.background[narrow]),
                "new_vehicles": float(s["counts"][r]),
                "app_vehicles": float(sum(1 for d in sc["drivers"] if d[1] == r and d[2])),
                "flow": float(s["flows"][narrow]),
                "capacity_vph": float(self.net.capacity[narrow]),
                "volume_capacity_ratio": float(s["flows"][narrow] / self.net.capacity[narrow]),
                "free_flow_min": float(self.net.t0_min[self.net.incidence[r]].sum()),
                "travel_time_min": float(s["route_t"][r]),
                "length_km": float(sum(mix.values())),
                "school_zone": False, "cyclist_route": False,
                "penalty": float(self.net.penalty[pieces].max()),
                "cap_app_vph": (None if not np.isfinite(self.net.max_app[pieces]).any()
                                else float(self.net.max_app[pieces][np.isfinite(self.net.max_app[pieces])].min())),
                "rules": (["local streets"] if np.isfinite(self.net.max_app[pieces]).any() else []),
            })
        return rows

    def state(self) -> dict:
        return {
            "network": {"origin": {"name": self.origin_label}, "destination": {"name": self.destination_label},
                        "depart": f"{self.depart:%H:%M}", "kind": "trip"},
            "routes": self._route_rows(self.scenarios["coordinated"]),
            "selfish_routes": self._route_rows(self.scenarios["selfish"]),
            "metrics": self.metrics(),
        }

    def route_path(self, route_id: str) -> list:
        return self.net.routes[self.ids.index(route_id)]["path"]

    def maps_url(self, route_id: str) -> str:
        from routing.handoff import handoff_url_one_point
        r = self.ids.index(route_id)
        routes = self.net.routes
        return handoff_url_one_point(routes[r], routes[:r] + routes[r + 1:], config.TRIP_ACCESS_KM)


def dominant_class(net: TripNetwork, r: int) -> str:
    mix = net.route_mix_km(r)
    return max(mix, key=mix.get) if mix else CLASS_NAMES[0]
