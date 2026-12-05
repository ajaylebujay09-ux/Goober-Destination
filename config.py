"""All tunable settings for Collective Routing live here.

Values can be overridden with environment variables. Nothing secret is
written into the code.

By default everything is FREE (no key, no credit card):
  - map:       Leaflet + OpenStreetMap tiles
  - routes:    OSRM (Open Source Routing Machine)
  - addresses: Nominatim (OpenStreetMap geocoder)
If you set GOOGLE_MAPS_API_KEY, route times come from Google instead
(with live traffic). The map stays OpenStreetMap either way.
"""
import os

# --- Which routing service to use ------------------------------------------
GOOGLE_MAPS_API_KEY: str = os.environ.get("GOOGLE_MAPS_API_KEY", "")
# "osrm" (free) or "google" (needs key). Default: google only if a key is set.
ROUTING_PROVIDER: str = os.environ.get(
    "ROUTING_PROVIDER", "google" if GOOGLE_MAPS_API_KEY else "osrm"
)

# --- Map display (Leaflet + OpenStreetMap) ----------------------------------
# Where the map opens (default: downtown Toronto). Change for your hackathon city.
MAP_DEFAULT_CENTER: dict = {
    "lat": float(os.environ.get("MAP_CENTER_LAT", 43.6532)),
    "lng": float(os.environ.get("MAP_CENTER_LNG", -79.3832)),
}
MAP_DEFAULT_ZOOM: int = int(os.environ.get("MAP_DEFAULT_ZOOM", 12))
MAP_TILE_URL: str = os.environ.get(
    "MAP_TILE_URL", "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
)
MAP_TILE_ATTRIBUTION: str = (
    '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
)
# Free OpenStreetMap tiles, darkened in the browser to match the Goober Dashers look
# (no API key). MAP_DARK=0 shows the normal light map.
MAP_DARK: bool = os.environ.get("MAP_DARK", "1") != "0"

# --- OSRM (free routing) -----------------------------------------------------
# Public demo server: fine for a hackathon demo, NOT for heavy use.
# You can run your own OSRM server later and point this at it.
OSRM_BASE_URL: str = os.environ.get("OSRM_BASE_URL", "https://router.project-osrm.org")
OSRM_PROFILE: str = "driving"
OSRM_MAX_ALTERNATIVES: int = int(os.environ.get("OSRM_MAX_ALTERNATIVES", 3))

# --- Nominatim (free address search) -----------------------------------------
# Usage policy: max 1 request/second and a real User-Agent identifying the app.
NOMINATIM_URL: str = os.environ.get(
    "NOMINATIM_URL", "https://nominatim.openstreetmap.org/search"
)
# Address suggestions while typing: Photon (free, OpenStreetMap data, typo-tolerant).
PHOTON_URL: str = os.environ.get("PHOTON_URL", "https://photon.komoot.io/api/")
GEOCODE_SUGGESTIONS: int = 6
# Optional: bias address search to a country, e.g. "ca" for Canada ("" = anywhere).
GEOCODE_COUNTRY_CODES: str = os.environ.get("GEOCODE_COUNTRY_CODES", "ca")
HTTP_USER_AGENT: str = os.environ.get(
    "HTTP_USER_AGENT", "CollectiveRouting-Hackathon/0.1 (student project)"
)
HTTP_TIMEOUT_S: float = 10.0

# --- Google Routes API (optional, only used when ROUTING_PROVIDER == "google") ---
ROUTES_API_URL: str = "https://routes.googleapis.com/directions/v2:computeRoutes"
# Only ask Google for the fields we use (cheaper and faster).
ROUTES_FIELD_MASK: str = (
    "routes.duration,routes.staticDuration,routes.distanceMeters,"
    "routes.polyline.encodedPolyline,routes.description,routes.routeLabels"
)
ROUTES_TRAFFIC_AWARE: bool = True        # use Google's live/predicted traffic
ROUTES_REQUEST_TIMEOUT_S: float = HTTP_TIMEOUT_S

