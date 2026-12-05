"""Gradient-boosting forecaster (one model per horizon, shared by all routes).

Idea (simple and explainable):
  forecast = normal level for that time slot          (historical average)
           + model's prediction of the DEVIATION      (gradient boosting)
The model learns deviations from: recent deviations (last 30 min), time of
day, day of week, and the scheduled event flag. Training all routes together
lets it learn what an event surge looks like from every route's events.

Uses scikit-learn's HistGradientBoostingRegressor (same idea as LightGBM,
no extra install).
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor

import config
from prediction.baselines import slot_average, slot_average_table
from prediction.features import build_features, target_times
from sim.demand import routes_in


def _design(df: pd.DataFrame, route: str, horizon_min: int, table: pd.Series,
            route_code: int, require_target: bool):
    """Features from build_features + slot-average columns; target as deviation."""
    X, y = build_features(df, route, horizon_min, require_target=require_target)
    normal_now = slot_average(df, route, 0, table)
    normal_target = slot_average(df, route, horizon_min, table).reindex(X.index)
    X = X.copy()
    X["normal_target"] = normal_target
    for k in range(config.FORECAST_LAGS):
        X[f"dev_lag_{k}"] = X[f"lag_{k}"] - normal_now.shift(k).reindex(X.index)
    X["dev_last_week"] = X["last_week_target"] - normal_target
    X["route"] = route_code
    return X, y.reindex(X.index) - normal_target


class Forecaster:
    def __init__(self, horizons: tuple = config.FORECAST_HORIZONS_MIN,
                 params: dict | None = None):
        self.horizons = tuple(horizons)
        self.params = params or config.FORECAST_MODEL_PARAMS
        self.models: dict = {}
        self.tables: dict = {}
        self.route_codes: dict = {}

    def fit(self, df: pd.DataFrame, train_end: pd.Timestamp) -> "Forecaster":
        """Train on rows whose TARGET time is before train_end."""
        train = df[df.index < train_end]
        routes = routes_in(df)
        self.route_codes = {r: i for i, r in enumerate(routes)}
        self.tables = {r: slot_average_table(train, r) for r in routes}
        for h in self.horizons:
            Xs, ys = [], []
            for r in routes:
                X, y = _design(df, r, h, self.tables[r], self.route_codes[r], True)
                keep = target_times(X.index, h) < train_end
                Xs.append(X[keep])
                ys.append(y[keep])
            model = HistGradientBoostingRegressor(
                **self.params, categorical_features=["route"])
            model.fit(pd.concat(Xs), pd.concat(ys))
            self.models[h] = model
        return self

    def predict(self, df: pd.DataFrame, route: str, horizon_min: int) -> pd.Series:
        """Forecast of inflow at (t + horizon), indexed by forecast time t.
        Uses only observations up to t (plus the known event schedule)."""
        X, _ = _design(df, route, horizon_min, self.tables[route],
                       self.route_codes[route], require_target=False)
        pred = X["normal_target"].to_numpy() + self.models[horizon_min].predict(X)
        return pd.Series(np.clip(pred, 0, None), index=X.index, name=f"{route}_+{horizon_min}")

    def forecast_table(self, df: pd.DataFrame, route: str) -> pd.DataFrame:
        """Column 0 = observed now; one column per horizon = inflow expected
        that many minutes after each time t."""
        out = pd.DataFrame({0: df[route]})
        for h in self.horizons:
            out[h] = self.predict(df, route, h)
        return out


def interpolate_ahead(row: pd.Series, ahead_min: float) -> float:
    """Inflow expected `ahead_min` after t, from one forecast_table row
    (linear between 'now' and the trained horizons, flat after the last)."""
    xs = np.array(row.index, dtype=float)
    return float(np.interp(ahead_min, xs, row.to_numpy(dtype=float)))
