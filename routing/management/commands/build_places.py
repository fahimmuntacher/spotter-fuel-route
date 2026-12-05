"""Build data/us_places.csv: every US city/town with its coordinates.

Run once by the developer; the output file is committed to the repo, so the
API (and anyone cloning it) never needs to geocode stations at runtime.

Sources:
  1. US Census Gazetteer "places" (cities, towns, CDPs) and "county
     subdivisions" (New England towns, townships). Free, no API key.
  2. For the few truckstop cities still unmatched, Nominatim (OpenStreetMap)
     at its required 1 request/second.
"""

import csv
import io
import re
import time
import zipfile

import requests
from django.conf import settings
from django.core.management.base import BaseCommand

from routing.geo import US_STATES, Place, PlaceIndex

GAZETTEER_URLS = [
    "https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2023_Gazetteer/2023_Gaz_place_national.zip",
    "https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2023_Gazetteer/2023_Gaz_cousubs_national.zip",
]

# Census names carry a legal suffix ("Tomah city", "Big Cabin town") and
# sometimes a prefix ("Town of Pecos city"); strip them to get the common name.
_SUFFIX = re.compile(
    r"\s+(city and borough|consolidated government|unified government|metropolitan government"
    r"|metro township|charter township|urban county|city|town|village|borough|CDP|municipality"
    r"|plantation|township|gore|grant|location|purchase|CCD|UT|comunidad|zona urbana)"
    r"(\s*\(balance\))?$",
    re.I,
)
_PREFIX = re.compile(r"^(town|city|village) of\s+", re.I)


def clean_census_name(raw):
    names = set()
    name = _PREFIX.sub("", _SUFFIX.sub("", raw.strip())).strip()
    names.add(name)
    # "Augusta-Richmond County", "Macon-Bibb County", "Nashville-Davidson" -> first part
    if "-" in name:
        names.add(name.split("-")[0].strip())
    if "/" in name:
        names.update(part.strip() for part in name.split("/"))
    # "Boise City" is listed as "Boise City city" but everybody writes "Boise"
    if name.endswith(" City"):
        names.add(name[: -len(" City")])
    return names


class Command(BaseCommand):
    help = "Download US place coordinates and write data/us_places.csv"

    def add_arguments(self, parser):
        parser.add_argument(
            "--skip-nominatim", action="store_true", help="Do not geocode unmatched truckstop cities."
        )

    def handle(self, *args, skip_nominatim=False, **options):
        places = {}  # (state, name) -> Place; first source wins
        for url in GAZETTEER_URLS:
            self.stdout.write(f"Downloading {url.rsplit('/', 1)[-1]} ...")
            for place in self._read_gazetteer(url):
                places.setdefault((place.state, place.name.lower()), place)
        self.stdout.write(f"  {len(places)} census places")

        if not skip_nominatim:
            for place in self._geocode_missing_station_cities(places.values()):
                places.setdefault((place.state, place.name.lower()), place)

        out = settings.US_PLACES_CSV
        with out.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(["state", "name", "lat", "lon"])
            for p in sorted(places.values(), key=lambda p: (p.state, p.name)):
                writer.writerow([p.state, p.name, f"{p.lat:.5f}", f"{p.lon:.5f}"])
        self.stdout.write(self.style.SUCCESS(f"Wrote {len(places)} places to {out}"))

    def _read_gazetteer(self, url):
        resp = requests.get(url, timeout=120)
        resp.raise_for_status()
        with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
            text = zf.read(zf.namelist()[0]).decode("utf-8", errors="replace")
        for row in csv.DictReader(io.StringIO(text), delimiter="\t"):
            row = {k.strip(): (v or "").strip() for k, v in row.items()}
            if row["USPS"] not in US_STATES:
                continue
            lat, lon = float(row["INTPTLAT"]), float(row["INTPTLONG"])
            for name in clean_census_name(row["NAME"]):
                if name:
                    yield Place(name, row["USPS"], lat, lon)

    def _geocode_missing_station_cities(self, known_places):
        index = PlaceIndex(known_places)
        missing = set()
        with settings.FUEL_PRICES_CSV.open(newline="", encoding="utf-8-sig") as fh:
            for row in csv.DictReader(fh):
                city, state = row["City"].strip(), row["State"].strip().upper()
                if state in US_STATES and not index.lookup(city, state):
                    missing.add((state, city))

        self.stdout.write(f"Geocoding {len(missing)} unmatched truckstop cities via Nominatim (1/sec) ...")
        found = []
        for state, city in sorted(missing):
            time.sleep(1.1)  # Nominatim usage policy: max 1 request per second
            try:
                resp = requests.get(
                    f"{settings.NOMINATIM_BASE_URL}/search",
                    params={"city": city, "state": state, "countrycodes": "us", "format": "json", "limit": 1},
                    headers={"User-Agent": settings.HTTP_USER_AGENT},
                    timeout=settings.ROUTING_REQUEST_TIMEOUT,
                )
                resp.raise_for_status()
                results = resp.json()
            except (requests.RequestException, ValueError) as exc:
                self.stderr.write(f"  {city}, {state}: {exc}")
                continue
            if results:
                found.append(Place(city, state, float(results[0]["lat"]), float(results[0]["lon"])))
            else:
                self.stderr.write(f"  not found: {city}, {state}")
        self.stdout.write(f"  resolved {len(found)}/{len(missing)}")
        return found
