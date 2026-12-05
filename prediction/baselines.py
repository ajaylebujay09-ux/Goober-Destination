"""Simple forecasts to beat. All return predictions for the TARGET time
(now + horizon), indexed by the time the forecast is made."""
from __future__ import annotations

import numpy as np
import pandas as pd

from prediction.features import STEPS_PER_WEEK, horizon_steps


def last_week(df: pd.DataFrame, route: str, horizon_min: int) -> pd.Series:
    """Same time last week."""
    h = horizon_steps(horizon_min)
    return df[route].shift(STEPS_PER_WEEK - h)


def persistence(df: pd.DataFrame, route: str, horizon_min: int) -> pd.Series:
    """'It will stay like it is now.'"""
    return df[route].copy()


def slot_average_table(train: pd.DataFrame, route: str) -> pd.Series:
    """Historical mean inflow per (weekend?, time-of-day slot) from training data."""
    key = _slot_key(train.index)
    return train[route].groupby(key).mean()


def slot_average(df: pd.DataFrame, route: str, horizon_min: int,
                 table: pd.Series) -> pd.Series:
    target = df.index + pd.Timedelta(minutes=horizon_min)
    values = table.reindex(_slot_key(target)).to_numpy()
    return pd.Series(values, index=df.index)


def _slot_key(times: pd.DatetimeIndex) -> pd.Index:
    weekend = np.asarray(times.dayofweek) >= 5
    minute = np.asarray(times.hour * 60 + times.minute)
    return pd.Index(weekend.astype(int) * 10000 + minute, name="slot")
