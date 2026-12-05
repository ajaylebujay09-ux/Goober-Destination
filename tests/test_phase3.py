"""Phase 3: demand generator, forecasting, predictive router, experiment."""
import copy

import numpy as np
import pandas as pd
import pytest

import config
from network.model import load_network
from prediction import baselines as B
from prediction.evaluate import mae_table, train_end_of
from prediction.features import STEPS_PER_WEEK, build_features, horizon_steps
from prediction.model import Forecaster, interpolate_ahead
from routing.predictive import (
    VEHICLE_VPH, choose_predictive, choose_reactive, state_from_rates,
)
from sim import experiment as E
from sim.demand import Event, add_event, expected_rate_vph, generate_demand


@pytest.fixture(scope="module")
def demand():
    return generate_demand()


@pytest.fixture(scope="module")
def forecaster(demand):
    return Forecaster().fit(demand, train_end_of(demand))


# ------------------------------------------------------------ demand
def test_demand_shape_and_columns(demand):
    steps = config.DEMAND["weeks"] * STEPS_PER_WEEK
    assert len(demand) == steps
    assert {"A", "B", "C", "D", "event_A"} <= set(demand.columns)
    assert (demand[["A", "B", "C", "D"]] >= 0).all().all()
    assert demand.index.freq is not None or (demand.index[1] - demand.index[0]) == pd.Timedelta(minutes=5)


def test_rush_hours_and_weekends():
    wed = pd.date_range("2026-11-04", periods=288, freq="5min")
    sat = pd.date_range("2026-11-07", periods=288, freq="5min")
    w, s = expected_rate_vph(wed, "A"), expected_rate_vph(sat, "A")
    hour = lambda h: h * 12                                    # noqa: E731
    assert w[hour(8)] > 2 * w[hour(12)]                       # morning rush
    assert w[hour(17) + 3] > 2 * w[hour(12)]                  # evening rush
    assert w[hour(3)] < w[hour(12)]                           # quiet night
    assert s.max() < w.max()                                  # weekends lighter


def test_demand_is_repeatable(demand):
    again = generate_demand()
    pd.testing.assert_frame_equal(demand, again)
    assert not generate_demand(seed=7).equals(demand)


def test_add_event_adds_exact_vehicles_and_flags(demand):
    ev = Event("A", pd.Timestamp("2026-11-10 17:00"), 20, 400.0)
    out = add_event(demand, ev)
    window = (out.index >= ev.start) & (out.index < ev.start + pd.Timedelta(minutes=20))
    assert (out["A"] - demand["A"]).sum() == pytest.approx(400.0)
    assert out.loc[window, "event_A"].eq(1).all() and window.sum() == 4
    assert out.attrs["events"][-1] == ev


def test_random_events_exist(demand):
    events = demand.attrs["events"]
    expected = round(config.DEMAND["events_per_week"] * config.DEMAND["weeks"])
    assert len(events) == expected
    assert all(e.route in config.DEMAND["event_route_weights"] for e in events)
    assert demand[[c for c in demand.columns if c.startswith("event_")]].to_numpy().sum() > 0


# ------------------------------------------------------------ features
def test_horizon_must_be_multiple_of_step():
    assert horizon_steps(20) == 4
    with pytest.raises(ValueError):
        horizon_steps(7)


def test_features_do_not_peek_at_future_traffic(demand):
    t = pd.Timestamp("2026-11-25 17:00")
    X1, _ = build_features(demand, "A", 20, require_target=False)
    changed = demand.copy()
    changed.loc[changed.index > t, "A"] += 1000              # change the future only
    X2, _ = build_features(changed, "A", 20, require_target=False)
    pd.testing.assert_series_equal(X1.loc[t], X2.loc[t])


def test_features_target_alignment(demand):
    X, y = build_features(demand, "B", 10)
    t = X.index[100]
    assert y.loc[t] == demand["B"].loc[t + pd.Timedelta(minutes=10)]
    assert X.loc[t, "lag_0"] == demand["B"].loc[t]


# ------------------------------------------------------------ baselines + model
def test_last_week_baseline(demand):
    t = demand.index[STEPS_PER_WEEK + 10]
    pred = B.last_week(demand, "A", 10).loc[t]
    assert pred == demand["A"].loc[t + pd.Timedelta(minutes=10) - pd.Timedelta(weeks=1)]


def test_model_beats_baselines(demand, forecaster):
    mae = mae_table(demand, forecaster, train_end_of(demand))
    avg = mae.groupby("method")[["mae_all", "mae_events"]].mean()
    assert avg.loc["model", "mae_all"] < avg.loc["last_week", "mae_all"]
    assert avg.loc["model", "mae_all"] <= avg.loc["slot_average", "mae_all"]
    assert avg.loc["model", "mae_events"] < 0.7 * avg.loc["slot_average", "mae_events"]


