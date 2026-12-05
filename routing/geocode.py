"""Turn what the user typed (an address or "lat, lng") into coordinates.

Two free OpenStreetMap geocoders:
  - Photon: made for search-as-you-type, copes with partial addresses
    (used for suggestions and tried first)
  - Nominatim: the classic one (fallback)
"""
from __future__ import annotations

import re

import requests

import config
from routing.errors import RoutingError

_LATLNG_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")


def parse_latlng_text(text: str) -> dict | None:
    """'43.65, -79.38' -> {'lat': 43.65, 'lng': -79.38}; anything else -> None."""
    m = _LATLNG_RE.match(text or "")
    if not m:
        return None
    lat, lng = float(m.group(1)), float(m.group(2))
    if -90 <= lat <= 90 and -180 <= lng <= 180:
        return {"lat": lat, "lng": lng}
    return None


def build_geocode_params(query: str) -> dict:
    params = {"q": query, "format": "jsonv2", "limit": 1}
    if config.GEOCODE_COUNTRY_CODES:
        params["countrycodes"] = config.GEOCODE_COUNTRY_CODES
    return params


def parse_geocode_response(data: list) -> dict | None:
    if not data:
        return None
    first = data[0]
    return {"lat": float(first["lat"]), "lng": float(first["lon"]),
            "label": first.get("display_name", "")}


# ------------------------------------------------------------------ Photon
def build_photon_params(query: str, near: dict | None = None,
                        limit: int = config.GEOCODE_SUGGESTIONS) -> dict:
    params = {"q": query, "limit": limit, "lang": "en"}
    if near:
        params["lat"], params["lon"] = round(float(near["lat"]), 4), round(float(near["lng"]), 4)
    return params


def _photon_label(p: dict) -> str:
    street = " ".join(x for x in (p.get("housenumber"), p.get("street")) if x)
    name = p.get("name")
    first = name if name and name != p.get("street") else street
    if name and street and name != street and name != p.get("street"):
        first = f"{name}, {street}"
    rest = [x for x in (p.get("city") or p.get("district") or p.get("county"), p.get("state")) if x]
    return ", ".join([x for x in [first or street or name] + rest if x])


def parse_photon_response(data: dict, country_codes: str = config.GEOCODE_COUNTRY_CODES) -> list[dict]:
    """Photon GeoJSON -> [{label, lat, lng}], filtered to the configured countries."""
    if not isinstance(data, dict):
        return []
    wanted = {c.strip().upper() for c in country_codes.split(",") if c.strip()}
    out, seen = [], set()
    for f in data.get("features", []):
        props = f.get("properties", {})
        cc = (props.get("countrycode") or "").upper()
        if wanted and cc and cc not in wanted:
            continue
        try:
            lng, lat = f["geometry"]["coordinates"][:2]
        except (KeyError, ValueError, TypeError):
            continue
        label = _photon_label(props)
        if not label or label in seen:
            continue
        seen.add(label)
        out.append({"label": label, "lat": float(lat), "lng": float(lng)})
    return out


def suggest(query: str, near: dict | None = None,
            session: requests.Session | None = None) -> list[dict]:
    """Address suggestions for what the user is typing (Photon)."""
    if len((query or "").strip()) < 3:
        return []
    http = session or requests
    try:
        resp = http.get(config.PHOTON_URL, params=build_photon_params(query.strip(), near),
                        headers={"User-Agent": config.HTTP_USER_AGENT},
                        timeout=config.HTTP_TIMEOUT_S)
    except requests.RequestException as exc:
        raise RoutingError(f"Address search failed: {exc}") from exc
    if resp.status_code != 200:
        raise RoutingError(f"Address search error {resp.status_code}")
    return parse_photon_response(resp.json())


def _nominatim(place: str, session) -> dict | None:
    http = session or requests
    try:
        resp = http.get(
            config.NOMINATIM_URL,
            params=build_geocode_params(place.strip()),
            headers={"User-Agent": config.HTTP_USER_AGENT},
            timeout=config.HTTP_TIMEOUT_S,
        )
    except requests.RequestException as exc:
        raise RoutingError(f"Address search failed: {exc}") from exc
    if resp.status_code != 200:
        raise RoutingError(f"Address search error {resp.status_code}")
    return parse_geocode_response(resp.json())


def to_latlng(place, session: requests.Session | None = None) -> dict:
    """Accept {'lat','lng'}, 'lat, lng' text, or an address. Return {'lat','lng'}."""
    if isinstance(place, dict) and "lat" in place and "lng" in place:
        return {"lat": float(place["lat"]), "lng": float(place["lng"])}
    if not isinstance(place, str) or not place.strip():
        raise ValueError("Origin/destination must be an address or {lat, lng}")
    parsed = parse_latlng_text(place)
    if parsed:
        return parsed
    errors = []
    try:                                         # 1) Photon: copes with partial addresses
        found = suggest(place, near=config.MAP_DEFAULT_CENTER, session=session)
        if found:
            return {"lat": found[0]["lat"], "lng": found[0]["lng"]}
    except RoutingError as exc:
        errors.append(str(exc))
    found = _nominatim(place, session)           # 2) Nominatim
    if found:
        return {"lat": found["lat"], "lng": found["lng"]}
    raise RoutingError(f"Address not found: {place!r}. Try adding the street type and city, "
                       f"e.g. '123 Main Street, Oakville'.")
