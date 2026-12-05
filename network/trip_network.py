"""Road model for ANY trip (Option A), built from real OSRM routes.

OSRM returns each alternative route as many small road pieces ("segments")
between OpenStreetMap nodes, with length, free-flow time and speed. We:
  1. merge pieces shared by several routes (same OSM nodes = same road),
     so a busy shared road slows down every route that uses it;
  2. guess each piece's road type from its speed (config.TRIP_ROAD_CLASSES)
     and use typical capacity / rush-hour fullness for that type;
  3. simulate background traffic from the Phase 3 time-of-day shape:
        background = capacity x peak_vc x shape(time of day)
     where shape = 1.0 at the evening peak of a weekday.
All arrays are numpy, one entry per road piece (S) or per route (R).
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

import config
from sim.demand import expected_rate_vph

CLASS_NAMES = [c["name"] for c in config.TRIP_ROAD_CLASSES]
MAIN_CLASSES = {"highway", "arterial"}


def classify_speed(speed_kmh: float) -> int:
    """Index into config.TRIP_ROAD_CLASSES for a free-flow speed."""
    for i, c in enumerate(config.TRIP_ROAD_CLASSES):
        if speed_kmh >= c["min_speed_kmh"]:
            return i
    return len(config.TRIP_ROAD_CLASSES) - 1


@dataclass
class TripNetwork:
    routes: list                  # route dicts from OSRM (summary, path, ...)
    incidence: np.ndarray         # (R, S) True if route r uses piece s
    length_km: np.ndarray         # (S,)
    t0_min: np.ndarray            # (S,) free-flow minutes
    cls: np.ndarray               # (S,) class index
    capacity: np.ndarray          # (S,) cars/hour
    peak_vc: np.ndarray           # (S,)
    penalty: np.ndarray           # (S,) 1.0 on access streets
    max_app: np.ndarray           # (S,) inf when no limit
    offset_min: np.ndarray        # (S,) minutes from the start until a driver reaches it
    access: np.ndarray            # (S,) True = driver's own start/end street
    observed: list | None = None  # (S,) real-count fit per piece (Toronto counts) or None
    capacity_factor: float = 1.0  # road conditions (ESP32 sensor): wet/flooded/icy roads carry fewer cars.
                                  # Only the roads get slower; the number of cars that want to drive stays the same.

    @property
    def effective_capacity(self) -> np.ndarray:
        return self.capacity * self.capacity_factor

    @property
    def n_routes(self) -> int:
        return self.incidence.shape[0]

    @property
    def app_incidence(self) -> np.ndarray:
        """Where a group driver adds traffic: the route WITHOUT the access streets
        near the start and end (a group of similar trips starts from many
        different nearby streets, not all from one)."""
        return self.incidence & ~self.access

    def route_mix_km(self, r: int) -> dict:
        m = self.incidence[r]
        return {name: float(self.length_km[m & (self.cls == i)].sum())
                for i, name in enumerate(CLASS_NAMES)}

    def cut_through_mask(self) -> np.ndarray:
        """Local streets that are NOT the driver's own access streets."""
        local = np.array([CLASS_NAMES[c] == "local" for c in self.cls])
        return local & ~self.access


