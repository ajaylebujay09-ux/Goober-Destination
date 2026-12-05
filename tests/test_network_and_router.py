import pytest

import config
from network.model import (
    FlowState, bpr_time, co2_g_per_km, load_network, route_co2_kg, summarize,
)
from routing.assign import (
    app_cap_ok, choose_coordinated, choose_naive, choose_selfish, marginal_cost,
)
from sim.engine import Simulation, is_app_user


def two_route_net(**overrides):
    """Small hand-made network: a fast highway and a slower arterial."""
    cfg = {
        "origin": {"name": "O", "lat": 43.0, "lng": -79.0},
        "destination": {"name": "D", "lat": 43.1, "lng": -79.1},
        "routes": [
            {"id": "H", "name": "Highway", "road_type": "highway", "length_km": 20,
             "free_flow_min": 15, "capacity_vph": 1000, "background_flow": 900,
             "waypoint": {"lat": 43.05, "lng": -79.05}},
            {"id": "R", "name": "Road", "road_type": "arterial", "length_km": 18,
             "free_flow_min": 18, "capacity_vph": 800, "background_flow": 100,
             "waypoint": {"lat": 43.06, "lng": -79.06}},
        ],
    }
    for r in cfg["routes"]:
        r.update(overrides.get(r["id"], {}))
    return load_network(cfg)


# ------------------------------------------------------------ model
def test_bpr_time():
    assert bpr_time(10, 0, 1000) == 10
    assert bpr_time(10, 1000, 1000) == pytest.approx(10 * 1.15)   # at capacity: +15%
    assert bpr_time(10, 2000, 1000) > bpr_time(10, 1000, 1000)
    with pytest.raises(ValueError):
        bpr_time(10, 5, 0)


def test_co2_curve_is_u_shaped_and_interpolated():
    assert co2_g_per_km(1) == config.CO2_G_PER_KM_BY_SPEED[0][1]
    assert co2_g_per_km(500) == config.CO2_G_PER_KM_BY_SPEED[-1][1]
    assert co2_g_per_km(10) > co2_g_per_km(60) < co2_g_per_km(130)
    (v0, g0), (v1, g1) = config.CO2_G_PER_KM_BY_SPEED[2:4]
    assert co2_g_per_km((v0 + v1) / 2) == pytest.approx((g0 + g1) / 2)


def test_congestion_raises_co2():
    r = two_route_net().route("H")
    assert route_co2_kg(r, 2000) / 2000 > route_co2_kg(r, 100) / 100


def test_load_network_rejects_duplicate_ids():
    cfg = dict(config.TOY_NETWORK)
    cfg["routes"] = [config.TOY_NETWORK["routes"][0]] * 2
    with pytest.raises(ValueError):
        load_network(cfg)


def test_summarize_totals():
    s = FlowState(two_route_net())
    s.add("H", 50, by_app=True)
    out = summarize(s)
    assert out["total_flow"] == 900 + 100 + 50
    assert out["total_vehicle_hours"] == pytest.approx(sum(r["vehicle_hours"] for r in out["routes"]))


# ------------------------------------------------------------ router
def test_selfish_picks_fastest():
    assert choose_selfish(FlowState(two_route_net())).route_id == "H"


def test_marginal_cost_includes_delay_to_others():
    s = FlowState(two_route_net())
    own_time = s.time("H", extra=1)
    assert marginal_cost(s, "H") > own_time     # busy highway: you slow down 900 others


def test_coordinated_epsilon_zero_equals_selfish():
    s = FlowState(two_route_net())
    assert choose_coordinated(s, epsilon=0.0).route_id == choose_selfish(s).route_id


def test_coordinated_diverts_when_allowed_and_fair():
    s = FlowState(two_route_net())
    s.add("H", 100, by_app=False)                # highway is now over capacity
    d = choose_coordinated(s, epsilon=0.5)
    assert d.route_id == "R"
    assert d.expected_time_min <= 1.5 * d.fastest_time_min
    assert d.delay_vs_fastest_min >= 0


def test_fairness_cap_blocks_big_detours():
    s = FlowState(two_route_net(R={"free_flow_min": 40}))   # side road is much slower
    s.add("H", 100, by_app=False)
    assert choose_coordinated(s, epsilon=0.05).route_id == "H"


def test_self_aware_it_stops_overloading_the_alternative():
    """Requirement 4: after enough assignments to R, R becomes the busy one."""
    s = FlowState(two_route_net())
    s.add("H", 100, by_app=False)
    picks = []
    for _ in range(1500):
        d = choose_coordinated(s, epsilon=0.5)
        s.add(d.route_id, 1, by_app=True)
        picks.append(d.route_id)
    assert "R" in picks and "H" in picks[-200:]


def test_residential_penalty_keeps_through_traffic_out():
    net = two_route_net(R={"road_type": "residential"})
    s = FlowState(net)
    s.add("H", 300, by_app=False)          # highway jammed, side street looks attractive
    assert choose_selfish(s).route_id == "R"           # Waze would send you in
    assert choose_coordinated(s, epsilon=1.0).route_id == "H"   # we don't (3x penalty)


def test_residential_cap_is_a_hard_limit(monkeypatch):
    monkeypatch.setitem(config.ROAD_TYPE_RULES, "residential",
                        {"penalty_factor": 1.0, "max_app_vehicles": 10})
    s = FlowState(two_route_net(R={"road_type": "residential"}))
    s.add("H", 300, by_app=False)
    for _ in range(200):
        d = choose_coordinated(s, epsilon=1.0)
        s.add(d.route_id, 1, by_app=True)
    assert s.app_vehicles["R"] == 10
    assert not app_cap_ok(s, "R")


def test_epsilon_validation():
    with pytest.raises(ValueError):
        choose_coordinated(FlowState(two_route_net()), epsilon=-0.1)


def test_naive_alternates():
    s = FlowState(two_route_net())
    assert choose_naive(s, 0).route_id == "H"
    assert choose_naive(s, 1).route_id == "R"


# ------------------------------------------------------------ simulation
@pytest.mark.parametrize("adoption,n,expected", [(0.0, 10, 0), (1.0, 10, 10), (0.5, 10, 5), (0.3, 100, 30)])
def test_adoption_is_exact_and_deterministic(adoption, n, expected):
    assert sum(is_app_user(i, adoption) for i in range(n)) == expected


def test_batch_is_repeatable_and_beats_selfish():
    m1 = Simulation().run_batch(900, 0.1, 0.6)
    m2 = Simulation().run_batch(900, 0.1, 0.6)
    assert m1["coordinated"]["total_vehicle_hours"] == m2["coordinated"]["total_vehicle_hours"]
    assert m1["vs_selfish"]["vehicle_hours_saved"] > 0


def test_zero_adoption_equals_selfish():
    m = Simulation().run_batch(600, 0.1, 0.0)
    assert m["coordinated"]["total_vehicle_hours"] == pytest.approx(m["selfish"]["total_vehicle_hours"])


def test_app_drivers_stay_within_epsilon_at_the_end():
    for eps in (0.05, 0.1, 0.2):
        m = Simulation().run_batch(1500, eps, 1.0)
        assert m["coordinated"]["delay_app_drivers"]["max_delay_pct"] <= eps * 100 + 0.5


def test_protects_residential_streets_vs_selfish():
    m = Simulation().run_batch(1500, 0.1, 0.6)
    assert m["coordinated"]["residential_new_vehicles"] < m["selfish"]["residential_new_vehicles"]
