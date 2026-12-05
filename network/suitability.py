"""Road suitability (Phase 4): how welcome extra through-traffic is on a road.

A road (route or road piece) has:
  road_type      "highway" | "arterial" | "residential" | ...
  school_zone    bool  - rule active only in config.SCHOOL_ZONE_RULE["windows"]
  cyclist_route  bool  - signed cycling route
The result is used by OUR router in two ways:
  penalty : multiplies the road's marginal cost (soft: "avoid if you can")
  cap     : the most extra cars/hour we may send there (hard: never more)
Penalties of all rules that apply are multiplied; the lowest cap wins.
"""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

import config

MAIN_ROAD_TYPES = ("highway", "arterial")


@dataclass(frozen=True)
class Suitability:
    penalty: float
    cap: float | None          # cars/hour of extra (app) traffic; None = no cap
    reasons: tuple             # e.g. ("residential", "school zone (school hours)")


def school_zone_active(when: pd.Timestamp | None, rule: dict | None = None) -> bool:
    """True if `when` falls in a school-zone window (weekdays only by default)."""
    rule = rule or config.SCHOOL_ZONE_RULE
    if when is None:
        return False
    if rule.get("weekdays_only", True) and when.dayofweek >= 5:
        return False
    minute = when.hour * 60 + when.minute
    for start, end in rule["windows"]:
        h0, m0 = map(int, start.split(":"))
        h1, m1 = map(int, end.split(":"))
        if h0 * 60 + m0 <= minute < h1 * 60 + m1:
            return True
    return False


def suitability(road_type: str, school_zone: bool = False, cyclist_route: bool = False,
                when: pd.Timestamp | None = None) -> Suitability:
    rules = []
    base = config.ROAD_TYPE_RULES.get(road_type, {"penalty_factor": 1.0, "max_app_vehicles": None})
    if road_type not in MAIN_ROAD_TYPES:
        rules.append((road_type, base))
    else:
        rules.append((None, base))
    if school_zone and school_zone_active(when):
        rules.append(("school zone (school hours)", config.SCHOOL_ZONE_RULE))
    if cyclist_route:
        rules.append(("cycling route", config.CYCLIST_ROUTE_RULE))
    penalty, cap, reasons = 1.0, None, []
    for name, rule in rules:
        penalty *= rule.get("penalty_factor", 1.0)
        c = rule.get("max_app_vehicles")
        if c is not None:
            cap = c if cap is None else min(cap, c)
        if name:
            reasons.append(name)
    return Suitability(penalty, cap, tuple(reasons))


def for_route(route, when: pd.Timestamp | None = None) -> Suitability:
    return suitability(route.road_type, getattr(route, "school_zone", False),
                       getattr(route, "cyclist_route", False), when)


def clock(day: str, hhmm: str) -> pd.Timestamp:
    """A timestamp for 'weekday'/'weekend' at HH:MM (reference dates in config)."""
    if day not in config.TRIP_REFERENCE_DAY:
        raise ValueError(f"day must be one of {list(config.TRIP_REFERENCE_DAY)}")
    return pd.Timestamp(f"{config.TRIP_REFERENCE_DAY[day]} {hhmm}")
