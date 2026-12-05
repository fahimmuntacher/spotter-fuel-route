"""Pick cost-effective fuel stops along a route.

Two steps, both pure Python (no DB, no HTTP), so they are fast and testable:

1. find_stations_along_route(): which stations lie within `radius` miles of
   the route line, and at which mile of the trip do we pass each one?
   A spatial grid means each route point only checks nearby stations
   instead of all ~6,600.

2. plan_fuel_stops(): dynamic programming over those stations. Like a real
   driver, every stop fills the tank, except the last one, which buys only
   enough to reach the destination. Among all such plans it finds the cheapest.
   A small per-stop penalty avoids extra stops that would save only cents.
"""

import math
from collections import defaultdict
from dataclasses import dataclass, field

from .exceptions import FuelPlanError

GRID_CELL_DEGREES = 0.25
MILES_PER_DEGREE_LAT = 69.0
ROUTE_SAMPLE_MILES = 0.5  # check for stations every half mile along the route


@dataclass(frozen=True)
class Station:
    id: int
    lat: float
    lon: float
    price: float


@dataclass(frozen=True)
class Candidate:
    station: Station
    mile: float  # distance from the start, along the route
    off_route_miles: float


@dataclass
class FuelStop:
    candidate: Candidate
    gallons: float
    cost: float


@dataclass
class FuelPlan:
    stops: list = field(default_factory=list)
    total_cost: float = 0.0
    total_gallons: float = 0.0

    def add(self, candidate, gallons):
        cost = gallons * candidate.station.price
        self.stops.append(FuelStop(candidate, gallons, cost))
        self.total_gallons += gallons
        self.total_cost += cost


class StationGrid:
    """Buckets stations into ~17-mile grid cells for fast "what's near here?" lookups."""

    def __init__(self, stations, cell=GRID_CELL_DEGREES):
        self.cell = cell
        self.cells = defaultdict(list)
        for s in stations:
            self.cells[self._key(s.lat, s.lon)].append(s)
        self.size = len(stations)

    def _key(self, lat, lon):
        return (math.floor(lat / self.cell), math.floor(lon / self.cell))

    def near(self, lat, lon, radius_miles):
        lat_span = radius_miles / MILES_PER_DEGREE_LAT
        lon_span = radius_miles / (MILES_PER_DEGREE_LAT * max(math.cos(math.radians(lat)), 0.01))
        r_lat = math.ceil(lat_span / self.cell)
        r_lon = math.ceil(lon_span / self.cell)
        ci, cj = self._key(lat, lon)
        for i in range(ci - r_lat, ci + r_lat + 1):
            for j in range(cj - r_lon, cj + r_lon + 1):
                yield from self.cells.get((i, j), ())


def cumulative_miles(points):
    """Mile marker at each route point.

    Consecutive road points are metres apart, so flat-earth Pythagoras is exact
    enough and ~2x faster than haversine. (The planner rescales the result to
    the routing API's reported distance anyway.)
    """
    miles = [0.0]
    total = 0.0
    k = MILES_PER_DEGREE_LAT
    for (lat1, lon1), (lat2, lon2) in zip(points, points[1:]):
        dx = (lon2 - lon1) * k * math.cos(math.radians((lat1 + lat2) / 2))
        dy = (lat2 - lat1) * k
        total += math.sqrt(dx * dx + dy * dy)
        miles.append(total)
    return miles


def find_stations_along_route(points, miles, grid, radius_miles):
    """Stations within `radius_miles` of the route, each tagged with the mile where it's closest.

    Over ~10 miles the Earth is flat enough to use Pythagoras on degrees scaled
    to miles, which is several times cheaper than haversine.
    """
    best = {}  # station id -> (squared distance, mile, station)
    r2 = radius_miles * radius_miles
    last_mile = -math.inf
    last_index = len(points) - 1
    for idx, ((lat, lon), mile) in enumerate(zip(points, miles)):
        if mile - last_mile < ROUTE_SAMPLE_MILES and idx != last_index:
            continue
        last_mile = mile
        lon_scale = MILES_PER_DEGREE_LAT * math.cos(math.radians(lat))
        for s in grid.near(lat, lon, radius_miles):
            dy = (s.lat - lat) * MILES_PER_DEGREE_LAT
            dx = (s.lon - lon) * lon_scale
            d2 = dx * dx + dy * dy
            if d2 <= r2:
                current = best.get(s.id)
                if current is None or d2 < current[0]:
                    best[s.id] = (d2, mile, s)
    found = [Candidate(s, mile, math.sqrt(d2)) for d2, mile, s in best.values()]
    return sorted(found, key=lambda c: (c.mile, c.station.price))


def plan_fuel_stops(candidates, total_miles, max_range, mpg, stop_penalty=0.0):
    """Cheapest plan when every stop fills the tank, except the last (buys just enough to finish).

    Dynamic programming over stations sorted by mile:
        best[i] = cheapest way to arrive at station i and fill up there
                = min over earlier stops p within range of
                      best[p] + (miles driven since p) / mpg * price[i] + stop_penalty
    The start counts as a "stop" with a full tank and cost 0.
    `stop_penalty` (dollars) is only used for choosing; it is not reported as cost.
    It stops the plan from adding a stop just to save a few cents.
    """
    stations = [c for c in candidates if 0 < c.mile < total_miles]
    if total_miles <= max_range:
        return FuelPlan()

    miles = [0.0] + [c.mile for c in stations]  # node 0 = start
    n = len(miles)
    best = [math.inf] * n
    parent = [None] * n
    best[0] = 0.0

    lo = 0  # sliding window: earliest node within max_range of node i
    for i in range(1, n):
        while miles[i] - miles[lo] > max_range:
            lo += 1
        price = stations[i - 1].station.price
        for p in range(lo, i):
            if best[p] == math.inf:
                continue
            cost = best[p] + (miles[i] - miles[p]) / mpg * price + stop_penalty
            if cost < best[i]:
                best[i], parent[i] = cost, p

    # Last stop k (partial fill) after full-fill stop p.
    final, final_pair = math.inf, None
    for k in range(1, n):
        if total_miles - miles[k] > max_range:
            continue
        price = stations[k - 1].station.price
        for p in range(k - 1, -1, -1):
            if miles[k] - miles[p] > max_range:
                break
            if best[p] == math.inf:
                continue
            need = max(0.0, total_miles - miles[p] - max_range)  # miles of fuel to buy at k
            cost = best[p] + need / mpg * price + stop_penalty
            if need > 0 and cost < final:
                final, final_pair = cost, (p, k)

    if final_pair is None:
        raise FuelPlanError(
            f"No fuel station within {max_range:.0f} miles after mile {_first_gap(miles, total_miles, max_range):.0f}."
        )

    # Walk the parent links back to the start to recover the chosen stops.
    p, last = final_pair
    chain = []
    while p:  # node 0 is the start
        chain.append(p)
        p = parent[p]
    chain.reverse()

    plan = FuelPlan()
    previous_mile = 0.0
    for node in chain:  # full fill-ups: refill what was burned since the previous stop
        plan.add(stations[node - 1], (miles[node] - previous_mile) / mpg)
        previous_mile = miles[node]
    # Final stop: buy only what's missing to reach the destination.
    plan.add(stations[last - 1], (total_miles - previous_mile - max_range) / mpg)
    return plan


def _first_gap(miles, total_miles, max_range):
    """Mile where the next station (or the destination) is out of range."""
    stops = miles + [total_miles]
    return next((a for a, b in zip(stops, stops[1:]) if b - a > max_range), 0.0)
