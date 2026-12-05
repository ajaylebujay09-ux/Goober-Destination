import pytest

import config
from routing import geocode, osrm_routes, providers
from routing.errors import RoutingError
from routing.polyline import decode_polyline

# Example polyline from Google's documentation (OSRM uses the same format).
EXAMPLE = "_p~iF~ps|U_ulLnnqC_mqNvxq`@"
EXAMPLE_POINTS = [(38.5, -120.2), (40.7, -120.95), (43.252, -126.453)]


class _Resp:
    def __init__(self, status, payload):
        self.status_code, self._payload = status, payload

    def json(self):
        return self._payload


class _Session:
    """Fake HTTP session: returns queued responses, records calls."""
    def __init__(self, *responses):
        self.responses, self.calls = list(responses), []

    def get(self, url, **kw):
        self.calls.append((url, kw))
        return self.responses.pop(0)


# ---------------------------------------------------------------- polyline
def test_decode_polyline():
    assert decode_polyline(EXAMPLE) == EXAMPLE_POINTS
    assert decode_polyline("") == []


# ---------------------------------------------------------------- geocode
@pytest.mark.parametrize("text,expected", [
    ("43.65, -79.38", {"lat": 43.65, "lng": -79.38}),
    ("  43.65,-79.38 ", {"lat": 43.65, "lng": -79.38}),
    ("Union Station Toronto", None),
    ("95, 10", None),  # latitude out of range
])
def test_parse_latlng_text(text, expected):
    assert geocode.parse_latlng_text(text) == expected


def test_to_latlng_dict_and_text_need_no_network():
    s = _Session()
    assert geocode.to_latlng({"lat": 1, "lng": 2}, s) == {"lat": 1.0, "lng": 2.0}
    assert geocode.to_latlng("43.6, -79.4", s) == {"lat": 43.6, "lng": -79.4}
    assert s.calls == []


def test_to_latlng_address_falls_back_to_nominatim_with_user_agent():
    s = _Session(_Resp(200, {"features": []}),                       # Photon: nothing
                 _Resp(200, [{"lat": "43.645", "lon": "-79.380", "display_name": "Union"}]))
    assert geocode.to_latlng("Union Station", s) == {"lat": 43.645, "lng": -79.38}
    assert s.calls[0][0] == config.PHOTON_URL
    url, kw = s.calls[1]
    assert url == config.NOMINATIM_URL
    assert kw["headers"]["User-Agent"] == config.HTTP_USER_AGENT
    assert kw["params"]["q"] == "Union Station"


def test_to_latlng_not_found_and_bad_input():
    with pytest.raises(RoutingError, match="not found"):
        geocode.to_latlng("nowhere-xyz", _Session(_Resp(200, {"features": []}), _Resp(200, [])))
    with pytest.raises(ValueError):
        geocode.to_latlng("", _Session())
    with pytest.raises(ValueError):
        geocode.to_latlng(None, _Session())


# ---------------------------------------------------------------- OSRM
def test_build_osrm_url_puts_longitude_first():
    url = osrm_routes.build_osrm_url({"lat": 43.1, "lng": -79.1}, {"lat": 43.2, "lng": -79.2})
    assert url.endswith("/route/v1/driving/-79.100000,43.100000;-79.200000,43.200000")


OSRM_OK = {"code": "Ok", "routes": [
    {"duration": 900.0, "distance": 9000.0, "geometry": EXAMPLE,
     "legs": [{"summary": "Slow Road"}]},
    {"duration": 600.0, "distance": 8000.0, "geometry": EXAMPLE,
     "legs": [{"summary": "Highway 401, Main St"}]},
]}


def test_parse_osrm_response_sorts_fastest_first():
    routes = osrm_routes.parse_osrm_response(OSRM_OK)
    assert [r["summary"] for r in routes] == ["Highway 401, Main St", "Slow Road"]
    assert [r["id"] for r in routes] == [0, 1]
    assert routes[0]["duration_s"] == 600.0 and routes[0]["distance_m"] == 8000.0
    assert routes[0]["path"] == EXAMPLE_POINTS


def test_parse_osrm_error():
    with pytest.raises(RoutingError, match="Impossible route"):
        osrm_routes.parse_osrm_response({"code": "NoRoute", "message": "Impossible route"})


def test_fetch_routes_with_coordinates_calls_osrm_once():
    s = _Session(_Resp(200, OSRM_OK))
    routes = osrm_routes.fetch_routes({"lat": 43.1, "lng": -79.1}, "43.2, -79.2", session=s)
    assert len(routes) == 2
    assert len(s.calls) == 1
    _, kw = s.calls[0]
    assert kw["params"]["alternatives"] == str(config.OSRM_MAX_ALTERNATIVES)
    assert kw["params"]["overview"] == "full"


# ---------------------------------------------------------------- providers
def test_provider_selection(monkeypatch):
    monkeypatch.setattr(config, "ROUTING_PROVIDER", "osrm")
    assert providers.get_route_fetcher() is osrm_routes.fetch_routes
    with pytest.raises(ValueError):
        providers.get_route_fetcher("mapquest")