def build_trip_network(routes: list[dict]) -> TripNetwork:
    """routes: output of osrm_routes.fetch_routes(..., detailed=True)."""
    if not routes:
        raise ValueError("No routes")
    index: dict = {}
    length, t0, speed, offset, access = [], [], [], [], []
    given_cls, given_cap, cyclist = [], [], []
    members: list[list[int]] = []
    for r, route in enumerate(routes):
        segs = route.get("segments") or []
        if not segs:
            raise ValueError("Route has no road-piece details (OSRM annotations missing)")
        total_km = sum(s["distance_m"] for s in segs) / 1000
        cum_km = cum_min = 0.0
        ids = []
        for j, s in enumerate(segs):
            key = s["key"] if s["key"] is not None else ("r", r, j)
            key = tuple(key)
            km, minutes = s["distance_m"] / 1000, s["duration_s"] / 60
            near_end = cum_km <= config.TRIP_ACCESS_KM or total_km - cum_km - km <= config.TRIP_ACCESS_KM
            if key not in index:
                index[key] = len(length)
                length.append(km)
                t0.append(max(minutes, 1e-4))
                speed.append(s["speed_kmh"] if s["speed_kmh"] > 0 else (km / (minutes / 60) if minutes else 0))
                offset.append(cum_min)
                access.append(near_end)
                # real attributes when known (OSMnx), else guessed from speed
                given_cls.append(s.get("road_class"))
                given_cap.append(s.get("capacity_vph"))
                cyclist.append(bool(s.get("cyclist_route", False)))
            else:
                k = index[key]
                offset[k] = min(offset[k], cum_min)
                access[k] = access[k] or near_end
            ids.append(index[key])
            cum_km += km
            cum_min += minutes
        members.append(ids)

    S = len(length)
    inc = np.zeros((len(routes), S), dtype=bool)
    for r, ids in enumerate(members):
        inc[r, ids] = True
    cls = np.array([CLASS_NAMES.index(gc) if gc in CLASS_NAMES else classify_speed(v)
                    for gc, v in zip(given_cls, speed)], dtype=int)
    table = config.TRIP_ROAD_CLASSES
    access = np.array(access, dtype=bool)
    penalty = np.array([table[c]["penalty"] for c in cls], dtype=float)
    penalty *= np.where(cyclist, config.CYCLIST_ROUTE_RULE["penalty_factor"], 1.0)
    max_app = np.array([np.inf if table[c]["max_app_vph"] is None else table[c]["max_app_vph"]
                        for c in cls], dtype=float)
    penalty[access] = 1.0
    max_app[access] = np.inf
    # real traffic counts (prediction/toronto_counts.py): a route's fit covers its main pieces
    observed = [None] * S
    for r, ids in enumerate(members):
        o = routes[r].get("observed")
        if o:
            for k in ids:
                if observed[k] is None and not access[k]:
                    observed[k] = o
    return TripNetwork(
        routes=routes, incidence=inc,
        length_km=np.array(length), t0_min=np.array(t0), cls=cls,
        capacity=np.array([gcap if gcap else table[c]["capacity_vph"] for c, gcap in zip(cls, given_cap)],
                          dtype=float),
        peak_vc=np.array([table[c]["peak_vc"] for c in cls], dtype=float),
        penalty=penalty, max_app=max_app, offset_min=np.array(offset), access=access,
        observed=observed if any(observed) else None,
    )


# ------------------------------------------------------------- simulated traffic
_PEAK_REF = None


def _peak_ref() -> float:
    global _PEAK_REF
    if _PEAK_REF is None:
        day = pd.date_range(config.TRIP_REFERENCE_DAY["weekday"], periods=24 * 60, freq="1min")
        _PEAK_REF = float(expected_rate_vph(day, "A").max())
    return _PEAK_REF


def time_shape(times: pd.DatetimeIndex) -> np.ndarray:
    """Traffic level 0..1 by time of day (1.0 = weekday evening peak)."""
    return expected_rate_vph(times, "A") / _peak_ref()


def depart_timestamp(day: str, hhmm: str) -> pd.Timestamp:
    if day not in config.TRIP_REFERENCE_DAY:
        raise ValueError(f"day must be one of {list(config.TRIP_REFERENCE_DAY)}")
    return pd.Timestamp(f"{config.TRIP_REFERENCE_DAY[day]} {hhmm}")


