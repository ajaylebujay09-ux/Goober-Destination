"""Phase 3 logic for the web page: forecast data and the experiment, as JSON.

The synthetic demand and the trained forecaster are built once (first use)
and kept in memory; that takes about a second.
"""
from __future__ import annotations

import copy
import threading

import pandas as pd

import config
from network.model import load_network
from prediction.evaluate import mae_table, predictions, train_end_of
from prediction.features import target_times
from prediction.model import Forecaster
from sim import experiment as E
from sim.demand import generate_demand

TEST_DAYS = range(7 * config.FORECAST_TRAIN_WEEKS, 7 * config.DEMAND["weeks"])
PER_HOUR = 60 / config.STEP_MIN


class PredictionService:
    """Forecast + experiment for one road network.

    Default = the practice network (config). For a real trip, pass the
    route-level view from network.trip_network.route_level_view().
    """

    def __init__(self, network=None, offsets_min: dict | None = None,
                 demand_cfg: dict | None = None, defaults: dict | None = None):
        self._lock = threading.Lock()
        self._demand = None
        self._fc = None
        self._mae = None
        self.network = network or load_network()
        self.offsets_min = offsets_min or config.BOTTLENECK_OFFSET_MIN
        self.demand_cfg = demand_cfg
        self.defaults = defaults or {
            "surge_route": config.EXPERIMENT["surge"]["route"],
            "surge_start": config.EXPERIMENT["surge"]["start"],
            "surge_vehicles": config.EXPERIMENT["surge"]["vehicles"],
            "surge_duration_min": config.EXPERIMENT["surge"]["duration_min"],
            "app_drivers_per_step": config.EXPERIMENT["app_drivers_per_step"],
            "day_offset": config.EXPERIMENT["day_offset"],
        }

    def routes(self) -> list[dict]:
        return [{"id": r.id, "name": r.name, "road_type": r.road_type} for r in self.network.routes]

    def _ready(self):
        with self._lock:
            if self._fc is None:
                self._demand = generate_demand(self.demand_cfg)
                self._fc = Forecaster().fit(self._demand, train_end_of(self._demand))
        return self._demand, self._fc

    # ---------------------------------------------------------------- forecast
    def test_days(self) -> list[dict]:
        df, _ = self._ready()
        start = df.index[0].normalize()
        out = []
        for d in TEST_DAYS:
            day = start + pd.Timedelta(days=d)
            n_events = sum(1 for e in df.attrs["events"] if e.start.normalize() == day)
            out.append({"day_offset": d, "label": f"{day:%a %d %b}", "events": n_events})
        return out

    def metrics(self) -> dict:
        df, fc = self._ready()
        if self._mae is None:
            self._mae = mae_table(df, fc, train_end_of(df))
        avg = self._mae.groupby(["method", "horizon_min"])[["mae_all", "mae_events"]].mean() * PER_HOUR
        return {
            "horizons": list(fc.horizons),
            "methods": {m: {str(h): {"mae_all": float(avg.loc[(m, h), "mae_all"]),
                                     "mae_events": float(avg.loc[(m, h), "mae_events"])}
                            for h in fc.horizons}
                        for m in avg.index.get_level_values(0).unique()},
        }

    def series(self, route: str, horizon: int, day_offset: int) -> dict:
        df, fc = self._ready()
        if route not in fc.route_codes:
            raise ValueError(f"Unknown route {route!r}")
        if horizon not in fc.horizons:
            raise ValueError(f"horizon must be one of {list(fc.horizons)}")
        if day_offset not in TEST_DAYS:
            raise ValueError(f"day_offset must be a test-week day ({TEST_DAYS.start}-{TEST_DAYS.stop - 1})")
        day = df.index[0].normalize() + pd.Timedelta(days=day_offset)
        p = predictions(df, fc, route, horizon, train_end_of(df))
        p.index = target_times(p.index, horizon)
        p = p.loc[day + pd.Timedelta(hours=5): day + pd.Timedelta(hours=23)]
        events = [{"start": f"{e.start:%H:%M}",
                   "end": f"{e.start + pd.Timedelta(minutes=e.duration_min):%H:%M}",
                   "vehicles": round(e.vehicles)}
                  for e in df.attrs["events"] if e.route == route and e.start.normalize() == day]
        col = lambda c: [round(float(v) * PER_HOUR, 1) for v in p[c]]  # noqa: E731
        return {
            "day": f"{day:%A %d %b}", "route": route, "horizon_min": horizon,
            "times": [f"{t:%H:%M}" for t in p.index],
            "actual": col("actual"), "model": col("model"),
            "slot_average": col("slot_average"), "last_week": col("last_week"),
            "events": events,
        }

    # ---------------------------------------------------------------- experiment
    def experiment(self, day_offset: int, surge_route: str, surge_start: str,
                   surge_vehicles: float, surge_duration_min: int,
                   epsilon: float, app_drivers_per_step: int) -> dict:
        _, fc = self._ready()
        if day_offset not in TEST_DAYS:
            raise ValueError(f"day_offset must be a test-week day ({TEST_DAYS.start}-{TEST_DAYS.stop - 1})")
        start = pd.Timedelta(surge_start + ":00")
        if not pd.Timedelta(hours=7) <= start <= pd.Timedelta(hours=20):
            raise ValueError("surge_start must be between 07:00 and 20:00")
        if start % pd.Timedelta(minutes=config.STEP_MIN):
            raise ValueError(f"surge_start must be on a {config.STEP_MIN}-minute step")
        cfg = copy.deepcopy(config.EXPERIMENT)
        cfg.update(day_offset=day_offset, epsilon=epsilon, app_drivers_per_step=app_drivers_per_step)
        cfg["surge"] = {"route": surge_route, "start": surge_start,
                        "duration_min": surge_duration_min, "vehicles": surge_vehicles}
        hhmm = lambda td: f"{int(td.total_seconds() // 3600):02d}:{int(td.total_seconds() % 3600 // 60):02d}"  # noqa: E731
        cfg["window"] = (hhmm(start - pd.Timedelta(hours=1)), hhmm(start + pd.Timedelta(hours=2)))

        if surge_route not in {r.id for r in self.network.routes}:
            raise ValueError(f"Unknown route {surge_route!r}")
        df, surge, day = E.experiment_demand(cfg, self.demand_cfg)
        results = E.run(df, fc, day, cfg, self.network, self.offsets_min)
        free = self.network.route(surge_route).free_flow_min
        table = E.summary_table(results)

        def share_on(mode):
            trips = results[mode]["trips"]
            return trips.groupby("depart")["route"].apply(lambda s: (s == surge_route).mean())

        out_modes = {}
        for m in E.MODES:
            rt = results[m]["route_times"][surge_route]
            share = share_on(m)
            summary = {k: float(v) for k, v in table.loc[m].items()}
            summary["surge_route_peak_min"] = float(rt.max())
            summary["surge_route_jammed_min"] = float((rt > E.JAM_FACTOR * free).sum() * config.STEP_MIN)
            out_modes[m] = {
                "summary": summary,
                "route_time": {"times": [f"{t:%H:%M}" for t in rt.index],
                               "values": [round(float(v), 2) for v in rt]},
                "share": {"times": [f"{t:%H:%M}" for t in share.index],
                          "values": [round(float(v) * 100, 1) for v in share]},
            }
        jam = E.first_time(results["reactive"]["route_times"][surge_route],
                           lambda s: s > E.JAM_FACTOR * free)
        pre = share_on("predictive")
        normal = pre[pre.index < surge.start - pd.Timedelta(minutes=30)].mean()
        divert = E.first_time(pre, lambda s: s < normal - 0.25)
        return {
            "day": f"{day:%A %d %b}",
            "surge": {"route": surge_route, "start": f"{surge.start:%H:%M}",
                      "end": f"{surge.start + pd.Timedelta(minutes=surge.duration_min):%H:%M}",
                      "vehicles": surge.vehicles},
            "jam_threshold_min": E.JAM_FACTOR * free,
            "jam_at": f"{jam:%H:%M}" if jam is not None else None,
            "predictive_diverts_at": f"{divert:%H:%M}" if divert is not None else None,
            "modes": out_modes,
        }
