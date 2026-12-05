"""Turn ESP32 readings into road conditions (pure functions).

The sensor is not tied to one street: it measures the weather where it is
(temperature, humidity, water level, e.g. how much rain/standing water there
is). We use it as the current road conditions for every trip:

  - water level above FLOOD_WARN_PCT -> "wet roads":      roads carry fewer cars
  - water level above FLOOD_PCT      -> "flooding":       roads carry even fewer
  - near freezing and damp           -> "icy roads possible"
Fewer cars per hour (capacity x factor) means traffic builds up sooner, so the
travel times, the traffic alert and the recommended route all take it into account.
Readings older than SENSOR_STALE_S are ignored (the sensor may be off).
"""
from __future__ import annotations

import config


def water_percent(reading: dict) -> float | None:
    """Water level 0-100 %. The ESP32 can send a percent, or the raw 0-4095 value."""
    if reading.get("water_pct") is not None:
        return max(0.0, min(100.0, float(reading["water_pct"])))
    raw = reading.get("water_raw")
    if raw is None:
        return None
    dry, wet = config.WATER_RAW_DRY, config.WATER_RAW_WET
    return max(0.0, min(100.0, (float(raw) - dry) / (wet - dry) * 100))


def condition(reading: dict, now: float) -> dict:
    """Plain-language state of one sensor."""
    age = now - float(reading.get("received_at", now))
    w = water_percent(reading)
    t, h = reading.get("temperature_c"), reading.get("humidity_pct")
    stale = age > config.SENSOR_STALE_S
    flood = "unknown" if w is None or stale else (
        "flooded" if w >= config.FLOOD_PCT else "warning" if w >= config.FLOOD_WARN_PCT else "dry")
    ice = (not stale and t is not None and h is not None
           and float(t) <= config.ICE_TEMP_C and float(h) >= config.ICE_HUMIDITY_PCT)
    return {"water_pct": None if w is None else round(w, 1), "flood": flood, "ice_possible": bool(ice),
            "age_s": round(age), "stale": stale}


def road_conditions(readings: list[dict], now: float) -> dict:
    """Conditions for all trips, from the worst fresh sensor reading."""
    factor, parts, worst = 1.0, [], "normal"
    fresh = 0
    for r in readings:
        c = condition(r, now)
        if c["stale"]:
            continue
        fresh += 1
        if c["flood"] == "flooded" and config.CAPACITY_FACTOR_FLOODED < factor:
            factor, worst = config.CAPACITY_FACTOR_FLOODED, "flooding"
        elif c["flood"] == "warning" and config.CAPACITY_FACTOR_WET < factor:
            factor, worst = config.CAPACITY_FACTOR_WET, "wet"
        if c["ice_possible"] and config.CAPACITY_FACTOR_ICE < factor:
            factor, worst = config.CAPACITY_FACTOR_ICE, "icy"
        if c["flood"] == "flooded":
            parts.append(f"flooding (water level {c['water_pct']:.0f}%)")
        elif c["flood"] == "warning":
            parts.append(f"wet roads (water level {c['water_pct']:.0f}%)")
        if c["ice_possible"]:
            parts.append(f"icy roads possible ({float(r['temperature_c']):.1f} °C, "
                         f"{float(r['humidity_pct']):.0f}% humidity)")
    message = None
    if parts:
        message = (f"Sensor reports {' and '.join(dict.fromkeys(parts))}: roads carry about "
                   f"{(1 - factor) * 100:.0f}% fewer cars, so traffic builds up sooner. Drive carefully.")
    return {"level": worst, "capacity_factor": factor, "message": message, "fresh_sensors": fresh}
