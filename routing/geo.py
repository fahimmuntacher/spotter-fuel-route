"""Small, dependency-free geography helpers.

Nothing in here knows about Django, which keeps it easy to unit-test.
"""

import csv
import math
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

EARTH_RADIUS_MILES = 3958.8
METERS_PER_MILE = 1609.344

US_STATES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "DC", "FL", "GA", "HI", "ID", "IL", "IN",
    "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH",
    "NJ", "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT",
    "VT", "VA", "WA", "WV", "WI", "WY",
}

STATE_NAMES = {
    "alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR", "california": "CA",
    "colorado": "CO", "connecticut": "CT", "delaware": "DE", "district of columbia": "DC",
    "florida": "FL", "georgia": "GA", "hawaii": "HI", "idaho": "ID", "illinois": "IL",
    "indiana": "IN", "iowa": "IA", "kansas": "KS", "kentucky": "KY", "louisiana": "LA",
    "maine": "ME", "maryland": "MD", "massachusetts": "MA", "michigan": "MI", "minnesota": "MN",
    "mississippi": "MS", "missouri": "MO", "montana": "MT", "nebraska": "NE", "nevada": "NV",
    "new hampshire": "NH", "new jersey": "NJ", "new mexico": "NM", "new york": "NY",
    "north carolina": "NC", "north dakota": "ND", "ohio": "OH", "oklahoma": "OK", "oregon": "OR",
    "pennsylvania": "PA", "rhode island": "RI", "south carolina": "SC", "south dakota": "SD",
    "tennessee": "TN", "texas": "TX", "utah": "UT", "vermont": "VT", "virginia": "VA",
    "washington": "WA", "west virginia": "WV", "wisconsin": "WI", "wyoming": "WY",
}


def state_code(text):
    """'TX', 'tx' or 'Texas' -> 'TX'; anything else -> None."""
    text = text.strip()
    if text.upper() in US_STATES:
        return text.upper()
    return STATE_NAMES.get(text.lower())


def in_usa_bounds(lat, lon):
    """Rough box around the 50 states (mainland, Alaska, Hawaii)."""
    return 18.0 <= lat <= 72.0 and -180.0 <= lon <= -66.0


def haversine_miles(lat1, lon1, lat2, lon2):
    """Great-circle distance between two points, in miles."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_MILES * math.asin(math.sqrt(a))


def decode_polyline(encoded, precision=5):
    """Decode a Google/OSRM encoded polyline into a list of (lat, lon).

    The format stores each coordinate as the difference from the previous one,
    packed into ASCII characters, which makes a route ~10x smaller than JSON.
    """
    coords, index, lat, lon = [], 0, 0, 0
    factor = 10 ** precision
    length = len(encoded)
    while index < length:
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
        lon += deltas[1]
        coords.append((lat / factor, lon / factor))
    return coords


# --------------------------------------------------------------------------
# City name lookup ("Tomah, WI" -> lat/lon) backed by data/us_places.csv
# --------------------------------------------------------------------------
_ABBREVIATIONS = {
    "saint": "st", "sainte": "ste", "ft": "fort", "mt": "mount",
    "n": "north", "s": "south", "e": "east", "w": "west",
}
_WORD = re.compile(r"[a-z0-9]+")


def normalize_place_name(name):
    """Make city names comparable: 'St. Louis' == 'Saint Louis' == 'ST LOUIS'."""
    return "".join(_ABBREVIATIONS.get(w, w) for w in _WORD.findall(name.lower()))


@dataclass(frozen=True)
class Place:
    name: str
    state: str
    lat: float
    lon: float


class PlaceIndex:
    """In-memory dictionary of (state, normalized city name) -> Place."""

    def __init__(self, places):
        self._by_key = {}
        for place in places:
            self._by_key.setdefault((place.state, normalize_place_name(place.name)), place)

    @classmethod
    def from_csv(cls, path):
        with Path(path).open(newline="", encoding="utf-8") as fh:
            return cls(
                Place(r["name"], r["state"], float(r["lat"]), float(r["lon"]))
                for r in csv.DictReader(fh)
            )

    def lookup(self, city, state):
        return self._by_key.get((state.strip().upper(), normalize_place_name(city)))

    def __len__(self):
        return len(self._by_key)


@lru_cache(maxsize=None)
def get_place_index(path):
    """Load the place index once per process (lru_cache = simple memoization)."""
    return PlaceIndex.from_csv(path)
