from urllib.parse import parse_qs, urlparse

import pytest

import config
from routing.handoff import (
    build_maps_url, handoff_url_for_route, sample_waypoints, validate_latlng,
)


def _query(url):
    return {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}


def test_validate_latlng_ok_and_bad():
    assert validate_latlng([43.6, -79.4]) == (43.6, -79.4)
    with pytest.raises(ValueError):
        validate_latlng([91, 0])
    with pytest.raises(ValueError):
        validate_latlng([0, 181])
    with pytest.raises(ValueError):
        validate_latlng([1, 2, 3])


def test_sample_waypoints_excludes_endpoints_and_is_ordered():
    path = [(43.0 + i * 0.01, -79.0) for i in range(11)]
    wps = sample_waypoints(path, 3)
    assert len(wps) == 3
    assert path[0] not in wps and path[-1] not in wps
    assert wps == sorted(wps)  # stays in travel order


def test_sample_waypoints_short_path_and_zero():
    path = [(43.0, -79.0), (43.1, -79.1), (43.2, -79.2)]
    assert sample_waypoints(path, 3) == [(43.1, -79.1)]
    assert sample_waypoints(path, 0) == []


def test_build_maps_url_fields():
    url = build_maps_url((43.1, -79.1), (43.2, -79.2), [(43.15, -79.15)])
    assert url.startswith(config.GOOGLE_MAPS_DIR_URL)
    q = _query(url)
    assert q["api"] == "1"
    assert q["origin"] == "43.100000,-79.100000"
    assert q["destination"] == "43.200000,-79.200000"
    assert q["waypoints"] == "43.150000,-79.150000"
    assert q["travelmode"] == "driving"


def test_build_maps_url_rejects_bad_mode_and_too_many_waypoints():
    with pytest.raises(ValueError):
        build_maps_url((0, 0), (1, 1), travel_mode="teleport")
    too_many = [(0.1 * i, 0.1 * i) for i in range(config.MAX_HANDOFF_WAYPOINTS + 1)]
    with pytest.raises(ValueError):
        build_maps_url((0, 0), (1, 1), too_many)


def test_handoff_url_for_route_uses_path_ends():
    path = [(43.0 + i * 0.01, -79.0) for i in range(20)]
    q = _query(handoff_url_for_route(path))
    assert q["origin"] == "43.000000,-79.000000"
    assert q["destination"] == "43.190000,-79.000000"
    assert len(q["waypoints"].split("|")) == config.MAX_HANDOFF_WAYPOINTS


def test_handoff_url_needs_two_points():
    with pytest.raises(ValueError):
        handoff_url_for_route([(43.0, -79.0)])
