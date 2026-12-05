# Collective Routing

A coordination layer that splits groups of drivers across alternative routes to
minimise **total** travel time and CO2 (the "system optimum"), with a fairness cap
so that no driver gets an unreasonable detour. Turn-by-turn navigation is handed
off to Google Maps with a normal (free) link.

**Free by default:** no API key and no credit card needed.

| Job | Free service used | Optional paid alternative |
|---|---|---|
| Map on the page | Leaflet + OpenStreetMap tiles | — |
| Route alternatives | OSRM (OpenStreetMap routing) | Google Routes API (live traffic) |
| Typing an address | Nominatim (OpenStreetMap geocoder) | — |
| Turn-by-turn navigation | Google Maps link (free, no key) | — |

## Project layout

```
config.py              ALL tunable numbers: network, capacities, epsilon, CO2 curve, services
api/
  app.py               FastAPI server (Phase 2 API + dashboard, Phase 1 map)
  schemas.py           request/response models (validation)
  static/dashboard.html  Phase 2 dashboard (Chart.js)
  static/predict.html    Phase 3 prediction page (Chart.js)
  prediction_service.py  Phase 3 data for the web page (forecast + experiment as JSON)
  trip_service.py        Any-trip mode: OSRM routes (cached) -> road model -> group plan
  networks.py            which network the Dashboard/Prediction pages use: practice or your trip
  static/network-switch.js  the "Practice / My trip" switch on both pages
  templates/index.html   Phase 1 real map (Leaflet + OpenStreetMap)
network/model.py       toy network, BPR travel time, CO2, totals
network/trip_network.py  any-trip road model: road pieces, road type, capacity, simulated traffic
routing/
  assign.py            OUR router (capacity-aware, fairness cap, self-aware) + baselines
  handoff.py           build "Navigate in Google Maps" links
  osrm_routes.py, google_routes.py, providers.py, geocode.py, polyline.py   (Phase 1, real map)
  predictive.py        Phase 3: same rule, but on flows PREDICTED for arrival time
  trip_router.py       Any-trip mode: same rules on real routes made of road pieces
  alternatives.py      finds extra routes through side "via points" when OSRM gives fewer than 3
network/suitability.py Phase 4: road type, school zone hours, cycling routes -> penalty + cap
network/osm_corridor.py Phase 5: real OSMnx corridor -> road classes, lanes, capacity, diverse routes
sim/
  engine.py            Phase 2: runs drivers through 3 strategies side by side
  trip_engine.py       the same, on your trip's real routes (Dashboard "My trip")
  demand.py            Phase 3: synthetic 4-week demand (rush hours, weekends, events)
  experiment.py        Phase 3: reactive vs predictive routing during an event surge
  suitability_experiment.py  Phase 4: selfish floods shortcut D, ours keeps it under the cap
  corridor_charts.py   Phase 5: strategy comparison, fairness curve, adoption curve
  sumo_validation.py   Phase 5 (optional): our BPR times and CO2 vs the SUMO simulator
prediction/calibration.py  Phase 5: fit the rush-hour shape to City of Toronto counts
data/                  downloaded corridors (created by network/osm_corridor.py)
prediction/            Phase 3: features, baselines, gradient-boosting model, evaluation
outputs/               charts and CSV results (created by the Phase 3 scripts)
tests/                 pytest tests
```

---

## How to run Phase 1

**What Phase 1 does:** a website with an OpenStreetMap map. You type a start and an
end (an address, or "lat, lng"), or click the map twice. The Python server finds the
alternative driving routes. The page draws them in different colours with their time
and distance, and how much slower each one is than the fastest route. Each route has a
**Navigate in Google Maps** link that opens Google Maps on *that exact route*:
we add up to 3 waypoints taken from the route.

### 1. Install and start (no key needed)
```bash
cd collective-routing
python3.11 -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m api.app
```
Open <http://127.0.0.1:5000/map>. You need an internet connection, because the map and
routes come from the free online services.

Optional settings (environment variables, see `config.py`):
`MAP_CENTER_LAT`, `MAP_CENTER_LNG`, `MAP_DEFAULT_ZOOM`, `GEOCODE_COUNTRY_CODES`
(default `ca`), `OSRM_BASE_URL`, `MAX_HANDOFF_WAYPOINTS`, `PORT`.

### 2. (Optional) Use Google for live-traffic times
Only if you have a Google Cloud key with the **Routes API** enabled:
```bash
export GOOGLE_MAPS_API_KEY="AIza..."      # Windows PowerShell: $env:GOOGLE_MAPS_API_KEY="AIza..."
python -m api.app
```
When a key is set, route times come from Google (with traffic). The map stays OpenStreetMap.
To force the free service even with a key, set `ROUTING_PROVIDER=osrm`.

### 3. Run the tests
```bash
pytest -q
```
The tests need no key and no internet: all web services are faked.

