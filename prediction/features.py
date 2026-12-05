"""Feature table for forecasting a route's inflow `horizon` minutes ahead.

One row per "now" time t. The target is the inflow at t + horizon.
Features use only information available at time t:
  - time of day / day of week of the TARGET time (calendar is known)
  - the last FORECAST_LAGS observed inflows (t, t-5min, ...)
  - the scheduled event flag at t and at the target time (events are announced)
  - the inflow at the same target slot one week earlier
"""
from __future__ import annotations

import numpy as np
import pandas as pd

import config

STEPS_PER_WEEK = 7 * 24 * 60 // config.STEP_MIN


def horizon_steps(horizon_min: int) -> int:
    if horizon_min % config.STEP_MIN:
        raise ValueError(f"horizon must be a multiple of {config.STEP_MIN} minutes")
    return horizon_min // config.STEP_MIN


def build_features(df: pd.DataFrame, route: str, horizon_min: int,
                   n_lags: int = config.FORECAST_LAGS,
                   require_target: bool = True) -> tuple[pd.DataFrame, pd.Series]:
    """Return (X, y) indexed by the time the forecast is made.

    Rows with missing history are dropped. With require_target=True (training,
    evaluation) rows whose target is not in df are dropped too.
    The event flag columns are the event SCHEDULE (known in advance)."""
    h = horizon_steps(horizon_min)
    y_now = df[route]
    target_time = df.index + pd.Timedelta(minutes=horizon_min)
    minute_of_day = np.asarray(target_time.hour * 60 + target_time.minute, dtype=float)
    X = pd.DataFrame(index=df.index)
    X["tod_min"] = minute_of_day
    X["tod_sin"] = np.sin(2 * np.pi * minute_of_day / 1440)
    X["tod_cos"] = np.cos(2 * np.pi * minute_of_day / 1440)
    X["dow"] = np.asarray(target_time.dayofweek)
    X["weekend"] = (X["dow"] >= 5).astype(int)
    for k in range(n_lags):
        X[f"lag_{k}"] = y_now.shift(k)
    X["event_now"] = df[f"event_{route}"]
    X["event_target"] = df[f"event_{route}"].shift(-h)
    X["last_week_target"] = y_now.shift(STEPS_PER_WEEK - h)
    y = y_now.shift(-h).rename("target")
    ok = X.drop(columns="event_target").notna().all(axis=1)
    X["event_target"] = X["event_target"].fillna(0)
    if require_target:
        ok &= y.notna()
    return X[ok], y[ok]


def target_times(index: pd.Index, horizon_min: int) -> pd.DatetimeIndex:
    return pd.DatetimeIndex(index) + pd.Timedelta(minutes=horizon_min)
