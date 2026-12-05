"""Run the same stream of drivers through three strategies side by side.

  coordinated : app users follow OUR router, others drive selfishly
  selfish     : everybody takes their own fastest route (Google/Waze world)
  naive       : app users alternate fastest / 2nd-best, others selfish

Every driver request is applied to all three, so /state can always compare
"what we did" with "what would have happened".
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import config
from network.model import FlowState, Network, load_network, summarize
from network.suitability import MAIN_ROAD_TYPES, clock
from routing.assign import Decision, choose_coordinated, choose_naive, choose_selfish

STRATEGIES = ("coordinated", "selfish", "naive")


def is_app_user(index: int, adoption: float) -> bool:
    """Deterministic adoption: exactly round(adoption * n) of n drivers use the app,
    spread evenly (no random numbers, so results are repeatable)."""
    if not 0.0 <= adoption <= 1.0:
        raise ValueError("adoption must be between 0 and 1")
    return math.floor((index + 1) * adoption + 1e-9) > math.floor(index * adoption + 1e-9)


@dataclass
class DriverRecord:
    driver_id: str
    route_id: str
    uses_app: bool
    decision: Decision


@dataclass
class Scenario:
    state: FlowState
    drivers: list = field(default_factory=list)


def delay_stats(scenario: Scenario, app_only: bool = False) -> dict:
    """Each driver's delay vs the fastest MAIN-ROAD route, at the FINAL flows.

    Main roads = road types with no app cap (highway, arterial). Residential
    streets are excluded on purpose: we never promise drivers a cut-through.
    """
    state = scenario.state
    final_times = {r.id: state.time(r.id) for r in state.network.routes}
    main = [final_times[r.id] for r in state.network.routes if r.road_type in MAIN_ROAD_TYPES]
    fastest = min(main or final_times.values())
    delays = [final_times[d.route_id] - fastest for d in scenario.drivers
              if d.uses_app or not app_only]
    if not delays:
        return {"count": 0, "avg_delay_min": 0.0, "max_delay_min": 0.0, "max_delay_pct": 0.0}
    return {
        "count": len(delays),
        "avg_delay_min": sum(delays) / len(delays),
        "max_delay_min": max(delays),
        "max_delay_pct": max(delays) / fastest * 100.0,
    }


class Simulation:
    def __init__(self, network: Network | None = None, when=None, rules_on: bool = True):
        self.network = network or load_network()
        self.when = when                 # clock for school-zone hours (None = no time rules)
        self.rules_on = rules_on         # False = our router ignores road suitability
        self.reset()

    def reset(self) -> None:
        self.scenarios = {s: Scenario(FlowState(self.network, when=self.when, rules_on=self.rules_on))
                          for s in STRATEGIES}
        self.n_drivers = 0

    def set_clock(self, day: str, hhmm: str) -> None:
        """Change the time of day (school-zone rules) and start again."""
        self.when = clock(day, hhmm)
        self.reset()

    def add_driver(self, driver_id: str, epsilon: float = config.EPSILON_DEFAULT,
                   uses_app: bool = True) -> Decision:
        """Apply one driver to all strategies. Returns OUR decision for this driver."""
        if not 0.0 <= epsilon <= config.EPSILON_MAX:
            raise ValueError(f"epsilon must be between 0 and {config.EPSILON_MAX}")
        v = config.VEHICLES_PER_REQUEST
        decisions = {}
        for name, sc in self.scenarios.items():
            if name == "coordinated" and uses_app:
                d = choose_coordinated(sc.state, epsilon, v)
            elif name == "naive" and uses_app:
                app_index = sum(1 for x in sc.drivers if x.uses_app)   # alternate among APP drivers
                d = choose_naive(sc.state, app_index, v)
            else:
                d = choose_selfish(sc.state, v)
            by_app = uses_app and name != "selfish"
            sc.state.add(d.route_id, v, by_app=by_app)
            sc.drivers.append(DriverRecord(driver_id, d.route_id, by_app, d))
            decisions[name] = d
        self.n_drivers += 1
        return decisions["coordinated"]

    def run_batch(self, n_drivers: int, epsilon: float, adoption: float, repair: bool = False) -> dict:
        start = self.n_drivers
        for i in range(n_drivers):
            self.add_driver(f"sim-{start + i}", epsilon, uses_app=is_app_user(i, adoption))
        if repair:
            self.repair_fairness(epsilon)
        return self.metrics()

    def repair_fairness(self, epsilon: float, rounds: int = 5) -> int:
        """Final check before departure: move app drivers whose route ended up
        more than epsilon slower than the fastest main road to the fastest
        allowed route. Returns how many drivers moved."""
        from routing.assign import app_cap_ok
        sc = self.scenarios["coordinated"]
        st = sc.state
        v = config.VEHICLES_PER_REQUEST
        main = [r.id for r in self.network.routes if r.road_type in MAIN_ROAD_TYPES]
        moved = 0
        for _ in range(rounds):
            changed = False
            for d in sc.drivers:
                if not d.uses_app:
                    continue
                times = {r.id: st.time(r.id) for r in self.network.routes}
                fastest = min(times[m] for m in main) if main else min(times.values())
                if times[d.route_id] <= (1 + epsilon) * fastest + 1e-9:
                    continue
                for alt in sorted(times, key=times.get):
                    if alt == d.route_id:
                        break
                    if app_cap_ok(st, alt, v):
                        st.add(d.route_id, -v, by_app=True)
                        st.add(alt, v, by_app=True)
                        d.route_id = alt
                        moved += 1
                        changed = True
                        break
            if not changed:
                break
        return moved

    def metrics(self) -> dict:
        out = {}
        for name, sc in self.scenarios.items():
            summary = summarize(sc.state)
            out[name] = {
                "residential_new_vehicles": sum(
                    r["new_vehicles"] for r in summary["routes"]
                    if r["road_type"] not in MAIN_ROAD_TYPES),
                "total_vehicle_hours": summary["total_vehicle_hours"],
                "total_co2_kg": summary["total_co2_kg"],
                "split": {r["id"]: r["new_vehicles"] for r in summary["routes"]},
                "travel_time_min": {r["id"]: r["travel_time_min"] for r in summary["routes"]},
                "delay_all_new_drivers": delay_stats(sc),
                "delay_app_drivers": delay_stats(sc, app_only=True),
            }
        base = out["selfish"]
        coord = out["coordinated"]
        out["vs_selfish"] = {
            "vehicle_hours_saved": base["total_vehicle_hours"] - coord["total_vehicle_hours"],
            "vehicle_hours_saved_pct": _pct(base["total_vehicle_hours"], coord["total_vehicle_hours"]),
            "co2_kg_saved": base["total_co2_kg"] - coord["total_co2_kg"],
            "co2_saved_pct": _pct(base["total_co2_kg"], coord["total_co2_kg"]),
        }
        out["n_drivers"] = self.n_drivers
        out["n_app_drivers"] = sum(d.uses_app for d in self.scenarios["coordinated"].drivers)
        return out

    def state(self) -> dict:
        return {
            "network": {"origin": self.network.origin, "destination": self.network.destination,
                        "clock": {"day": "weekend" if self.when is not None and self.when.dayofweek >= 5
                                  else "weekday",
                                  "time": f"{self.when:%H:%M}"} if self.when is not None else None},
            "routes": summarize(self.scenarios["coordinated"].state)["routes"],
            "selfish_routes": summarize(self.scenarios["selfish"].state)["routes"],
            "metrics": self.metrics(),
        }


def _pct(base: float, new: float) -> float:
    return (base - new) / base * 100.0 if base else 0.0
