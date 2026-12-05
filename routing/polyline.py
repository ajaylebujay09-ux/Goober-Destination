"""Encoded-polyline decoding (format used by both OSRM and Google)."""
from __future__ import annotations

LatLng = tuple[float, float]


def decode_polyline(encoded: str, precision: int = 5) -> list[LatLng]:
    """Decode an encoded polyline into [(lat, lng), ...]."""
    factor = 10 ** precision
    points: list[LatLng] = []
    index = lat = lng = 0
    while index < len(encoded):
        deltas = []
        for _ in range(2):
            shift = result = 0
            while True:
                b = ord(encoded[index]) - 63
                index += 1
                result |= (b & 0x1F) << shift
                shift += 5
                if b < 0x20:
                    break
            deltas.append(~(result >> 1) if result & 1 else result >> 1)
        lat += deltas[0]
        lng += deltas[1]
        points.append((lat / factor, lng / factor))
    return points
