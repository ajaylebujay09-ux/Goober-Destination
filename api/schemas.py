"""Request/response models (FastAPI validates these automatically)."""
from __future__ import annotations

from typing import Optional, Union

from pydantic import BaseModel, Field

import config


class RouteRequest(BaseModel):
    network: str = Field(default="practice", pattern="^(practice|trip)$",
                         description="'practice' network or your 'trip' from the map page")
    driver_id: str = Field(min_length=1, max_length=64)
    origin: str
    destination: str
    epsilon: float = Field(default=config.EPSILON_DEFAULT, ge=0.0, le=config.EPSILON_MAX,
                           description="Max extra time vs fastest route, e.g. 0.05 = 5%")


class RouteResponse(BaseModel):
    driver_id: str
    route: str
    route_name: str
    expected_time_min: float
    fastest_time_min: float
    delay_vs_fastest_min: float
    reason: str
    google_maps_url: str


class BatchRequest(BaseModel):
    network: str = Field(default="practice", pattern="^(practice|trip)$",
                         description="'practice' network or your 'trip' from the map page")
    n_drivers: int = Field(ge=1, le=20000)
    epsilon: float = Field(default=config.EPSILON_DEFAULT, ge=0.0, le=config.EPSILON_MAX)
    adoption: float = Field(default=1.0, ge=0.0, le=1.0,
                            description="Share of drivers using our app (0-1)")


# ---- Phase 1 (real map) ----
class RoutesRequest(BaseModel):
    origin: Union[str, dict, None] = None
    destination: Union[str, dict, None] = None


class HandoffRequest(BaseModel):
    path: list
    travel_mode: str = config.DEFAULT_TRAVEL_MODE


# ---- Phase 3 (prediction page) ----
class ExperimentRequest(BaseModel):
    network: str = Field(default="practice", pattern="^(practice|trip)$",
                         description="'practice' network or your 'trip' from the map page")
    day_offset: int = Field(default=config.EXPERIMENT["day_offset"],
                            description="Day of the 4 weeks (test week = 21-27)")
    surge_route: str = Field(default=config.EXPERIMENT["surge"]["route"], pattern="^[A-Z0-9]{1,3}$")
    surge_start: str = Field(default=config.EXPERIMENT["surge"]["start"],
                             pattern=r"^([01]\d|2[0-3]):[0-5]\d$", description="HH:MM")
    surge_vehicles: float = Field(default=config.EXPERIMENT["surge"]["vehicles"], ge=0, le=3000)
    surge_duration_min: int = Field(default=config.EXPERIMENT["surge"]["duration_min"], ge=5, le=120,
                                    multiple_of=config.STEP_MIN)
    epsilon: float = Field(default=config.EXPERIMENT["epsilon"], ge=0.0, le=config.EPSILON_MAX)
    app_drivers_per_step: int = Field(default=config.EXPERIMENT["app_drivers_per_step"], ge=1, le=200)


# ---- Any-trip mode (map page) ----
class TripSurge(BaseModel):
    route_index: int = Field(ge=0, le=9)
    extra_vph: float = Field(default=1500, ge=0, le=10000, description="extra cars/hour")
    start: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    duration_min: int = Field(default=30, ge=5, le=240)


class TripPlanRequest(BaseModel):
    origin: Union[str, dict]
    destination: Union[str, dict]
    day: str = Field(default="weekday", pattern="^(weekday|weekend)$")
    depart: str = Field(default="17:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    epsilon: float = Field(default=config.EPSILON_DEFAULT, ge=0.0, le=config.EPSILON_MAX)
    group_size: Optional[int] = Field(default=None, ge=1, le=config.TRIP_MAX_GROUP,
                                      description="Leave empty to estimate automatically")
    surge: Optional[TripSurge] = None


# ---- Phase 4 (road suitability) ----
class ClockRequest(BaseModel):
    day: str = Field(default="weekday", pattern="^(weekday|weekend)$")
    time: str = Field(default="08:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")


class SensorReading(BaseModel):
    """One message from the ESP32 (any field may be missing if a sensor failed)."""
    device_id: str = Field("esp32-1", max_length=40)
    temperature_c: float | None = Field(None, ge=-50, le=80)
    humidity_pct: float | None = Field(None, ge=0, le=100)
    water_raw: int | None = Field(None, ge=0, le=4095)
    water_pct: float | None = Field(None, ge=0, le=100)