# --- Hand-off to Google Maps navigation (free: it is just a link) -----------
# Google Maps URLs accept a limited number of waypoints (mobile browsers: 3).
# We sample this many points along the chosen route so Google follows it.
MAX_HANDOFF_WAYPOINTS: int = int(os.environ.get("MAX_HANDOFF_WAYPOINTS", 3))
GOOGLE_MAPS_DIR_URL: str = "https://www.google.com/maps/dir/"
DEFAULT_TRAVEL_MODE: str = "driving"
ALLOWED_TRAVEL_MODES: tuple = ("driving", "walking", "bicycling", "transit")

# =============================================================================
# PHASE 2 — toy network, travel-time model, router, CO2
# =============================================================================

# --- Toy network: one corridor (origin -> destination) with parallel routes --
# Flows and capacities are in vehicles per hour (veh/h) over a 1-hour window.
# `background_flow` = traffic that does NOT use our app.
# `waypoint` = one point that forces Google Maps onto this route (approximate,
#  check on a map and edit for your city).
TOY_NETWORK: dict = {
    "origin": {"name": "Mississauga City Centre", "lat": 43.5931, "lng": -79.6424},
    "destination": {"name": "Union Station", "lat": 43.6453, "lng": -79.3806},
    "routes": [
        {"id": "A", "name": "Highway (QEW / Gardiner)", "road_type": "highway",
         "length_km": 28.0, "free_flow_min": 22.0, "capacity_vph": 3000,
         "background_flow": 2600, "waypoint": {"lat": 43.6305, "lng": -79.4770}},
        {"id": "B", "name": "Lake Shore Blvd W", "road_type": "arterial",
         "length_km": 27.0, "free_flow_min": 26.0, "capacity_vph": 1500,
         "background_flow": 900, "waypoint": {"lat": 43.5935, "lng": -79.5380}},
        {"id": "C", "name": "Dundas St W", "road_type": "arterial", "cyclist_route": True,
         "length_km": 30.0, "free_flow_min": 28.0, "capacity_vph": 1400,
         "background_flow": 700, "waypoint": {"lat": 43.6440, "lng": -79.5250}},
        {"id": "D", "name": "Residential cut-through (Bloor West side streets)",
         "road_type": "residential", "school_zone": True,
         "length_km": 24.0, "free_flow_min": 28.0, "capacity_vph": 500,
         "background_flow": 150, "waypoint": {"lat": 43.6555, "lng": -79.4895}},
    ],
}

# --- Travel time model: BPR (Bureau of Public Roads) volume-delay function ---
#   t = t_free * (1 + BPR_ALPHA * (flow / capacity) ** BPR_BETA)
BPR_ALPHA: float = 0.15
BPR_BETA: float = 4.0

# Each app request adds this many veh/h to its route (1 driver = 1 vehicle in the hour).
VEHICLES_PER_REQUEST: float = 1.0

# --- Fairness cap -------------------------------------------------------------
# A driver only gets a route with time <= (1 + epsilon) * fastest route time.
EPSILON_DEFAULT: float = 0.05
EPSILON_MAX: float = 1.0     # reject silly values (> 100% slower)

# --- Road suitability (requirement 5, Phase 4) ---------------------------------
# Each road has: road_type, school_zone (bool), cyclist_route (bool).
# penalty_factor : multiplies the road's cost in OUR optimisation (1.0 = no penalty).
# max_app_vehicles: hard cap on extra through-traffic WE may send there, in cars/hour
#                   (None = no cap; 0 = none at all).
# Rules that apply to one road are combined: penalties multiply, the lowest cap wins.
ROAD_TYPE_RULES: dict = {
    "highway":     {"penalty_factor": 1.0, "max_app_vehicles": None},
    "arterial":    {"penalty_factor": 1.0, "max_app_vehicles": None},
    "residential": {"penalty_factor": 3.0, "max_app_vehicles": 30},
    "school_zone": {"penalty_factor": 5.0, "max_app_vehicles": 0},
    "cycling":     {"penalty_factor": 3.0, "max_app_vehicles": 20},
}
# School zones count only around school start and end, on weekdays.
SCHOOL_ZONE_RULE: dict = {
    "penalty_factor": 5.0,
    "max_app_vehicles": 0,
    "windows": (("07:00", "09:00"), ("14:00", "16:00")),
    "weekdays_only": True,
}
# Roads that are signed cycling routes (bike lanes, sharrows): extra cars are less welcome.
CYCLIST_ROUTE_RULE: dict = {"penalty_factor": 1.5, "max_app_vehicles": None}
# Clock for the practice network (Phase 2 dashboard). None = no school-hours rules.
PRACTICE_CLOCK: dict = {"day": "weekday", "time": "08:00"}

