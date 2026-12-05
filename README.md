# Fuel Route Planner API

A Django REST API that takes a start and finish location in the USA and returns:

- the driving route (GeoJSON line + an interactive map page),
- the **cost-optimal fuel stops** along it, for a vehicle with a **500-mile range**,
- the **total money spent on fuel** at **10 miles per gallon**.

It makes **one external routing call per new trip**. Repeat trips are served from cache.

## Quick start

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows  (macOS/Linux: source .venv/bin/activate)
pip install -r requirements.txt
cp .env.example .env              # works as-is; optionally add a free ORS_API_KEY (see below)

python manage.py migrate
python manage.py import_fuel_prices   # loads data/fuel_prices.csv (+ coordinates) into SQLite
python manage.py runserver
```

Try it:

```
GET http://127.0.0.1:8000/api/route/?start=New York, NY&finish=Los Angeles, CA
```

Open the `map_url` from the response in a browser to see the route and stops.

## API

### `GET /api/route/?start=…&finish=…`  or  `POST /api/route/`

```json
{ "start": "Dallas, TX", "finish": "Chicago, IL" }
```

`start` / `finish` accept:

| Format | Example | Lookup |
|---|---|---|
| `City, ST` (or full state name) | `Tomah, WI` | local dataset, no network |
| `lat,lon` | `41.8781,-87.6298` | none |
| any US address | `1600 Pennsylvania Ave, Washington DC` | Nominatim (cached) |

Response for `Dallas, TX` → `Chicago, IL` (geometry shortened):

```json
{
  "start":  { "query": "Dallas, TX", "label": "Dallas, TX", "lat": 32.79333, "lon": -96.76651, "source": "local" },
  "finish": { "query": "Chicago, IL", "label": "Chicago, IL", "lat": 41.83705, "lon": -87.68494, "source": "local" },
  "route":  { "distance_miles": 961.0, "duration_hours": 17.04, "provider": "osrm",
              "geometry": { "type": "LineString", "coordinates": [[-96.76642, 32.79325], "..."] } },
  "fuel_stops": [
    { "stop_number": 1, "opis_id": 68256, "name": "EXTRA MILE TRUCK STOP", "address": "I-30 EXIT 208",
      "city": "Hooks", "state": "TX", "location": { "lat": 33.47069, "lon": -94.28654 },
      "price_per_gallon": 2.817, "mile_marker": 160.9, "distance_from_route_miles": 0.3,
      "gallons": 16.09, "cost": 45.34 },
    { "stop_number": 2, "opis_id": 69861, "name": "HUCKS FOOD & FUEL #379", "address": "I-57, EXIT 53",
      "city": "Marion", "state": "IL", "location": { "lat": 37.73445, "lon": -88.94116 },
      "price_per_gallon": 2.929, "mile_marker": 647.6, "distance_from_route_miles": 1.0,
      "gallons": 30.01, "cost": 87.9 }
  ],
  "summary": {
    "total_fuel_cost": 133.24, "total_gallons_purchased": 46.1, "total_gallons_used": 96.1,
    "number_of_stops": 2, "stations_considered": 189,
    "assumptions": { "max_range_miles": 500, "mpg": 10, "starts_with_full_tank": true,
                     "fills_tank_at_each_stop_except_last": true, "station_search_radius_miles": 10 }
  },
  "map_url": "http://127.0.0.1:8000/api/route/map/?start=Dallas%2C+TX&finish=Chicago%2C+IL",
  "cached": false,
  "compute_time_ms": 3053.1
}
```

Sample results with the public OSRM server:

| Trip | Miles | Stops | Fuel cost | First request | Repeat (cached) |
|---|---|---|---|---|---|
| New York, NY → Los Angeles, CA | 2,811 | 6 | $706.30 | 3.6 s | 28 ms |
| Dallas, TX → Chicago, IL | 961 | 2 | $133.24 | 3.1 s | < 30 ms |
| Boston, MA → Philadelphia, PA | 306 | 0 | $0.00 (starting tank) | 3.1 s | < 30 ms |

Almost all of the first-request time is the public routing server. Our own work (corridor search + optimizer) takes about 0.3 s for a coast-to-coast route.

Errors: `400` for bad or non-US input, `422` if no route exists or a stretch longer than 500 miles has no station, and `502` if the routing service is down.

### `GET /api/route/map/?start=…&finish=…`

An HTML page (Leaflet + OpenStreetMap) drawing the route, start/finish, and each fuel stop with its price and cost. It reuses the cached plan, so it costs **no extra routing call**.

## How it works

```
request ─► geocode start/finish ─► OSRM route (1 call) ─► stations near route ─► greedy fuel plan ─► JSON
           local city table          encoded polyline      spatial grid, ≤10 mi     optimal for fixed tank
