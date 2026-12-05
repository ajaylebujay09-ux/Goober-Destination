import pytest

from routing import google_routes as gr

# Example polyline from Google's documentation.
GOOGLE_EXAMPLE = "_p~iF~ps|U_ulLnnqC_mqNvxq`@"
GOOGLE_EXAMPLE_POINTS = [(38.5, -120.2), (40.7, -120.95), (43.252, -126.453)]


def test_decode_polyline_matches_google_example():
    assert gr.decode_polyline(GOOGLE_EXAMPLE) == GOOGLE_EXAMPLE_POINTS


def test_decode_empty():
    assert gr.decode_polyline("") == []


def test_build_request_with_address_and_latlng():
    body = gr.build_routes_request("Union Station, Toronto", {"lat": 43.6, "lng": -79.4})
    assert body["origin"] == {"address": "Union Station, Toronto"}
    assert body["destination"]["location"]["latLng"] == {"latitude": 43.6, "longitude": -79.4}
    assert body["computeAlternativeRoutes"] is True
    assert body["travelMode"] == "DRIVE"


def test_build_request_rejects_empty():
    with pytest.raises(ValueError):
        gr.build_routes_request("", "somewhere")
    with pytest.raises(ValueError):
        gr.build_routes_request(None, "somewhere")


def test_parse_response_sorts_fastest_first():
    data = {"routes": [
        {"duration": "900s", "staticDuration": "700s", "distanceMeters": 9000,
         "description": "Slow Rd", "polyline": {"encodedPolyline": GOOGLE_EXAMPLE}},
        {"duration": "600s", "staticDuration": "550s", "distanceMeters": 8000,
         "description": "Fast Hwy", "polyline": {"encodedPolyline": GOOGLE_EXAMPLE}},
    ]}
    routes = gr.parse_routes_response(data)
    assert [r["summary"] for r in routes] == ["Fast Hwy", "Slow Rd"]
    assert [r["id"] for r in routes] == [0, 1]
    assert routes[0]["duration_s"] == 600.0
    assert routes[0]["free_flow_duration_s"] == 550.0
    assert routes[0]["path"] == GOOGLE_EXAMPLE_POINTS


def test_parse_empty_response():
    assert gr.parse_routes_response({}) == []


def test_fetch_routes_without_key_raises():
    with pytest.raises(gr.RoutesApiError):
        gr.fetch_routes("a", "b", api_key="")


class _FakeResp:
    def __init__(self, status, payload):
        self.status_code, self._payload, self.text = status, payload, str(payload)

    def json(self):
        return self._payload


class _FakeSession:
    def __init__(self, resp):
        self.resp, self.calls = resp, []

    def post(self, url, **kw):
        self.calls.append((url, kw))
        return self.resp


def test_fetch_routes_sends_key_and_field_mask():
    sess = _FakeSession(_FakeResp(200, {"routes": []}))
    assert gr.fetch_routes("a", "b", api_key="KEY", session=sess) == []
    _, kw = sess.calls[0]
    assert kw["headers"]["X-Goog-Api-Key"] == "KEY"
    assert "routes.polyline.encodedPolyline" in kw["headers"]["X-Goog-FieldMask"]


def test_fetch_routes_error_status():
    sess = _FakeSession(_FakeResp(403, {"error": {"message": "API not enabled"}}))
    with pytest.raises(gr.RoutesApiError, match="API not enabled"):
        gr.fetch_routes("a", "b", api_key="KEY", session=sess)