### API (Phase 1)
| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/map` | — | the map page |
| GET | `/api/health` | — | `{status, phase, routing_provider}` |
| POST | `/api/routes` | `{"origin": "address" or "lat, lng" or {"lat","lng"}, "destination": …}` | `{provider, has_traffic, routes: [{id, summary, distance_m, duration_s, free_flow_duration_s, path, maps_url}]}`, fastest first |
| POST | `/api/handoff` | `{"path": [[lat,lng], …], "travel_mode": "driving"}` | `{"url": "https://www.google.com/maps/dir/?api=1&…"}` |

### Known limitations of Phase 1
- **No live traffic with the free version:** OSRM times assume normal speeds. Traffic
  prediction is a later phase. Google times (optional) are for "now", not predicted.
- No route assignment, capacity, fairness cap (epsilon) or CO2 yet. The page only *shows* the alternatives.
- OSRM often returns only 1–2 alternatives, especially for short trips.
- The public OSRM and Nominatim servers are for light use only (about 1 request per second).
  That's fine for a demo. For heavy use or simulations, run your own OSRM server and set `OSRM_BASE_URL`.
- Hand-off uses up to 3 sampled waypoints (the limit on mobile). Google Maps may still pick a
  slightly different path between two waypoints.

---

## How to run Phase 2

**What Phase 2 does:** the coordination layer, on a **toy network**: one corridor
(Mississauga City Centre → Union Station) with 4 parallel routes: a highway, two
arterials and a residential cut-through. The numbers are made up but realistic, and all of
them are in `config.py`. State is kept in memory.

### Start
```bash
pip install -r requirements.txt
python -m api.app              # or: uvicorn api.app:app --reload --port 5000
```
- Dashboard: <http://127.0.0.1:5000/>
- Interactive API docs (try every endpoint in the browser): <http://127.0.0.1:5000/docs>
- Phase 1 real map: <http://127.0.0.1:5000/map>

On the dashboard, click **Run batch** (900 drivers, ε = 0.10, 60% adoption), then
use **Get my route** to add single drivers. The charts refresh every 2 seconds.

### Tests
```bash
pytest -q
```

### How the router decides (simple and explainable)
For each new driver, using the flows **including everyone we already assigned**:
1. **Travel time** on each route uses the BPR formula `t = t_free × (1 + 0.15 × (flow/capacity)^4)`.
   Low-capacity roads slow down fast, so they get few extra drivers.
2. **Road suitability:** a route whose road-type cap is full (residential: 30 app drivers,
   school zone: 0) is not allowed.
3. **Fairness cap:** only routes with `time ≤ (1 + ε) × fastest allowed route` are allowed.
4. Among the allowed routes, pick the one that adds the **least total cost for everybody**:
   the extra vehicle-minutes (your own time + the delay you cause others) plus
   `0.6 × extra kg CO2`, multiplied by the road-type penalty (residential ×3).

With ε = 0 this is exactly the selfish choice.

### Baselines (run on the same drivers, side by side)
- **Selfish:** everyone takes their own fastest route (what Google Maps and Waze do).
- **Naive:** app users alternate between the fastest and the 2nd-best route.
- **Ours:** app users follow our router. Drivers without the app are selfish in every strategy.

`adoption` = share of drivers using the app. It is applied evenly and without randomness,
so results are repeatable.

### Endpoints (Phase 2)
| Method | Path | Body | Returns |
|---|---|---|---|
| POST | `/route_request` | `{driver_id, origin, destination, epsilon}` | `{route, route_name, expected_time_min, fastest_time_min, delay_vs_fastest_min, reason, google_maps_url}` |
| GET | `/state` | — | per-route flows and times (ours + selfish), metrics for all 3 strategies |
| POST | `/reset` | — | clears all drivers |
| POST | `/simulate_batch` | `{n_drivers, epsilon, adoption}` | metrics: total vehicle-hours, CO2, split, avg/max delay, residential cars, savings vs selfish |

`origin` and `destination` must be the toy network's names (`Mississauga City Centre`, `Union Station`).
`google_maps_url` adds **1 waypoint per route** (in `config.TOY_NETWORK`) so Google Maps follows that route.
A repeated `driver_id` returns 409, so the same driver is never counted twice.

### Example results (900 drivers, 60% adoption)
| ε | Vehicle-hours saved vs selfish | CO2 saved | Worst app-driver delay |
|---|---|---|---|
| 0.05 | 1.2% | 0.4% | 5.0% |
| 0.10 | 1.7% | 0.7% | 10.0% |
| 0.20 | 2.8% | 0.7% | 15.3% |

Savings are measured on **all** traffic in the corridor, including the 4,350 vehicles/hour of
background traffic we don't control. That's why the percentages look small. A bigger ε gives bigger
savings, but some drivers wait longer: this is the trade-off to show.

### Known limitations of Phase 2
- Toy network: one origin/destination pair, parallel routes that don't share roads, a static 1-hour
  window (drivers are added, never leave). The waypoints are approximate.
- Greedy, one driver at a time. It does not re-plan drivers who were already assigned.
- Uses current flows only. Prediction comes in Phase 3.
- The CO2 curve and the CO2 weight are rough placeholders (see `config.py`).
- "Delay" is measured against the fastest **main road** (highway or arterial). We never
  promise a residential cut-through.
- State is in memory: restarting the server or calling `/reset` clears it. Use a single server process.

---

## How to run Phase 3

**What Phase 3 does:** it predicts traffic 10–20 minutes ahead and routes drivers with
that prediction.

1. **Synthetic demand** (`sim/demand.py`): 4 weeks of vehicles entering each route, in
   5-minute steps. It has morning and evening rush hours on weekdays, a midday bump on weekends,
   ±8% noise and 20 random **event surges** (scheduled, e.g. games or concerts, mostly toward route A).
   Every shape number is in `config.DEMAND`, so you can calibrate it later with real City of
   Toronto turning-movement counts.
2. **Forecasting** (`prediction/`): predicts each route's inflow 10 and 20 minutes ahead.
   Trained on weeks 1–3 and tested on week 4.
   - Baselines: *same time last week*, *historical average for that time slot*, and *no change*.
   - Model: gradient boosting (scikit-learn `HistGradientBoostingRegressor`, the same idea as LightGBM).
     It predicts the **deviation from the normal level for that slot**, using the time of day,
     the day of the week, the last 6 observations (30 min), the known event flag and the value one week ago.
     One model is shared by all routes, so it learns what a surge looks like from every route.
3. **Predictive router** (`routing/predictive.py`): same decision rule as Phase 2, but route *r*
   is judged at the moment the driver gets there (`config.BOTTLENECK_OFFSET_MIN`):
   **predicted background flow + our own drivers already heading there**.
4. **Experiment** (`sim/experiment.py`): a Wednesday evening in the test week with a scheduled
   surge of +400 vehicles toward route A at 17:00 for 20 minutes. 40 app users leave every
   5 minutes. It compares 3 ways of routing them: **selfish** (fastest right now), **reactive**
   (our router, current flows) and **predictive** (our router, predicted flows).
   Reactive and predictive both count their own drivers, so the only difference is the forecast.

### Run: website
```bash
pip install -r requirements.txt
python -m api.app
```
Open <http://127.0.0.1:5000/predict>. The first visit trains the model, which takes about 1 second.
- **Reactive vs predictive:** choose the day, the route, the surge time, the number of extra cars, ε and the number of app
  drivers, then click **Run experiment**. You get the headline ("predictive starts diverting at
  16:50, 10 min before route A jams"), summary tiles, a table and 2 charts.
- **Forecast vs actual:** choose the route, 10 or 20 minutes ahead, and a test day. You see the forecast vs actual chart and the MAE table.

New endpoints (also in `/docs`):
| Method | Path | Returns |
|---|---|---|
| GET | `/predict` | the Phase 3 page |
| GET | `/forecast/days` | test-week days and how many events each has |
| GET | `/forecast/metrics` | MAE of the model and the baselines (cars/hour) |
| GET | `/forecast/series?route=A&horizon=20&day_offset=24` | actual vs forecasts for one day |
| POST | `/experiment` | `{day_offset, surge_route, surge_start, surge_vehicles, surge_duration_min, epsilon, app_drivers_per_step}` → results for selfish, reactive and predictive |

### Run: command line (saves PNG/CSV in `outputs/`)
```bash
python -m prediction.evaluate        # MAE table + outputs/forecast_vs_actual.png
python -m sim.experiment             # key chart: outputs/reactive_vs_predictive.png
python -m sim.experiment --sweep     # same test on 4 days x 4 surge times
pytest -q
```
Each command takes a few seconds.

### Results
**Forecast error (MAE, vehicles/hour, test week, average over routes):**

| Method | +10 min | +20 min | +10 min, during surges | +20 min, during surges |
|---|---|---|---|---|
| **Gradient boosting (ours)** | **25.2** | **24.9** | **619** | **623** |
| Historical average for slot | 26.7 | 26.7 | 1,301 | 1,301 |
| Same time last week | 36.4 | 36.4 | 1,308 | 1,308 |
| No change | 39.3 | 51.6 | 811 | 1,234 |

On normal days the model is only slightly better than the historical average, because the
synthetic data is mostly "average plus random noise". During surges it **halves the error**,
thanks to the known event flag and the recent observations.

**Reactive vs predictive (surge on route A at 17:00):**

| | Vehicle-hours (all traffic) | App driver avg trip | Worst app-driver delay | Route A peak | Minutes route A is jammed |
|---|---|---|---|---|---|
| Selfish | 5,539 | 25.1 min | 15.3 min | 32.1 min | 20 |
| Reactive | 5,515 | 24.7 min | 6.3 min | 32.1 min | 20 |
| **Predictive** | **5,482** | **24.2 min** | **4.0 min** | **29.2 min** | **15** |

The predictive router starts moving drivers off route A at **16:50**, 10 minutes before the
surge reaches it. The reactive router only reacts at 17:00, so its drivers reach A at 17:10,
in the middle of the jam. It then keeps diverting after the surge has ended. With `--sweep`,
predictive beats reactive in **16 of 16** day/time combinations.

### Known limitations of Phase 3
- The data is synthetic. The model looks good partly because the surges are scheduled and
  flagged. Unannounced incidents (crashes) would be much harder to predict.
- The size of an event is unknown to the model (it only sees the flag), so surge forecasts are
  still about 600 veh/h off on average.
- The fairness cap (ε) is checked against **predicted** times. When the forecast is wrong, a
  driver's real delay can be a bit bigger than ε (worst case 4.0 min in the experiment).
- Simple traffic model: each route has one bottleneck reached after a fixed number of minutes,
  and there are no queues carrying over from one 5-minute step to the next.
- The Phase 2 API and dashboard still use current flows. The predictive router is used in the
  experiment only.

---

## Any-trip mode (map page)

Phases 2 and 3 work on a hand-made practice network (one trip). The **map page** now does the
same thing for **any start and end** you type or click.

### How it works
1. OSRM (free, OpenStreetMap) returns 2–3 real alternative routes, broken into small
   **road pieces** (between OpenStreetMap nodes) with length and speed.
2. Pieces used by several routes are merged, so a shared road gets busier for **every**
   route that uses it (no double counting).
3. **Road type is guessed from speed** (OSRM's speeds come from OpenStreetMap road type and
   speed limit), then typical values are used (`config.TRIP_ROAD_CLASSES`):

   | Road type | Speed | Capacity (cars/h) | Fullness at rush-hour peak | Our penalty | App cap |
   |---|---|---|---|---|---|
   | highway | ≥ 70 km/h | 5,400 | 90% | 1× | none |
   | arterial | 45–70 | 1,800 | 80% | 1× | none |
   | collector | 32–45 | 900 | 60% | 1.5× | none |
   | local | < 32 | 500 | 30% | 3× | 60 cars/h |

   Local streets within 1 km of the start or end are the driver's **own access streets**:
   no penalty or cap there. Group cars are not added there either, because a group of similar trips
   starts from many different nearby streets.
4. **Simulated traffic** = capacity × rush-hour fullness × the Phase 3 time-of-day shape
   (weekday or weekend). "When you get there" uses the time each road piece is reached.
5. A **group** of drivers making this trip within 15 minutes is planned three ways (selfish,
   reactive, predictive), with the Phase 2/3 rules: fairness cap ε, road-type caps and
   penalties, least extra delay + CO₂ for everyone, counting our own drivers.
6. Optional **event surge**: extra cars per hour on the main roads used only by one route,
   from a start time for some minutes (a scheduled event, so the predictive router knows about it).

### Run
```bash
python -m api.app        # then open http://127.0.0.1:5000/map
```
Type a start and end (or click the map twice), choose weekday/weekend, departure time, ε and
group size, then click **Plan trip**. After the first plan, changing any setting re-plans
automatically. Routes are cached on the server, so OSRM is asked only once per trip.

You get:
- "Your route (next driver)" with a Google Maps link
- for each route: time now vs when you get there, road-type mix, narrowest part, our split vs selfish
- a group table: split, average trip, worst delay, extra vehicle-hours and CO₂ caused for everyone

Endpoint: `POST /trip/plan` with `{origin, destination, day, depart, epsilon, group_size, surge?}`
(see `/docs`).

### Known limitations
- **Traffic is simulated.** Roads, lengths and speeds are real (OpenStreetMap). Capacities are
  estimates from road type, and lanes are not known.
- Road type is guessed from speed, so a residential street with a 40 km/h limit may count as a "collector".
- The predictive forecast here is the time-of-day pattern plus the scheduled surge, so it is
  "perfect" inside the simulation. The machine-learning model from Phase 3 is trained only on the practice network.
- One trip at a time: other trips' drivers appear only as simulated background traffic.
  A whole-city network with many trips at once is Option B (future work).
- The public OSRM server is for light use only. Results are cached per trip.

---

## Dashboard and Prediction on "My trip"

Both pages have a switch at the top: **Practice** (Mississauga → Union) or **My trip** (the last trip
you planned on the map page). The pages remember your choice. You can also link to them with
`?network=trip`.

**How to use it:** plan a trip on `/map` first, then open `/` or `/predict` and click **My trip**.
If you plan a new trip on the map, both pages switch to it automatically.

| Page | On "My trip" |
|---|---|
| Dashboard | Same batches, charts and table, on your trip's real routes. Road pieces are shared between routes, and background traffic is simulated for your day and departure time. Each driver adds 1 car/hour for one hour (as in Phase 2). The default batch size is bigger because real highways carry more cars. |
| Prediction | 4 weeks of simulated traffic for **your** routes. The Phase 3 shape is scaled to each route's narrowest part. The forecaster is trained on it, and the surge experiment runs on your routes. The defaults (surge route = fastest, surge 10 min after your departure, its size, app drivers) come from your trip. The first time takes about 7 seconds. |

On "My trip", every endpoint takes `network=trip`: `GET /state?network=trip`, `POST /reset?network=trip`,
`POST /simulate_batch {"network": "trip", ...}`, `POST /route_request {"network": "trip", ...}`,
`GET /forecast/...?network=trip`, `POST /experiment {"network": "trip", ...}`, plus `GET /networks`.
They answer 404 until a trip has been planned on the map.

### Limitations
- Traffic is still **simulated**. The roads are real.
- **Prediction page:** each route is treated as one road with a single bottleneck (its narrowest part,
  or the middle of a long equally-wide stretch). Pieces shared between routes are not modelled there.
  The Dashboard and map pages do model shared pieces.
- "My trip" is the last trip planned on this server. Everyone using the same server shares it,
  which is fine for a demo on one laptop.

---

## Three route choices + where your trip really starts

**More routes.** OSRM usually returns only 1–2 routes, which leaves our router little room to
split drivers. When it gives fewer than `TRIP_TARGET_ROUTES` (3), `routing/alternatives.py` asks for extra
routes that must pass through a **via point** to the left or right of the straight start→end
line (at the middle of the trip, 15–30% of the trip length to the side, then other positions).
A new route is kept only if it is:
- at most **40% slower** than the fastest route without traffic (`TRIP_VIA_MAX_STRETCH`)
- **different**: it shares at most **70%** of its length with each route already found (`TRIP_VIA_MAX_SHARED`)
- **clean**: it never drives the same road piece twice, so no loop or U-turn (OSRM is also told `continue_straight=true`)

At most 6 extra requests are made, with a short pause between them to respect the free server, and the
result is cached per trip. On the map, these routes are labelled **extra route**. On some trips
(rural areas, a river or lake with one bridge) a sensible third route doesn't exist. Then you still get 2.

**Snapping.** A car can't start on grass, so OSRM moves the start and end to the nearest road. The
map shows where the trip really starts and ends (small white circles). It also shows a warning when that road is a
ramp or highway, has no name (driveway, parking lot, service road), or is more than 100 m from
your click (`SNAP_WARN_*` in `config.py`). The fix is to click on a normal street or type an address.

---

## Typing addresses, automatic driver count, route-search report

**Addresses.** Start typing in **From** or **To** (3+ letters): suggestions appear, coming from
Photon, a free OpenStreetMap search made for typing. They're biased to the area shown on the map and limited to
Canada (`GEOCODE_COUNTRY_CODES`). Use ↑/↓ and Enter, or click one. If you press Enter without a suggestion,
the server tries Photon, then Nominatim. Clicking the map still works.
Endpoint: `GET /geocode/suggest?q=...&lat=...&lng=...`.

**App drivers making this trip.** "Estimate automatically" is on by default:
*(simulated cars passing the busiest point of the fastest route in the next 15 min) × 15% app share*
(`TRIP_APP_SHARE`), kept between 10 and 1,000. So it's small at night and large at rush hour. Untick
the box to type your own number. The page shows how the estimate was made.

**Why only 2 routes?** Under the route count, the page now says what happened, e.g.
*"OSRM found 2; we tried 4 extra routes and kept 1 (rejected: 1 too similar, 1 too slow, 1 request error)."*
The extra search tries **the same trip without highways** first, then side via points (1–8 km to the side).
It makes at most 8 requests, keeps routes up to 50% slower, and ignores the first/last 1 km when checking overlap.
If you still see 2 routes, that line tells you why. Loosen `TRIP_VIA_MAX_STRETCH` / `TRIP_VIA_MAX_SHARED`
in `config.py` if needed.

---

## Google Maps hand-off with one point, and seeing the routes we tried

**Google Maps link.** Google Maps links treat every waypoint as a **stop** and snap it to the
nearest address, so 3 sampled points caused detours (e.g. "Unit 2", "684a Christie Street")
and about 10 extra minutes. On the map page and the trip dashboard, each route's link now has **one point
at most**: the middle of the longest stretch that only this route uses (ignoring the first/last 1 km).
If a route has no stretch of its own, it gets no point. Google may still show that point as "stop 1".
Tap *continue* in the app. Google's time uses live traffic, so it can differ from our simulated time.

**Why only 1–2 routes?** Under the route count:
- a grey line says what the extra search did, including the last error message
- tick **Show the routes we tried** to draw every rejected try as a grey dashed line, with a circle
  at its side point. Hover a line or circle to see why it was rejected ("too slow", "too similar",
  "loop / U-turn", "no route", or the error)

The search now tries side points closer to the straight line first (10% of the trip length, at least
0.6 km), because in a city grid the next main street is near.

**Fixes after the first real test (Toronto):**
- Routes through a side point come back from OSRM in two legs. The road piece where the side point lies
  appeared at the end of leg 1 and again at the start of leg 2, which looked like a U-turn, so every
  candidate was rejected as "loop / U-turn". The two halves are now joined into one piece.
- The public OSRM server rejects `exclude=motorway` ("Exclude flag combination is not supported"),
  so the "avoid highways" try is now off (`TRIP_TRY_AVOID_HIGHWAY = False`). Turn it on only with your own OSRM server.
- The automatic driver count now uses the **busiest** road piece of the fastest route, not the narrowest
  (a quiet side street gave far too small numbers, e.g. 10 at 17:00).

---

## How to run Phase 4

**What Phase 4 does:** road suitability. Every road has three attributes:
- `road_type`: highway, arterial or residential
- `school_zone`: true or false. It counts only **7–9 a.m. and 2–4 p.m. on weekdays** (`SCHOOL_ZONE_RULE`)
- `cyclist_route`: true or false (bike lanes)

Each rule gives a **penalty**, which multiplies the road's marginal cost in our router, and a **hard cap**: the most extra
cars/hour **our app** may send there. When several rules apply, penalties multiply and the lowest cap
wins. Everything is in `config.py`:

| Rule | Penalty | Cap for our app |
|---|---|---|
| residential street | ×3 | 30 cars/h |
| school zone, during school hours | ×5 | 0 |
| cycling route | ×1.5 | none |

On the practice network, **D** (Bloor West side streets) is a residential shortcut with a school zone,
and **C** (Dundas) is a cycling route. The time of day is set on the dashboard (default weekday 08:00).
In "any trip" mode, road type comes from speed (local = residential). OpenStreetMap doesn't tell us about
school zones or bike routes through OSRM, so those stay off there. Option B (OSMnx) could read them from map tags.

### Run
```bash
python -m sim.suitability_experiment     # outputs/suitability_D.png (+ _school_hours.png) and .csv
python -m api.app                         # dashboard: "Time of day" + the shortcut-D card
pytest -q
```

### Result: selfish drivers flood D, ours keeps it under the cap
Practice network, everyone uses the app, ε = 0.10, weekday 12:00 (cap 30 cars/h):

| New drivers | Selfish: cars on D | Ours without rules | **Ours with rules** | Ours vs selfish (total time) | Cost of the rules |
|---|---|---|---|---|---|
| 1,000 | 0 | 101 | **0** | −1.5% | +0.8% |
| 1,500 | 113 | 185 | **0** | −0.9% | +2.4% |
| 2,000 | 199 | 252 | **0** | +0.7% | +3.0% |
| 3,000 | 327 | 361 | **30** | +3.6% | +4.9% |

At 08:00 (school hours, cap 0) ours sends **0** cars through D at every traffic level.

What this shows:
- **Selfish drivers (user equilibrium) flood D** once the main roads get busy.
- **Our router without the rules is even worse for D**: D has spare capacity, so pure total-time optimisation
  uses it. That's exactly why the suitability rules are needed.
- **With the rules, D stays at or under its cap.** The cost is 1–5% more total vehicle-hours than without the rules.
  Up to about 1,750 drivers, ours is still faster in total than everyone driving selfishly.

### Dashboard
- **Time of day** (practice network): changing it starts again. At 7–9 and 14–16 the school-zone rule turns on.
- **Route split:** residential routes are **tinted**, with a dashed line at the cap for our app.
- **New cars on residential streets** tile: split into *our app* vs *drivers without the app*. The cap only
  limits our app. Drivers without the app still drive selfishly, so D can carry more than the cap
  when adoption is below 100%.
- **Numbers per route:** a "Rules for our app" column (residential, school zone, cycling route, cap, cost ×).
- **Shortcut D card:** the experiment above for the dashboard's day, time and ε (endpoint `GET /suitability`).

### Known limitations of Phase 4
- The cap limits our drivers only; we can't stop drivers who don't use the app.
- The practice network is still one static hour: the background traffic doesn't change with the time of day there.
  Only the rules do.
- Penalty and cap values are policy choices, not measured numbers. Agree on them with the city.

---

## How to run Phase 5

**What Phase 5 does:** a **real road network**. OSMnx downloads the drivable streets around a start
and end from OpenStreetMap. Every road gets its class, number of lanes and capacity from its map tags.
We then find 3–5 really different routes, and all earlier phases run on them.

Corridors are in `config.CORRIDORS`:
- `highpark_union` (default): **High Park Station → Union Station**, Toronto. Real choices: the Gardiner,
  Lake Shore, Queen/King, and residential side streets.
- `waterloo`: **University of Waterloo → Fairview Park Mall**.

Add your own by copying one entry.

### 1. Download the corridor (once, needs internet)
```bash
pip install -r requirements.txt
python -m network.osm_corridor              # or: python -m network.osm_corridor waterloo
```
This saves `data/corridor_highpark_union.graphml` (the street network) and `data/corridor_highpark_union.json`
(the routes), and prints the routes with their length, road types and narrowest capacity.

**How the routes are found:**
1. **k-shortest paths (Yen):** the fastest paths in order, keeping only those that are really different
   (at most 70% shared, at most 50% slower, no loops). In a street grid most k-shortest paths are
   near-copies, one block apart, so this alone often finds only 1–2 routes.
2. **Penalty method:** roads already used cost ×1.4, then we search again. This quickly finds other corridors.

**Capacity from the map tags** (`config.py`):
- `highway` tag → class: motorway/trunk = highway, primary/secondary = arterial, tertiary = collector,
  residential/unclassified/service = local
- `lanes` tag → lanes per direction (half the total on two-way roads; a default per class if missing)
- capacity = lanes × per-lane capacity: highway 1,900, arterial 800, collector 700, local 500 cars/h.
  City streets are lower because of traffic lights.
- `cycleway…` / `bicycle=designated` → cycling route (cost ×1.5)

### 2. The three key charts on the real corridor
```bash
python -m sim.corridor_charts                # real corridor
python -m sim.corridor_charts practice       # same charts on the practice network, to compare
```
This writes `outputs/charts_<name>_strategies.png`, `_fairness.png`, `_adoption.png` and a CSV.
- **Strategy comparison:** ours vs naive vs selfish: total time, CO₂ and worst app-driver delay.
- **Fairness curve:** savings and worst delay as ε goes from 0 to 50%.
- **Adoption curve:** savings as 0–100% of drivers use the app.

The number of drivers is set automatically to the corridor's spare capacity at 08:00 on a weekday,
so the roads really get congested.

**New in Phase 5: a fairness check before departure.** Drivers are placed one at a time. On real
networks, routes share roads, so later drivers can make an earlier driver's route slower than promised.
Before departure, every app driver whose route ended up more than ε slower than the fastest route is moved to
the best allowed route (`repair_fairness`). The charts use this, so the worst delay stays at or below ε.

### 3. Use the real corridor in the website
```bash
python -m api.app
```
On **Any trip** (`/map`), open **"Or use a real road network (OSMnx corridor)"** and click **Load corridor**. The
corridor becomes **My trip**, so the **Dashboard** and **Prediction** pages work on it too (switch to "My trip").

### 4. Calibrate the demand shape with City of Toronto counts (optional)
1. Download an intersection-count CSV from the City of Toronto Open Data portal, for example
   "Traffic Volumes at Intersections for All Modes".
2. Fit the shape:
   ```bash
   python -m prediction.calibration path/to/counts.csv --location "Queen St W"
   ```
   It guesses the columns (time, date, car/truck/bus counts). If it guesses wrong, use `--time-col`, `--date-col`
   and `--count-cols`. It fits the morning and evening peak times, their spread, and how much bigger the
   peaks are than the all-day level, then saves `data/demand_calibrated.json`.
3. Use it with any command:
   ```bash
   DEMAND_CALIBRATION=data/demand_calibrated.json python -m prediction.evaluate
   ```

Most turning-movement counts cover only a few hours per day (often the morning and evening peaks), so
the all-day level is less certain than the peak times. The tool reports the fit's R².

### 5. Check our model against SUMO (optional)
```bash
pip install eclipse-sumo
python -m sim.sumo_validation
```
This exports the corridor's road pieces to SUMO (traffic lights guessed at junctions). For each route it sends
30%, 60%, 90% and 110% of the route's narrowest capacity for one hour. It compares SUMO's average travel time and
CO₂ per car with our BPR time and CO₂ curve, and writes `outputs/sumo_validation_<name>.csv` and `.png`.

On the test grid used in the tests (not real data), our travel times were **1–10% shorter** than SUMO's,
because SUMO also simulates accelerating, braking and traffic lights. Our CO₂ was **14–32% higher** than SUMO's
modern-car emission model (HBEFA4, Euro 6d petrol). Use these differences to calibrate: for example, add junction delay
to the free-flow times, or lower `CO2_G_PER_KM_BY_SPEED`.

### Results
I couldn't download OpenStreetMap in the development environment, so **the real-corridor numbers come
from your first run** of steps 1–2. Everything was tested on an OpenStreetMap-like test grid with
a Gardiner-like expressway, Lake Shore, Queen St with bike lanes, and side streets (`tests/fake_osm.py`):
- 4 different routes were found (expressway, Lake Shore, two Queen/Lake Shore mixes) in under 0.1 s
- with 1,100 drivers, 60% adoption and ε = 0.1, ours saved 0.15% of total time vs selfish,
  kept the worst delay at 9.2% (≤ ε), and sent **60** extra cars/h through side streets vs **308** for selfish
- **naive** splitting ended up the same as selfish: drivers without the app fill the road that
  naive app drivers leave

On the practice network (`outputs/charts_practice_*.png`), the fairness curve shows the worst delay following
ε exactly up to 10%, and savings flattening above ε ≈ 15%.

### Known limitations of Phase 5
- Traffic is still simulated (Phase 3 shape × road capacity). The roads, lanes and road classes are real.
- Capacities are typical values per lane, not measured. Real signal timing is not modelled (SUMO
  guesses traffic lights).
- One origin/destination pair at a time. Background traffic on each road is simulated, not routed.
- OpenStreetMap rarely tags school zones on roads (`hazard=school_zone`), so school zones are usually missing.
- The k-shortest search is limited to 60 candidate paths, because on big city graphs it gets slow.
- The SUMO check uses only the roads of our routes. There's no cross traffic at junctions.

## Real traffic from City of Toronto counts

Phase 5 has real roads but simulated traffic. This step puts **real measured
traffic** on the corridor's routes, using the City of Toronto open dataset
*Traffic Volumes – Midblock Vehicle Speed, Volume and Classification Counts*.

### 1. Download (free, no account)

On open.toronto.ca, search "midblock vehicle speed volume". Download these CSV
files into the project's `data/` folder:

- `svc_summary_data.csv` – one row per count (place, date, latitude/longitude)
- `svc_raw_data_volume_2020_2024.csv` – cars per 15 minutes, per direction
  (an older file such as `..._2015_2019` also works; you can give several)

### 2. Check the columns (the city sometimes renames them)

```bash
python -m prediction.toronto_counts --inspect data/svc_summary_data.csv data/svc_raw_data_volume_2020_2024.csv
```

It prints the columns and which ones it will use. If a guess is wrong, name the
column yourself, e.g. `--col-volume volume_15min --col-time time_start`.

### 3. Attach the counts to the corridor

```bash
python -m network.osm_corridor highpark_union      # only if not done yet
python -m prediction.toronto_counts data/svc_summary_data.csv data/svc_raw_data_volume_2020_2024.csv
```

What it does:
1. keeps counts (2010 or newer) that lie **on** a route: within 80 m and the
   same street name, or within 35 m;
2. reads only those counts from the big file (in chunks);
3. keeps **weekdays** and the **direction you drive** (Toronto's grid is
   turned ~17°, so "Eastbound" is handled correctly);
4. makes an average weekday curve, divides by the road's capacity
   ("how full is the road"), and fits the smooth rush-hour model;
5. saves it into `data/corridor_highpark_union.json`.

It prints, per route, which counts were used, the peak hours and how full the
road is at the peak. Routes with no count keep the simulated traffic.

### 4. Use it

Load the corridor on the map page. The status line says which routes use
**REAL** counts. The dashboard, prediction page and
`python -m sim.corridor_charts` use the real pattern automatically (weekdays;
weekends stay simulated, because the counts are weekday counts).

Note: running `python -m network.osm_corridor` again rebuilds the corridor
file and removes the counts, so run step 3 again after it.

### Limits
- Counts are short studies (often 1–3 days at a place), not live traffic.
- One count place stands for the whole route (its main road).
- The forecaster is still trained on demand *generated* from the real shape,
  not on many weeks of real data (the city does not count every day).

Tests: `pytest tests/test_toronto_counts.py`

## Look and feel: Goober Dashers theme

All three pages (Map, Dashboard, Prediction) use the Goober Dashers design:
dark navy app, gradient cards, a sidebar (a bottom tab bar on phones) and the logo.

- `api/static/goober.css` – the design system (colours, cards, buttons, map panel)
- `api/static/theme.css` – fits the Dashboard and Prediction pages to it
- `api/static/style.css` – the Map page
- `api/static/shell.js` – the sidebar / tab bar on every page
- `api/static/img/` – logo and app icons; `manifest.json` lets you "Add to Home Screen" on an iPhone

The map uses the free OpenStreetMap tiles, darkened in the browser (no API key).
For the normal light map: `MAP_DARK=0 PORT=8000 python -m api.app`

## Never just one route

The map page always tries to give at least `TRIP_MIN_ROUTES` (3) choices:

1. **OSRM** (free online route server) gives 1–3 routes.
2. **Side points**: we ask OSRM for routes through points beside the trip.
   If the server is busy and refuses a request, we wait 2 seconds and ask again.
3. **Looser rules**: if that is still too few, we take the best of the routes we
   turned down (a bit more similar to the others, or up to 2× slower with no traffic).
   Fairness still holds: no driver is sent more than ε slower than their fastest route.
4. **Our own search** on the real OpenStreetMap roads (OSMnx): small streets near the
   start and the end, plus the main roads in between. Downloaded once per trip area
   (saved in `data/trip_graphs/`). This search runs **in the background**: it starts as
   soon as OSRM gives too few routes, the page shows the routes it already has right
   away ("More routes are on the way…"), and the extra routes appear by themselves when
   the search finishes (the first time in a new area: up to a minute; after that, seconds).

Each extra route shows a tag: *side point*, *looser rules* or *own search*. The grey
line under **Plan trip** says how the routes were found. Turn off step 4 with
`TRIP_OSM_FALLBACK=0`. Only if the roads really allow just one way (for example a
dead-end street or an island) do you still get one route.

## Hosting on Vercel (your-name.vercel.app)

Files: `index.py` (entry point), `vercel.json` (send every request to it),
`.vercelignore` (don't upload tests, big CSVs, downloaded road graphs).

With the Vercel command-line tool (needs Node.js):

```bash
npm install -g vercel
cd "collective-routing"          # the project folder
vercel login
vercel                           # first time: answer the questions, accept the defaults
vercel --prod                    # publish to https://<project>.vercel.app
```

Before publishing, run the corridor commands locally once, so `data/corridor_highpark_union.json`
(with the Toronto counts) is uploaded. Limits on Vercel: the server can restart or run
several copies, so the dashboard's batch state and "My trip" may reset between visits;
downloads for "own search" go to /tmp and are lost on restart (so they are slower there).

## Traffic alert: "Highly recommended" route

For every route the map page checks the traffic forecast for the moments you reach each
road in the next hour (`routing/traffic_alert.py`, settings `TRIP_ALERT_*` / `TRIP_JAM_*` in
`config.py`). A route gets a red **"Traffic likely from ~17:20 · +6 min"** tag when a main
road on it is expected to be full (or the whole route ≥ 20% slower) and you would lose at
least 2 minutes. If the route a normal app would pick has traffic likely, the fastest clear
route gets a yellow **"★ Highly recommended"** badge, a yellow "Traffic ahead" box with its
own Google Maps button, and becomes "Your route" (when it is within your ε).

## ESP32 sensors (temperature, humidity, water level)

- Sketch: `hardware/esp32_sensors/esp32_sensors.ino` (wiring + Arduino IDE steps inside).
  The sensor is not tied to a street: it reports the weather where it is.
- The ESP32 sends `POST /sensors/reading` every 10 s:
  `{"device_id":"esp32-1","temperature_c":21.5,"humidity_pct":55,"water_raw":300}`
- **Sensors** page (`/sensors`): live values, road condition (dry / wet / flooding / ice possible),
  what it means for routing, and the last hour as charts.
- **Map page**: wet, flooded or icy conditions make every road carry fewer cars
  (`CAPACITY_FACTOR_*` in `config.py`), so traffic builds up sooner in the travel times, the
  traffic alert and the recommended route; a "Road conditions (live sensor)" box explains it.
- Test without the ESP32:
  `curl -X POST http://localhost:8000/sensors/reading -H "Content-Type: application/json" -d '{"water_raw":1900}'`
- Optional security: set `DEVICE_KEY` on the server and the same text in the sketch.
- On Vercel, connect a free **Upstash Redis** database (Vercel project → Storage) so readings
  are kept between server restarts; it is detected automatically. Without it, readings are
  kept in memory (fine on your laptop).