# --- CO2 emission factor by average speed (g CO2 per vehicle-km) -------------
# Simple, explainable U-shape: stop-and-go and very high speeds emit more.
# Rough values for an average gasoline car; replace with COPERT/MOVES data later.
# Points (speed km/h, grams per km); values in between are linearly interpolated.
CO2_G_PER_KM_BY_SPEED: list = [
    (5, 450.0),
    (15, 320.0),
    (30, 240.0),
    (50, 190.0),
    (80, 165.0),
    (100, 170.0),
    (130, 200.0),
]

# --- Router objective ----------------------------------------------------------
# Our router minimises:  extra vehicle-minutes  +  CO2_WEIGHT_MIN_PER_KG * extra kg CO2
# 0.6 min per kg ~= carbon cost (~$190/tonne) divided by value of time (~$20/hour).
# Set to 0 to optimise travel time only.
CO2_WEIGHT_MIN_PER_KG: float = 0.6

# =============================================================================
# PHASE 3 — synthetic demand, forecasting, predictive routing
# =============================================================================
STEP_MIN: int = 5                          # time step of all time series

# Minutes from the origin until a driver reaches each route's bottleneck.
# The predictive router looks at the forecast for THAT moment.
BOTTLENECK_OFFSET_MIN: dict = {"A": 10, "B": 10, "C": 15, "D": 10}

# --- Synthetic demand (background traffic, vehicles entering each route) -----
# Shapes are in vehicles/hour so they can later be calibrated with real
# City of Toronto turning-movement counts (replace these numbers per route).
DEMAND: dict = {
    "start": "2026-11-02",                 # a Monday; data starts at 00:00
    "weeks": 4,
    "seed": 42,
    "routes": {   # base = all-day level; am/pm = extra vehicles/hour at the peak
        "A": {"base_vph": 700, "am_peak_vph": 1500, "pm_peak_vph": 1700},
        "B": {"base_vph": 300, "am_peak_vph": 550, "pm_peak_vph": 600},
        "C": {"base_vph": 250, "am_peak_vph": 400, "pm_peak_vph": 450},
        "D": {"base_vph": 40, "am_peak_vph": 80, "pm_peak_vph": 90},
    },
    "night_factor": 0.25,                  # base level between 23:00 and 05:00
    "am_peak_hour": 8.0, "am_width_h": 1.0,   # Gaussian centre and spread (hours)
    "pm_peak_hour": 17.25, "pm_width_h": 1.2,
    "weekend_factor": 0.55,                # weekend: no rush hours, a midday bump
    "weekend_peak_hour": 13.5, "weekend_width_h": 2.5, "weekend_peak_share": 0.6,
    "noise_sd": 0.08,                      # random +-8% per 5-min step
    # Random "event surges" (games, concerts...). They are scheduled, so the
    # forecaster is allowed to see the event flag in advance.
    "events_per_week": 5,
    "event_route_weights": {"A": 0.6, "B": 0.2, "C": 0.2, "D": 0.0},
    "event_vehicles": (250, 450),          # extra vehicles in total per event
    "event_duration_min": (15, 30),
    "event_start_hours": (10, 21),         # events start between 10:00 and 21:00
}

# --- Forecasting ---------------------------------------------------------------
FORECAST_HORIZONS_MIN: tuple = (10, 20)
FORECAST_LAGS: int = 6                     # use the last 6 observations (30 min)
FORECAST_TRAIN_WEEKS: int = 3              # train on weeks 1-3, test on week 4
FORECAST_MODEL_PARAMS: dict = {"max_iter": 300, "learning_rate": 0.05,
                               "max_leaf_nodes": 31, "random_state": 0}

