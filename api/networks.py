"""Which road network the Dashboard and Prediction pages work on.

  practice : the hand-made Mississauga -> Union network (Phases 2 and 3)
  trip     : the last trip planned on the map page (real routes, simulated traffic)
"""
from __future__ import annotations

import threading

import config
from api.prediction_service import PredictionService
from network.suitability import clock
from network.trip_network import depart_timestamp, route_level_view
from sim.engine import Simulation
from sim.trip_engine import TripSimulation

NETWORKS = ("practice", "trip")
WEEKDAY_TEST_DAY, WEEKEND_TEST_DAY = 23, 26       # Wed / Sat of the test week


class NoTripError(LookupError):
    pass


class Networks:
    def __init__(self, trips):
        self.trips = trips                         # TripService (knows the current trip)
        self.practice_sim = Simulation(when=clock(config.PRACTICE_CLOCK["day"], config.PRACTICE_CLOCK["time"]))
        self.practice_prediction = PredictionService()
        self._lock = threading.Lock()
        self._trip_sim_key = None
        self._trip_sim = None
        self._trip_pred_key = None
        self._trip_pred = None

    def _current(self) -> dict:
        cur = self.trips.current
        if cur is None:
            raise NoTripError("No trip yet: plan a trip on the map page first (Any trip).")
        return cur

    def sim(self, network: str):
        if network == "practice":
            return self.practice_sim
        if network != "trip":
            raise ValueError(f"network must be one of {NETWORKS}")
        cur = self._current()
        key = (cur["key"], cur["day"], cur["depart"])
        with self._lock:
            if key != self._trip_sim_key:
                self._trip_sim = TripSimulation(cur["net"], depart_timestamp(cur["day"], cur["depart"]),
                                                cur["origin"], cur["destination"])
                self._trip_sim_key = key
            return self._trip_sim

    def prediction(self, network: str) -> PredictionService:
        if network == "practice":
            return self.practice_prediction
        if network != "trip":
            raise ValueError(f"network must be one of {NETWORKS}")
        cur = self._current()
        with self._lock:
            if cur["key"] != self._trip_pred_key:
                rnet, offsets, demand = route_level_view(cur["net"])
                self._trip_pred = PredictionService(rnet, offsets, demand, self._trip_defaults(rnet, cur))
                self._trip_pred_key = cur["key"]
            else:
                self._trip_pred.defaults.update(self._time_defaults(cur))
            return self._trip_pred

    @staticmethod
    def _time_defaults(cur: dict) -> dict:
        h, m = map(int, cur["depart"].split(":"))
        start = min(max(h * 60 + m + 10, 7 * 60), 20 * 60)
        return {"surge_start": f"{start // 60:02d}:{start % 60:02d}",
                "day_offset": WEEKDAY_TEST_DAY if cur["day"] == "weekday" else WEEKEND_TEST_DAY}

    def _trip_defaults(self, rnet, cur) -> dict:
        main = [r for r in rnet.routes if r.road_type != "residential"] or list(rnet.routes)
        fastest = min(main, key=lambda r: r.free_flow_min)
        dur = config.EXPERIMENT["surge"]["duration_min"]
        out = {
            "surge_route": fastest.id,
            "surge_vehicles": int(round(0.4 * fastest.capacity_vph * dur / 60 / 50) * 50),
            "surge_duration_min": dur,
            "app_drivers_per_step": max(5, int(round(0.15 * fastest.capacity_vph / 12))),
        }
        out.update(self._time_defaults(cur))
        return out

    def info(self) -> dict:
        practice = {
            "label": f"{config.TOY_NETWORK['origin']['name']} → {config.TOY_NETWORK['destination']['name']}",
            "routes": self.practice_prediction.routes(),
            "defaults": self.practice_prediction.defaults,
            "batch_default": 900,
        }
        cur = self.trips.current
        trip = None
        if cur is not None:
            pred = self.prediction("trip")
            main = [r for r in pred.network.routes if r.road_type != "residential"] or list(pred.network.routes)
            fastest_cap = min(main, key=lambda r: r.free_flow_min).capacity_vph
            trip = {
                "label": f"{cur['origin']} → {cur['destination']}",
                "day": cur["day"], "depart": cur["depart"],
                "routes": pred.routes(), "defaults": pred.defaults,
                "batch_default": int(max(100, round(0.4 * fastest_cap / 100) * 100)),
            }
        return {"practice": practice, "trip": trip}
