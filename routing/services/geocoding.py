"""Turn user input ("Dallas, TX", "32.77,-96.79", "1600 Pennsylvania Ave") into coordinates.

Order of attempts, cheapest first:
  1. "lat,lon"        -> parsed directly, no lookup
  2. "City, ST"       -> local data/us_places.csv, no network call
  3. anything else    -> Nominatim (OpenStreetMap), result cached
"""

import re
from dataclasses import asdict, dataclass

import requests
from django.conf import settings
from django.core.cache import cache

from routing.geo import get_place_index, in_usa_bounds, state_code

from .exceptions import LocationNotFound, RoutingServiceError

_LATLON = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")
_CITY_STATE = re.compile(r"^\s*(.+?)\s*,\s*([A-Za-z .]+?)\s*(?:,\s*(?:USA|US|United States))?\s*$", re.I)


@dataclass(frozen=True)
class Location:
    query: str
    label: str
    lat: float
    lon: float
    source: str  # "coordinates" | "local" | "nominatim"

    def to_dict(self):
        return asdict(self)


def resolve_location(query):
    query = query.strip()

    match = _LATLON.match(query)
    if match:
        lat, lon = float(match.group(1)), float(match.group(2))
        if not in_usa_bounds(lat, lon):
            raise LocationNotFound(f"'{query}' is not inside the USA (expected 'lat,lon').")
        return Location(query, f"{lat:.5f}, {lon:.5f}", lat, lon, "coordinates")

    match = _CITY_STATE.match(query)
    if match and (code := state_code(match.group(2))):
        place = get_place_index(settings.US_PLACES_CSV).lookup(match.group(1), code)
        if place:
            return Location(query, f"{place.name}, {place.state}", place.lat, place.lon, "local")

    return _nominatim(query)


def _nominatim(query):
    cache_key = f"geocode:{query.lower()}"
    cached = cache.get(cache_key)
    if cached:
        return Location(**cached)

    try:
        resp = requests.get(
            f"{settings.NOMINATIM_BASE_URL}/search",
            params={"q": query, "countrycodes": "us", "format": "json", "limit": 1},
            headers={"User-Agent": settings.HTTP_USER_AGENT},
            timeout=settings.ROUTING_REQUEST_TIMEOUT,
        )
        resp.raise_for_status()
        results = resp.json()
    except (requests.RequestException, ValueError) as exc:
        raise RoutingServiceError(f"Geocoding service unavailable: {exc}") from exc

    if not results:
        raise LocationNotFound(f"Could not find '{query}' in the USA. Try 'City, ST' or 'lat,lon'.")
    top = results[0]
    location = Location(query, top.get("display_name", query), float(top["lat"]), float(top["lon"]), "nominatim")
    cache.set(cache_key, location.to_dict())
    return location