# --- Reactive vs predictive experiment ----------------------------------------
EXPERIMENT: dict = {
    "day_offset": 23,                      # day 23 = Wednesday of the test week
    "window": ("16:00", "19:00"),
    "surge": {"route": "A", "start": "17:00", "duration_min": 20, "vehicles": 400},
    "app_drivers_per_step": 40,            # app users asking for a route every 5 min
    "epsilon": 0.10,
}
OUTPUT_DIR: str = os.environ.get("OUTPUT_DIR", "outputs")

# =============================================================================
# ANY-TRIP MODE (Option A) — real OSRM routes, estimated capacity, simulated traffic
# =============================================================================
# OSRM gives the speed of every small road piece. We guess the road type from
# that speed (OSRM's car speeds come from the OpenStreetMap road type and speed
# limit), then use typical values for that road type.
# Checked top to bottom: first row whose min_speed_kmh <= speed wins.
#   capacity_vph : cars/hour one direction can carry (lanes x per-lane capacity)
#   peak_vc      : how full it usually is at the peak of rush hour (flow / capacity)
#   penalty      : cost multiplier in OUR router (keeps through-traffic out)
#   max_app_vph  : most app cars/hour we may add (None = no limit)
TRIP_ROAD_CLASSES: list = [
    {"name": "highway",   "min_speed_kmh": 70, "capacity_vph": 5400, "peak_vc": 0.90,
     "penalty": 1.0, "max_app_vph": None},
    {"name": "arterial",  "min_speed_kmh": 45, "capacity_vph": 1800, "peak_vc": 0.80,
     "penalty": 1.0, "max_app_vph": None},
    {"name": "collector", "min_speed_kmh": 32, "capacity_vph": 900, "peak_vc": 0.60,
     "penalty": 1.5, "max_app_vph": None},
    {"name": "local",     "min_speed_kmh": 0, "capacity_vph": 500, "peak_vc": 0.30,
     "penalty": 3.0, "max_app_vph": 60},
]
# Local streets this close to the start or end are the driver's own access
# streets: no penalty or cap there (everyone has to use them).
TRIP_ACCESS_KM: float = 1.0
# A group of n drivers making the same trip leaves over this many minutes.
TRIP_GROUP_WINDOW_MIN: int = 15
# Reference dates used for "weekday" / "weekend" time-of-day profiles.
TRIP_REFERENCE_DAY: dict = {"weekday": "2026-11-04", "weekend": "2026-11-07"}
TRIP_MAX_GROUP: int = 1000

# --- More route choices (OSRM often returns only 1-2) -------------------------
# If OSRM gives fewer than TRIP_TARGET_ROUTES, we ask for extra routes forced
# through "via points" to the left/right of the straight start->end line.
# A new route is kept only if it is a sensible, different choice.
TRIP_TARGET_ROUTES: int = 3
TRIP_VIA_OFFSETS: tuple = (          # (position along the trip 0..1, sideways as share of trip length)
    (0.5, 0.10), (0.5, -0.10),       # close by first: in a city grid the next main street is near
    (0.4, 0.15), (0.6, -0.15), (0.6, 0.15), (0.4, -0.15),
    (0.5, 0.30), (0.5, -0.30),
)
TRIP_VIA_MAX_REQUESTS: int = 9       # be polite to the free OSRM server
TRIP_VIA_SIDE_KM: tuple = (0.6, 8.0) # sideways distance is kept between these (km)
TRIP_VIA_MAX_STRETCH: float = 0.50   # at most 50% slower (no traffic) than the fastest route
TRIP_VIA_MAX_SHARED: float = 0.70    # must not share more than 70% of its length with another route
                                     # (the first/last TRIP_ACCESS_KM are not counted: all routes share them)
TRIP_TRY_AVOID_HIGHWAY: bool = False # extra try with highways excluded. The public OSRM server
                                     # does not support this ("Exclude flag combination is not
                                     # supported"); turn on only with your own OSRM server.
