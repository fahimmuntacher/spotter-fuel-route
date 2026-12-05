"""Orchestrates one route request: geocode -> route -> stations -> fuel plan -> response dict."""

import hashlib
import logging
import threading
import time

from django.conf import settings
from django.core.cache import cache

from routing.models import FuelStation

from . import directions
from .fuel_optimizer import (
    Station,
    StationGrid,
    cumulative_miles,
    find_stations_along_route,
    plan_fuel_stops,
)
from .geocoding import resolve_location

logger = logging.getLogger(__name__)

GEOMETRY_STEP_MILES = 0.5  # thin the line we send back; the map looks identical

_grid = None
_grid_lock = threading.Lock()


def get_station_grid():
    """Load all located stations from the DB once per process (~6k rows, a few ms)."""
    global _grid
    if _grid is None:
        with _grid_lock:
            if _grid is None:
                rows = FuelStation.objects.filter(latitude__isnull=False).values_list(
                    "id", "latitude", "longitude", "retail_price"
                )
                _grid = StationGrid([Station(i, lat, lon, float(p)) for i, lat, lon, p in rows])
                logger.info("Loaded %d fuel stations into the spatial grid", _grid.size)
    return _grid


def reset_station_grid():
    """Call after re-importing stations (also used by tests)."""
    global _grid
    _grid = None


def plan_trip(start_query, finish_query):
    """Return the full API response for a trip. Results are cached by coordinates."""
    began = time.perf_counter()
    start = resolve_location(start_query)
    finish = resolve_location(finish_query)

    key = _cache_key(start, finish)
    result = cache.get(key)
    if result is None:
        result = _build_plan(start, finish)
        cache.set(key, result)
        result = {**result, "cached": False}
    else:
        result = {**result, "cached": True}

    result["compute_time_ms"] = round((time.perf_counter() - began) * 1000, 1)
    return result


def _cache_key(start, finish):
    raw = (
        f"{start.lat:.4f},{start.lon:.4f};{finish.lat:.4f},{finish.lon:.4f};"
        f"{settings.VEHICLE_MAX_RANGE_MILES};{settings.VEHICLE_MPG};{settings.STATION_SEARCH_RADIUS_MILES};"
        f"{settings.FUEL_STOP_PENALTY_USD}"
    )
    return "plan:" + hashlib.sha1(raw.encode()).hexdigest()


def _build_plan(start, finish):
    route = directions.fetch_route(start, finish)  # the only routing API call
    miles = cumulative_miles(route.points)
    # Scale our straight-segment miles to OSRM's road distance so mile markers line up.
    scale = route.distance_miles / miles[-1] if miles[-1] else 1.0
    miles = [m * scale for m in miles]

    candidates = find_stations_along_route(
        route.points, miles, get_station_grid(), settings.STATION_SEARCH_RADIUS_MILES
    )
    plan = plan_fuel_stops(
        candidates,
        total_miles=route.distance_miles,
        max_range=settings.VEHICLE_MAX_RANGE_MILES,
        mpg=settings.VEHICLE_MPG,
        stop_penalty=settings.FUEL_STOP_PENALTY_USD,
    )

    stations = FuelStation.objects.in_bulk([s.candidate.station.id for s in plan.stops])
    total_gallons_used = route.distance_miles / settings.VEHICLE_MPG

    return {
        "start": start.to_dict(),
        "finish": finish.to_dict(),
        "route": {
            "distance_miles": round(route.distance_miles, 1),
            "duration_hours": round(route.duration_hours, 2),
            "provider": route.provider,
            "geometry": {"type": "LineString", "coordinates": _thin_geometry(route.points, miles)},
        },
        "fuel_stops": [
            {
                "stop_number": n,
                "opis_id": st.opis_id,
                "name": st.name,
                "address": st.address,
                "city": st.city,
                "state": st.state,
                "location": {"lat": st.latitude, "lon": st.longitude},
                "price_per_gallon": round(float(st.retail_price), 3),
                "mile_marker": round(stop.candidate.mile, 1),
                "distance_from_route_miles": round(stop.candidate.off_route_miles, 1),
                "gallons": round(stop.gallons, 2),
                "cost": round(stop.cost, 2),
            }
            for n, stop in enumerate(plan.stops, start=1)
            for st in [stations[stop.candidate.station.id]]
        ],
        "summary": {
            "total_fuel_cost": round(plan.total_cost, 2),
            "total_gallons_purchased": round(plan.total_gallons, 2),
            "total_gallons_used": round(total_gallons_used, 2),
            "number_of_stops": len(plan.stops),
            "stations_considered": len(candidates),
            "assumptions": {
                "max_range_miles": settings.VEHICLE_MAX_RANGE_MILES,
                "mpg": settings.VEHICLE_MPG,
                "starts_with_full_tank": True,
                "fills_tank_at_each_stop_except_last": True,
                "station_search_radius_miles": settings.STATION_SEARCH_RADIUS_MILES,
            },
        },
    }


def _thin_geometry(points, miles):
    """GeoJSON [lon, lat] pairs, keeping one point every GEOMETRY_STEP_MILES."""
    coords, last = [], None
    for (lat, lon), mile in zip(points, miles):
        if last is None or mile - last >= GEOMETRY_STEP_MILES:
            coords.append([round(lon, 5), round(lat, 5)])
            last = mile
    end = [round(points[-1][1], 5), round(points[-1][0], 5)]
    if coords[-1] != end:
        coords.append(end)
    return coords