def test_model_prediction_ignores_future_traffic(demand, forecaster):
    t = pd.Timestamp("2026-11-25 16:40")
    p1 = forecaster.predict(demand, "A", 20).loc[t]
    changed = demand.copy()
    changed.loc[changed.index > t, "A"] *= 3
    assert forecaster.predict(changed, "A", 20).loc[t] == pytest.approx(p1)


def test_model_uses_known_event_schedule(demand, forecaster):
    t = pd.Timestamp("2026-11-25 16:40")
    surge = add_event(demand, Event("A", t + pd.Timedelta(minutes=20), 20, 400.0))
    assert forecaster.predict(surge, "A", 20).loc[t] > forecaster.predict(demand, "A", 20).loc[t] + 30


def test_interpolate_ahead():
    row = pd.Series({0: 10.0, 10: 20.0, 20: 40.0})
    assert interpolate_ahead(row, 0) == 10
    assert interpolate_ahead(row, 15) == pytest.approx(30)
    assert interpolate_ahead(row, 30) == 40


# ------------------------------------------------------------ predictive router
def test_state_from_rates_overrides_background():
    net = load_network()
    s = state_from_rates(net, {"A": 100, "B": 200, "C": 300, "D": 0}, {"A": 12, "B": 0, "C": 0, "D": 0})
    assert s.flow("A") == 112 and s.flow("B") == 200
    assert s.app_vehicles["A"] == 12


def test_predictive_diverts_before_surge_reactive_does_not():
    net = load_network()
    now = {"A": 2300, "B": 900, "C": 700, "D": 150}            # busy but OK right now
    in_10_min = dict(now, A=now["A"] + 1200)                  # forecast: surge arrives on A
    none = {r: 0.0 for r in now}
    assert choose_reactive(net, now, none, 0.10).route_id == "A"
    assert choose_predictive(net, in_10_min, none, 0.10).route_id != "A"


def test_predictive_counts_its_own_pending_drivers():
    net = load_network()
    flows = {"A": 2400, "B": 900, "C": 700, "D": 150}
    pending = {r: 0.0 for r in flows}
    picks = []
    for _ in range(40):
        d = choose_predictive(net, flows, pending, 0.10)
        pending[d.route_id] += VEHICLE_VPH
        picks.append(d.route_id)
    assert len(set(picks)) > 1                                 # does not send everyone to one route


# ------------------------------------------------------------ experiment
@pytest.fixture(scope="module")
def experiment_results(forecaster):
    df, surge, day = E.experiment_demand()
    return E.run(df, forecaster, day), surge


def test_predictive_beats_reactive_and_selfish(experiment_results):
    res, _ = experiment_results
    vh = {m: res[m]["vehicle_hours"] for m in E.MODES}
    assert vh["predictive"] < vh["reactive"] <= vh["selfish"] + 1e-6
    assert res["predictive"]["surge_route_peak_min"] < res["reactive"]["surge_route_peak_min"]
    assert res["predictive"]["app_max_delay_min"] < res["reactive"]["app_max_delay_min"]


def test_predictive_diverts_before_the_surge(experiment_results):
    res, surge = experiment_results
    share_p = res["predictive"]["share_to_surge_route"]
    share_r = res["reactive"]["share_to_surge_route"]
    before = share_p.index[share_p.index < surge.start]
    # in the 10 minutes before the surge starts, predictive already moved drivers off A
    last10 = before[-2:]
    assert share_p.loc[last10].mean() < 0.5
    assert share_r.loc[last10].mean() > share_p.loc[last10].mean()


def test_experiment_counts_every_driver(experiment_results):
    res, _ = experiment_results
    cfg = config.EXPERIMENT
    w0, w1 = (pd.Timedelta(x + ":00") for x in cfg["window"])
    n_steps = int((w1 - w0) / pd.Timedelta(minutes=config.STEP_MIN))
    for m in E.MODES:
        assert len(res[m]["trips"]) == n_steps * cfg["app_drivers_per_step"]


def test_experiment_day_has_only_the_configured_surge():
    df, surge, day = E.experiment_demand()
    on_day = df.loc[day: day + pd.Timedelta(hours=23, minutes=55)]
    flagged = on_day[on_day["event_A"] == 1].index
    assert flagged.min() == surge.start and len(flagged) == surge.duration_min // config.STEP_MIN
    other = [c for c in df.columns if c.startswith("event_") and c != "event_A"]
    assert on_day[other].to_numpy().sum() == 0