OSRM_REQUEST_GAP_S: float = 0.6      # pause between requests to the public OSRM server
OSRM_RETRY_WAIT_S: float = 2.0       # after a failed request (server busy), wait longer, try once more
TRIP_VIA_TIMEOUT_S: float = 5.0      # one side-point request may take at most this long
TRIP_VIA_PARALLEL: int = 3           # side-point requests sent at the same time
TRIP_SEARCH_BUDGET_S: float = 8.0    # stop asking for side-point routes after this many seconds
                                     # (our own OSM search keeps going in the background)

# Never just one route: if the strict search above finds too few, we
#  1. accept the candidates we already got with looser rules, then
#  2. search the real OpenStreetMap roads ourselves (OSMnx, downloaded once per trip area).
TRIP_MIN_ROUTES: int = 3              # keep going until we have at least this many
TRIP_RELAXED_STRETCH: float = 1.00    # looser rule: up to 2x the fastest time (fairness ε still protects drivers)
TRIP_RELAXED_SHARED: float = 0.85     # looser rule: may share up to 85% with another route
TRIP_OSM_FALLBACK: bool = os.environ.get("TRIP_OSM_FALLBACK", "1") != "0"
TRIP_OSM_LOCAL_M: int = 1500          # all small streets within this distance of the start and the end
TRIP_OSM_MARGIN_KM: float = 2.0       # main roads in the trip's box plus this margin
TRIP_OSM_MAX_KM: float = 60.0         # skip the download for very long trips (too big)
TRIP_OSM_WAIT_S: float = 2.0          # wait this long for our own search; after that the page gets the
                                      # routes we have and the extra ones appear a bit later
TRIP_OSM_YEN_CANDIDATES: int = 12     # our own search: fewer k-shortest tries (big graph), more penalty rounds

# --- Traffic alert on the map page (routing/traffic_alert.py) ---------------
TRIP_ALERT_HORIZON_MIN: int = 60      # look at traffic the driver meets in the next hour
TRIP_JAM_VC: float = 1.0              # a main road at least this full (cars / capacity) = jam
TRIP_JAM_DELAY_SHARE: float = 0.20    # ... or the whole route at least 20% slower than with no traffic
TRIP_JAM_MIN_LOSS_MIN: float = 2.0    # ... and the driver loses at least this many minutes
TRIP_AVOID_MAX_EXTRA_MIN: float = 3.0 # recommend the clear route only if at most this much slower

# --- ESP32 sensors: temperature, humidity, water level (sensors/) -------------
DEVICE_KEY: str = os.environ.get("DEVICE_KEY", "")   # if set, the ESP32 must send it (header X-Device-Key)
SENSOR_STALE_S: int = 120             # a reading older than this is ignored (sensor off?)
SENSOR_HISTORY: int = 360             # readings kept per sensor (1 hour at one per 10 s)
WATER_RAW_DRY: int = 0                # raw value (0-4095) of the water sensor when dry ...
WATER_RAW_WET: int = 2000             # ... and when fully under water (measure yours, see the sketch)
FLOOD_WARN_PCT: float = 40.0          # water level from here: "flood warning"
FLOOD_PCT: float = 70.0               # water level from here: road flooded, routes avoid it
ICE_TEMP_C: float = 2.0               # at or below this temperature ...
ICE_HUMIDITY_PCT: float = 80.0        # ... and this humidity: "icy roads possible"
CAPACITY_FACTOR_WET: float = 0.90     # wet roads: 10% fewer cars per hour get through
CAPACITY_FACTOR_FLOODED: float = 0.75 # flooding: 25% fewer
CAPACITY_FACTOR_ICE: float = 0.80     # icy: 20% fewer

# --- "Drivers making this trip": automatic estimate ---------------------------
# Simulated cars passing the busiest point of the fastest route during the next
# TRIP_GROUP_WINDOW_MIN minutes, times the share we assume uses our app.
TRIP_APP_SHARE: float = 0.15
TRIP_GROUP_AUTO_RANGE: tuple = (10, 1000)

# --- Where the start / end really are (snapping) ------------------------------
# OSRM moves each point to the nearest road. Warn when that road is a ramp or
# highway, has no name (driveway, parking lot, service road) or is far away.
SNAP_WARN_DISTANCE_M: float = 100.0
SNAP_WARN_ROAD_WORDS: tuple = ("ramp", "parkway", "expressway", "highway", "hwy", "freeway",
                               "qew", "dvp", "gardiner", "401", "403", "404", "407", "427",
                               "collectors", "express")

