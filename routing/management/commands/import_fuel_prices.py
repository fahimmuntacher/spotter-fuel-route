import csv
from decimal import Decimal, InvalidOperation
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from routing.geo import US_STATES, PlaceIndex
from routing.models import FuelStation


class Command(BaseCommand):
    help = (
        "Import truckstop fuel prices from the OPIS CSV and attach coordinates "
        "from data/us_places.csv. Stations listed more than once keep their "
        "lowest price. Safe to re-run (upserts on OPIS ID)."
    )

    def add_arguments(self, parser):
        parser.add_argument("csv_path", nargs="?", default=str(settings.FUEL_PRICES_CSV))

    def handle(self, *args, csv_path, **options):
        path = Path(csv_path)
        if not path.exists():
            raise CommandError(f"File not found: {path}")
        if not settings.US_PLACES_CSV.exists():
            raise CommandError("data/us_places.csv is missing; run `python manage.py build_places` first.")

        places = PlaceIndex.from_csv(settings.US_PLACES_CSV)
        stations, skipped = {}, 0
        with path.open(newline="", encoding="utf-8-sig") as fh:
            for row in csv.DictReader(fh):
                try:
                    opis_id = int(row["OPIS Truckstop ID"])
                    price = Decimal(row["Retail Price"].strip())
                    rack_id = int(row["Rack ID"])
                except (KeyError, ValueError, InvalidOperation):
                    skipped += 1
                    continue

                current = stations.get(opis_id)
                if current is not None and price >= current["retail_price"]:
                    continue
                city, state = row["City"].strip(), row["State"].strip().upper()
                place = places.lookup(city, state) if state in US_STATES else None
                stations[opis_id] = {
                    "name": row["Truckstop Name"].strip(),
                    "address": row["Address"].strip(),
                    "city": city,
                    "state": state,
                    "rack_id": rack_id,
                    "retail_price": price,
                    "latitude": place.lat if place else None,
                    "longitude": place.lon if place else None,
                }

        objs = [FuelStation(opis_id=k, **v) for k, v in stations.items()]
        with transaction.atomic():
            FuelStation.objects.bulk_create(
                objs,
                batch_size=1000,
                update_conflicts=True,
                unique_fields=["opis_id"],
                update_fields=[
                    "name", "address", "city", "state", "rack_id", "retail_price", "latitude", "longitude",
                ],
            )

        located = sum(1 for o in objs if o.latitude is not None)
        non_us = sum(1 for o in objs if o.state not in US_STATES)
        self.stdout.write(
            self.style.SUCCESS(
                f"Imported {len(objs)} stations ({skipped} invalid rows skipped). "
                f"Located {located}; {non_us} are outside the US (ignored for routing); "
                f"{len(objs) - located - non_us} US stations could not be located."
            )
        )