```

1. **Station coordinates are precomputed.** The price CSV has addresses but no coordinates. `data/us_places.csv` was built once (`python manage.py build_places`) from the US Census Gazetteer, plus Nominatim for a few hundred small towns. `import_fuel_prices` matches each station's city/state to it. Duplicate station IDs in the CSV keep their lowest price. Canadian stations are stored but ignored for routing.
2. **One routing call.** With `ORS_API_KEY` set, the route comes from OpenRouteService's `driving-hgv` (truck) profile. Otherwise it comes from the public OSRM server, which needs no key but can be slow to send long routes. Both return the full road geometry as an encoded polyline, which is about 10× smaller than GeoJSON.
3. **Stations along the route.** Stations are loaded once per process into a grid of 0.25° cells. The route is sampled every 0.5 miles, and each sample checks only nearby cells. A station counts if it lies within 10 miles of the road, and it is tagged with the mile where the route passes closest.
4. **Fuel plan** (`routing/services/fuel_optimizer.py`). This uses dynamic programming over the stations along the route. Like a real driver, every stop fills the tank, except the last one, which buys only what's needed to reach the destination. Among all such plans it picks the cheapest.
   - `best[i]` = cheapest way to arrive at station *i* and fill up, i.e. min over earlier stops *p* within 500 mi of `best[p] + miles(p→i)/mpg × price[i]`.
   - A `$5` per-stop penalty, used only for choosing and never billed, removes stops that would save only cents. On New York → Los Angeles, the unconstrained cheapest plan has 15 stops (several of them 1–2 gallons) and costs $693. This plan uses 6 stops (5 is the minimum possible) and costs $706, about 1% more. The penalty is configurable via `FUEL_STOP_PENALTY_USD`, and `0` gives the cheapest fill-up plan.
5. **Caching.** Whole plans are cached by start/finish coordinates, and Nominatim lookups are cached too.

### Assumptions

- The vehicle **starts with a full tank** (500 miles). `total_fuel_cost` is what is spent at the fuel stops. `total_gallons_used` is the fuel burned over the whole trip.
- Detours to stations are not added to the distance driven.
- Station positions are city-level (the town's center), so the search uses a 10-mile corridor.
- Settings such as range, mpg, search radius, cache time and service URLs can be changed through environment variables (see `.env.example`).

## Project layout

```
config/                    Django project (settings, root urls)
routing/
  models.py                FuelStation
  views.py, urls.py        API endpoints + map page
  serializers.py           input validation
  geo.py                   haversine, polyline decoding, city lookup
  services/
    planner.py             orchestration + caching
    directions.py          routing API client (OpenRouteService or OSRM)
    geocoding.py           "City, ST" / "lat,lon" / address -> coordinates
    fuel_optimizer.py      corridor search + greedy optimizer
  management/commands/
    import_fuel_prices.py  CSV -> database
    build_places.py        builds data/us_places.csv (already done, committed)
  templates/routing/map.html
data/
  fuel_prices.csv          provided price list
  us_places.csv            US city coordinates (generated)
```

## Tests

```bash
python manage.py test routing
```

The tests cover polyline decoding, city lookup, the optimizer (cheapest station, stop penalty, never running dry, unreachable gaps), the corridor search, both routing providers' response parsing, and the API end to end with a mocked routing call. They make no network calls.