# =============================================================================
# PHASE 5 — real road network (OSMnx), calibration, SUMO validation
# =============================================================================
DATA_DIR: str = os.environ.get("DATA_DIR", "data")
# On Vercel (and similar hosts) the project folder is read-only: write downloads to /tmp.
ON_VERCEL: bool = bool(os.environ.get("VERCEL"))
TRIP_GRAPH_DIR: str = os.environ.get("TRIP_GRAPH_DIR", "/tmp/trip_graphs" if ON_VERCEL
                                     else os.path.join(DATA_DIR, "trip_graphs"))
OSMNX_CACHE_DIR: str = os.environ.get("OSMNX_CACHE_DIR", "/tmp/osmnx_cache" if ON_VERCEL else "cache")

# Real corridors (downloaded once with OSMnx, then cached in DATA_DIR).
CORRIDORS: dict = {
    "highpark_union": {
        "title": "High Park → Union Station (Toronto)",
        "origin": {"lat": 43.6540, "lng": -79.4666, "label": "High Park Station (Bloor St W)"},
        "destination": {"lat": 43.6453, "lng": -79.3806, "label": "Union Station"},
        "margin_km": 1.5,            # extra map around the start/end box
    },
    "waterloo": {
        "title": "University of Waterloo → Fairview Park Mall (Kitchener)",
        "origin": {"lat": 43.4723, "lng": -80.5449, "label": "University of Waterloo"},
        "destination": {"lat": 43.4241, "lng": -80.4389, "label": "Fairview Park Mall"},
        "margin_km": 2.0,
    },
}
DEFAULT_CORRIDOR: str = "highpark_union"
CORRIDOR_K: int = 4                  # how many alternative routes we want
CORRIDOR_YEN_CANDIDATES: int = 60    # k-shortest (Yen) paths checked before the penalty method
CORRIDOR_PENALTY_FACTOR: float = 1.4 # penalty method: used roads cost x1.4 next round
CORRIDOR_PENALTY_ROUNDS: int = 15

# OpenStreetMap "highway" tag -> our road class
OSM_HIGHWAY_CLASS: dict = {
    "motorway": "highway", "motorway_link": "highway", "trunk": "highway", "trunk_link": "highway",
    "primary": "arterial", "primary_link": "arterial", "secondary": "arterial", "secondary_link": "arterial",
    "tertiary": "collector", "tertiary_link": "collector",
    "residential": "local", "unclassified": "local", "living_street": "local", "service": "local",
    "road": "local",
}
# Capacity per lane (cars/hour, one direction). City streets have traffic lights,
# so they carry less per lane than a freeway.
CAPACITY_PER_LANE: dict = {"highway": 1900, "arterial": 800, "collector": 700, "local": 500}
DEFAULT_LANES: dict = {"highway": 3, "arterial": 2, "collector": 1, "local": 1}  # per direction

# Demand calibration from counts (see prediction/calibration.py): set this env var
# to the JSON file it writes, to use the calibrated rush-hour shape.
DEMAND_CALIBRATION: str = os.environ.get("DEMAND_CALIBRATION", "")

# SUMO validation
SUMO_FLOW_SHARES: tuple = (0.3, 0.6, 0.9, 1.1)   # flow as a share of the route's narrowest capacity
SUMO_SIM_SECONDS: int = 3600

# Use a calibrated demand shape if DEMAND_CALIBRATION points to one (Phase 5).
if DEMAND_CALIBRATION and os.path.exists(DEMAND_CALIBRATION):
    import json as _json
    from prediction.calibration import apply_calibration as _apply
    DEMAND = _apply(DEMAND, _json.loads(open(DEMAND_CALIBRATION).read()))

# --- Web server --------------------------------------------------------------
HOST: str = os.environ.get("HOST", "127.0.0.1")
PORT: int = int(os.environ.get("PORT", 5000))
DEBUG: bool = os.environ.get("FLASK_DEBUG", "1") == "1"