def background_vph(net: TripNetwork, depart: pd.Timestamp, at_arrival: bool) -> np.ndarray:
    """Simulated background cars/hour on every piece, either at departure time
    (what you see NOW) or at the moment the driver reaches each piece."""
    offs = net.offset_min if at_arrival else np.zeros_like(net.offset_min)
    times = pd.DatetimeIndex(depart + pd.to_timedelta(offs, unit="min"))
    out = net.capacity * net.peak_vc * time_shape(times)
    if net.observed:
        out = out.copy()
        hours = np.asarray(times.hour + times.minute / 60.0, dtype=float)
        weekday = np.asarray(times.dayofweek) < 5
        for k, o in enumerate(net.observed):
            if o is not None and weekday[k]:          # counts are weekday counts
                out[k] = net.capacity[k] * observed_vc(o, hours[k:k + 1])[0]
    return out


def observed_vc(obs: dict, hours) -> np.ndarray:
    """How full (volume / capacity) a road is at these hours, from real counts."""
    from prediction.calibration import _model
    f = obs["fit_vc"]
    return np.clip(_model(np.asarray(hours, dtype=float), f["base_vph"], f["am_peak_vph"], f["am_peak_hour"],
                          f["am_width_h"], f["pm_peak_vph"], f["pm_peak_hour"], f["pm_width_h"]), 0.0, 1.5)


def has_observed(net: TripNetwork) -> list[bool]:
    """Per route: does it use real counts?"""
    return [bool(r.get("observed")) for r in net.routes]


@dataclass(frozen=True)
class Surge:
    route_index: int
    extra_vph: float
    start: pd.Timestamp
    duration_min: int


def surge_vph(net: TripNetwork, surge: Surge | None, depart: pd.Timestamp,
              at_arrival: bool) -> np.ndarray:
    """Extra cars/hour from a scheduled event on the main roads used ONLY by
    the chosen route (so the alternatives stay clear)."""
    out = np.zeros(net.incidence.shape[1])
    if surge is None:
        return out
    if not 0 <= surge.route_index < net.n_routes:
        raise ValueError("surge route_index out of range")
    only_this = net.incidence[surge.route_index] & (net.incidence.sum(axis=0) == 1)
    main = np.array([CLASS_NAMES[c] in MAIN_CLASSES for c in net.cls])
    target = only_this & main if (only_this & main).any() else only_this
    offs = net.offset_min if at_arrival else np.zeros_like(net.offset_min)
    t = depart + pd.to_timedelta(offs, unit="min")
    end = surge.start + pd.Timedelta(minutes=surge.duration_min)
    active = np.asarray((t >= surge.start) & (t < end))
    out[target & active] = surge.extra_vph
    return out


# ------------------------------------------------------------- travel time + CO2
def piece_times(net: TripNetwork, flow_vph: np.ndarray) -> np.ndarray:
    """BPR minutes on each piece."""
    return net.t0_min * (1 + config.BPR_ALPHA * (np.maximum(flow_vph, 0) / net.effective_capacity) ** config.BPR_BETA)


def route_times(net: TripNetwork, flow_vph: np.ndarray) -> np.ndarray:
    return net.incidence.astype(float) @ piece_times(net, flow_vph)


def co2_g_per_km(speed_kmh: np.ndarray) -> np.ndarray:
    xs, ys = zip(*config.CO2_G_PER_KM_BY_SPEED)
    return np.interp(speed_kmh, xs, ys)


def piece_co2_kg_per_hour(net: TripNetwork, flow_vph: np.ndarray) -> np.ndarray:
    t = piece_times(net, flow_vph)
    speed = net.length_km / (t / 60)
    return flow_vph * net.length_km * co2_g_per_km(speed) / 1000


# ------------------------------------------------------------- route-level view
# The Phase 3 forecaster and surge experiment work on whole routes (one
# bottleneck each). This turns a real trip into that form so the same code runs.
_TO_ROUTE_TYPE = {"highway": "highway", "arterial": "arterial",
                  "collector": "arterial", "local": "residential"}


