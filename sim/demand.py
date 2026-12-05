"""Synthetic background demand: vehicles entering each route per 5-min step.

Shape = all-day base level + morning and evening rush (weekdays) or a midday
bump (weekends), times random noise, plus scheduled "event surges".
All numbers come from config.DEMAND, so they can later be calibrated with
real City of Toronto turning-movement counts.

Output: a pandas DataFrame indexed by time with
  <route>         vehicles entering that route in the 5-min step
  event_<route>   1 while a scheduled event surge is adding traffic, else 0
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

import config


@dataclass(frozen=True)
class Event:
    route: str
    start: pd.Timestamp
    duration_min: int
    vehicles: float


def _gauss(hours: np.ndarray, centre: float, width: float) -> np.ndarray:
    return np.exp(-0.5 * ((hours - centre) / width) ** 2)


def _day_level(hours: np.ndarray, night_factor: float) -> np.ndarray:
    """1.0 during the day, night_factor at night, linear ramps 05-06 and 22-23."""
    level = np.ones_like(hours)
    level = np.where(hours < 5, night_factor, level)
    level = np.where((hours >= 5) & (hours < 6), night_factor + (1 - night_factor) * (hours - 5), level)
    level = np.where((hours >= 22) & (hours < 23), 1 - (1 - night_factor) * (hours - 22), level)
    level = np.where(hours >= 23, night_factor, level)
    return level


def expected_rate_vph(times: pd.DatetimeIndex, route: str, cfg: dict | None = None) -> np.ndarray:
    """Noise-free demand shape in vehicles/hour (no events)."""
    cfg = cfg or config.DEMAND
    r = cfg["routes"][route]
    hours = np.asarray(times.hour + times.minute / 60.0, dtype=float)
    weekend = np.asarray(times.dayofweek) >= 5
    base = r["base_vph"] * _day_level(hours, cfg["night_factor"])
    weekday_rate = (base
                    + r["am_peak_vph"] * _gauss(hours, cfg["am_peak_hour"], cfg["am_width_h"])
                    + r["pm_peak_vph"] * _gauss(hours, cfg["pm_peak_hour"], cfg["pm_width_h"]))
    weekend_peak = (r["am_peak_vph"] + r["pm_peak_vph"]) / 2 * cfg["weekend_peak_share"]
    weekend_rate = (base * cfg["weekend_factor"]
                    + weekend_peak * _gauss(hours, cfg["weekend_peak_hour"], cfg["weekend_width_h"]))
    return np.where(weekend, weekend_rate, weekday_rate)


def random_events(times: pd.DatetimeIndex, rng: np.random.Generator,
                  cfg: dict | None = None) -> list[Event]:
    cfg = cfg or config.DEMAND
    routes = list(cfg["event_route_weights"])
    weights = np.array([cfg["event_route_weights"][r] for r in routes], dtype=float)
    weights /= weights.sum()
    n_days = (times[-1].normalize() - times[0].normalize()).days + 1
    n_events = int(round(cfg["events_per_week"] * n_days / 7))
    lo_h, hi_h = cfg["event_start_hours"]
    events = []
    for _ in range(n_events):
        day = times[0].normalize() + pd.Timedelta(days=int(rng.integers(0, n_days)))
        minute = int(rng.integers(lo_h * 60, hi_h * 60) // config.STEP_MIN * config.STEP_MIN)
        dur = int(rng.integers(cfg["event_duration_min"][0] // config.STEP_MIN,
                               cfg["event_duration_min"][1] // config.STEP_MIN + 1)) * config.STEP_MIN
        events.append(Event(
            route=str(rng.choice(routes, p=weights)),
            start=day + pd.Timedelta(minutes=minute),
            duration_min=dur,
            vehicles=float(rng.uniform(*cfg["event_vehicles"])),
        ))
    return sorted(events, key=lambda e: e.start)


def add_event(df: pd.DataFrame, event: Event) -> pd.DataFrame:
    """Return a copy of df with the event's extra vehicles and flag added."""
    out = df.copy()
    end = event.start + pd.Timedelta(minutes=event.duration_min)
    mask = (out.index >= event.start) & (out.index < end)
    n_steps = int(mask.sum())
    if n_steps:
        out.loc[mask, event.route] += event.vehicles / n_steps
        out.loc[mask, f"event_{event.route}"] = 1
    out.attrs["events"] = list(df.attrs.get("events", [])) + [event]
    return out


def generate_demand(cfg: dict | None = None, seed: int | None = None,
                    with_events: bool = True) -> pd.DataFrame:
    cfg = cfg or config.DEMAND
    rng = np.random.default_rng(cfg["seed"] if seed is None else seed)
    start = pd.Timestamp(cfg["start"])
    times = pd.date_range(start, start + pd.Timedelta(weeks=cfg["weeks"]),
                          freq=f"{config.STEP_MIN}min", inclusive="left", name="time")
    steps_per_hour = 60 / config.STEP_MIN
    df = pd.DataFrame(index=times)
    for route in cfg["routes"]:
        mean = expected_rate_vph(times, route, cfg) / steps_per_hour
        noise = rng.normal(1.0, cfg["noise_sd"], size=len(times))
        df[route] = np.clip(mean * noise, 0, None)
    for route in cfg["routes"]:
        df[f"event_{route}"] = 0
    df.attrs["events"] = []
    if with_events:
        for ev in random_events(times, rng, cfg):
            df = add_event(df, ev)
    return df


def routes_in(df: pd.DataFrame) -> list[str]:
    return [c for c in df.columns if not c.startswith("event_")]


if __name__ == "__main__":
    d = generate_demand()
    print(d.describe().round(1))
    print(f"{len(d.attrs['events'])} events, e.g. {d.attrs['events'][:3]}")