def _bottleneck_piece(net: TripNetwork, idx: np.ndarray) -> int:
    """The narrowest piece; if many pieces are equally narrow (e.g. a long
    highway), the one in the middle of that stretch (by arrival time)."""
    cap = net.capacity[idx]
    tied = idx[cap == cap.min()]
    order = tied[np.argsort(net.offset_min[tied])]
    return int(order[len(order) // 2])


def route_level_view(net: TripNetwork):
    """Return (Network, offsets_min, demand_cfg) for the trip.

    Each route becomes one road: free-flow time = whole route, capacity = its
    narrowest main piece, bottleneck reached after the minutes it takes to get
    to that piece. Synthetic demand per route = the Phase 3 shape (route A of
    config.DEMAND) scaled to that bottleneck's capacity and rush-hour fullness.
    """
    import copy

    from network.model import Network, Route
    ids = [str(i + 1) for i in range(net.n_routes)]
    peak_a = _peak_ref()
    shape_a = config.DEMAND["routes"]["A"]
    routes, offsets, demand_routes, scales = [], {}, {}, {}
    for r, rid in enumerate(ids):
        pieces = net.app_incidence[r] if net.app_incidence[r].any() else net.incidence[r]
        idx = np.flatnonzero(pieces)
        narrow = _bottleneck_piece(net, idx)
        mix = {name: float(net.length_km[pieces & (net.cls == i)].sum()) for i, name in enumerate(CLASS_NAMES)}
        dominant = max(mix, key=mix.get)
        path = net.routes[r].get("path") or [[0.0, 0.0]]
        mid = path[len(path) // 2]
        cap = float(net.capacity[narrow])
        routes.append(Route(
            id=rid, name=net.routes[r].get("summary") or f"Route {rid}",
            road_type=_TO_ROUTE_TYPE[dominant],
            length_km=float(net.length_km[net.incidence[r]].sum()),
            free_flow_min=float(net.t0_min[net.incidence[r]].sum()),
            capacity_vph=cap, background_flow=cap * float(net.peak_vc[narrow]),
            waypoint={"lat": float(mid[0]), "lng": float(mid[1])},
        ))
        step = config.STEP_MIN
        offsets[rid] = max(step, int(round(float(net.offset_min[narrow]) / step)) * step)
        k = cap * float(net.peak_vc[narrow]) / peak_a
        scales[rid] = k
        demand_routes[rid] = {key: shape_a[key] * k for key in ("base_vph", "am_peak_vph", "pm_peak_vph")}
        obs = net.routes[r].get("observed")
        if obs:   # real counts: this route's own rush-hour sizes and times, in cars/hour
            f = obs["fit_vc"]
            demand_routes[rid] = {"base_vph": f["base_vph"] * cap, "am_peak_vph": f["am_peak_vph"] * cap,
                                  "pm_peak_vph": f["pm_peak_vph"] * cap,
                                  "am_peak_hour": f["am_peak_hour"], "am_width_h": f["am_width_h"],
                                  "pm_peak_hour": f["pm_peak_hour"], "pm_width_h": f["pm_width_h"]}
    o = net.routes[0].get("path", [[0, 0]])[0]
    d = net.routes[0].get("path", [[0, 0]])[-1]
    network = Network(origin={"name": "Start", "lat": o[0], "lng": o[1]},
                      destination={"name": "End", "lat": d[0], "lng": d[1]}, routes=tuple(routes))
    demand = copy.deepcopy(config.DEMAND)
    demand["routes"] = demand_routes
    main_ids = [rt.id for rt in routes if rt.road_type != "residential"] or ids
    weights = {rid: 0.0 for rid in ids}
    weights[main_ids[0]] = 0.6 if len(main_ids) > 1 else 1.0
    for rid in main_ids[1:]:
        weights[rid] = 0.4 / (len(main_ids) - 1)
    demand["event_route_weights"] = weights
    lo, hi = config.DEMAND["event_vehicles"]
    demand["event_vehicles"] = (lo * scales[main_ids[0]], hi * scales[main_ids[0]])
    return network, offsets, demand
