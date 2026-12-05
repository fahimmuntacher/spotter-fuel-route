from decimal import Decimal
from unittest import mock

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from routing.geo import Place, PlaceIndex, decode_polyline, haversine_miles, in_usa_bounds, normalize_place_name
from routing.models import FuelStation
from routing.services import directions, planner
from routing.services.exceptions import FuelPlanError, NoRouteFound
from routing.services.fuel_optimizer import (
    Candidate,
    Station,
    StationGrid,
    cumulative_miles,
    find_stations_along_route,
    plan_fuel_stops,
)
from routing.services.directions import Route
from routing.services.geocoding import Location


class GeoTests(SimpleTestCase):
    def test_decode_polyline_matches_reference_example(self):
        # Example from Google's polyline format documentation.
        points = decode_polyline("_p~iF~ps|U_ulLnnqC_mqNvxq`@")
        self.assertEqual(points, [(38.5, -120.2), (40.7, -120.95), (43.252, -126.453)])

    def test_haversine(self):
        # New York -> Los Angeles is ~2,445 miles as the crow flies.
        self.assertAlmostEqual(haversine_miles(40.7128, -74.0060, 34.0522, -118.2437), 2445, delta=5)

    def test_place_names_normalize_common_abbreviations(self):
        self.assertEqual(normalize_place_name("St. Louis"), normalize_place_name("Saint Louis"))
        self.assertEqual(normalize_place_name("Ft Worth"), normalize_place_name("FORT WORTH"))
        index = PlaceIndex([Place("Saint Johns", "FL", 30.0, -81.5)])
        self.assertIsNotNone(index.lookup("st johns", "fl"))


def candidates(*specs):
    """specs: (mile, price) pairs -> Candidates sorted by mile."""
    return [Candidate(Station(i, 0, 0, price), mile, 0) for i, (mile, price) in enumerate(specs)]


class FuelOptimizerTests(SimpleTestCase):
    def test_short_trip_needs_no_stops(self):
        plan = plan_fuel_stops(candidates((100, 3.0)), total_miles=300, max_range=500, mpg=10)
        self.assertEqual(plan.stops, [])
        self.assertEqual(plan.total_cost, 0)

    def test_picks_the_cheaper_reachable_station(self):
        # Need 300 more miles of fuel than the starting tank holds.
        plan = plan_fuel_stops(candidates((300, 4.0), (450, 3.0)), total_miles=800, max_range=500, mpg=10)
        self.assertEqual([(s.candidate.mile, round(s.gallons, 2)) for s in plan.stops], [(450, 30.0)])
        self.assertAlmostEqual(plan.total_cost, 90.0)

    def test_stop_penalty_avoids_stops_that_save_only_cents(self):
        cands = candidates((450, 3.00), (500, 3.00), (520, 2.99))
        # Without a penalty: fill at mile 450 ($135) + 5 gal at $2.99 = $149.95, beats one stop at $150.
        cheapest = plan_fuel_stops(cands, total_miles=1000, max_range=500, mpg=10)
        self.assertEqual(len(cheapest.stops), 2)
        self.assertAlmostEqual(cheapest.total_cost, 149.95)
        # A $5 penalty per stop makes the single $150 stop the better plan.
        practical = plan_fuel_stops(cands, total_miles=1000, max_range=500, mpg=10, stop_penalty=5)
        self.assertEqual([s.candidate.mile for s in practical.stops], [500])
        self.assertAlmostEqual(practical.total_cost, 150.0)

    def test_never_runs_dry(self):
        cands = candidates(*[(m, 3 + (m % 7) / 10) for m in range(40, 3000, 60)])
        plan = plan_fuel_stops(cands, total_miles=3000, max_range=500, mpg=10, stop_penalty=5)
        fuel, position = 500.0, 0.0
        for stop in plan.stops:
            fuel -= stop.candidate.mile - position
            self.assertGreaterEqual(fuel, -1e-6)
            fuel += stop.gallons * 10
            self.assertLessEqual(fuel, 500 + 1e-6)
            position = stop.candidate.mile
        self.assertAlmostEqual(fuel - (3000 - position), 0, places=6)  # arrives empty: nothing wasted

    def test_gap_longer_than_range_is_an_error(self):
        with self.assertRaises(FuelPlanError):
            plan_fuel_stops(candidates((300, 3.0), (900, 3.0)), total_miles=1000, max_range=500, mpg=10)

    def test_corridor_search_only_keeps_nearby_stations(self):
        # A straight east-west route along latitude 40.
        points = [(40.0, -100.0 + i * 0.01) for i in range(500)]  # ~265 miles
        near = Station(1, 40.05, -99.0, 3.0)   # ~3.5 mi off route
        far = Station(2, 40.5, -99.0, 2.0)     # ~35 mi off route
        found = find_stations_along_route(points, cumulative_miles(points), StationGrid([near, far]), 10)
        self.assertEqual([c.station.id for c in found], [1])
        self.assertAlmostEqual(found[0].mile, 53, delta=1)


@override_settings(VEHICLE_MAX_RANGE_MILES=500, VEHICLE_MPG=10, STATION_SEARCH_RADIUS_MILES=10, ORS_API_KEY="")
class RouteApiTests(TestCase):
    def setUp(self):
        cache.clear()
        planner.reset_station_grid()
        # Stations along latitude 40, every ~100 miles, alternating prices.
        for i, lon in enumerate([-99.0, -97.0, -95.0, -93.0, -91.0]):
            FuelStation.objects.create(
                opis_id=i + 1, name=f"Stop {i + 1}", address="I-80", city="Town", state="NE",
                rack_id=1, retail_price=Decimal("3.5") if i % 2 else Decimal("3.0"),
                latitude=40.0, longitude=lon,
            )
        points = [(40.0, -100.0 + i * 0.02) for i in range(551)]  # ~585 miles east
        self.route = Route(distance_miles=cumulative_miles(points)[-1], duration_hours=9.5, points=points)

    def test_get_returns_route_stops_and_cost(self):
        with mock.patch("routing.services.directions.fetch_route", return_value=self.route) as fetch:
            resp = self.client.get(reverse("routing:route-plan"), {"start": "40,-100", "finish": "40,-89"})
            again = self.client.get(reverse("routing:route-plan"), {"start": "40,-100", "finish": "40,-89"})

        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        self.assertEqual(body["route"]["geometry"]["type"], "LineString")
        self.assertGreaterEqual(body["summary"]["number_of_stops"], 1)
        self.assertAlmostEqual(
            body["summary"]["total_fuel_cost"], sum(s["cost"] for s in body["fuel_stops"]), places=1
        )
        self.assertIn("/api/route/map/", body["map_url"])
        # Second request is served from cache: still exactly one routing call.
        self.assertTrue(again.json()["cached"])
        fetch.assert_called_once()

    def test_post_json_body(self):
        with mock.patch("routing.services.directions.fetch_route", return_value=self.route):
            resp = self.client.post(
                reverse("routing:route-plan"), {"start": "40,-100", "finish": "40,-89"}, content_type="application/json"
            )
        self.assertEqual(resp.status_code, 200, resp.content)

    def test_missing_parameter_is_400(self):
        resp = self.client.get(reverse("routing:route-plan"), {"start": "40,-100"})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("finish", resp.json())

    def test_location_outside_usa_is_400(self):
        resp = self.client.get(reverse("routing:route-plan"), {"start": "51.5,-0.12", "finish": "40,-89"})
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["error"], "location_not_found")

    def test_map_page_renders(self):
        with mock.patch("routing.services.directions.fetch_route", return_value=self.route):
            resp = self.client.get(reverse("routing:route-map"), {"start": "40,-100", "finish": "40,-89"})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "leaflet")


class DirectionsProviderTests(SimpleTestCase):
    """Parse each provider's documented response format (no network)."""

    start = Location("a", "A", 38.5, -120.2, "coordinates")
    finish = Location("b", "B", 43.252, -126.453, "coordinates")
    polyline = "_p~iF~ps|U_ulLnnqC_mqNvxq`@"

    def fake(self, payload):
        resp = mock.Mock()
        resp.json.return_value = payload
        return mock.patch("routing.services.directions.requests.request", return_value=resp)

    @override_settings(ORS_API_KEY="test-key")
    def test_openrouteservice(self):
        payload = {"routes": [{"summary": {"distance": 512.3, "duration": 27000}, "geometry": self.polyline}]}
        with self.fake(payload) as req:
            route = directions.fetch_route(self.start, self.finish)
        self.assertEqual(route.provider, "openrouteservice")
        self.assertEqual(route.distance_miles, 512.3)
        self.assertEqual(route.points[-1], (43.252, -126.453))
        method, url = req.call_args.args
        self.assertEqual(method, "post")
        self.assertIn("/v2/directions/driving-hgv", url)
        self.assertEqual(req.call_args.kwargs["headers"]["Authorization"], "test-key")
        self.assertEqual(req.call_args.kwargs["json"]["coordinates"][0], [-120.2, 38.5])  # lon, lat

    @override_settings(ORS_API_KEY="test-key")
    def test_openrouteservice_route_not_found(self):
        with self.fake({"error": {"code": 2009, "message": "Route could not be found"}}):
            with self.assertRaises(NoRouteFound):
                directions.fetch_route(self.start, self.finish)

    @override_settings(ORS_API_KEY="")
    def test_osrm_used_without_key(self):
        payload = {"code": "Ok", "routes": [{"distance": 160934.4, "duration": 7200, "geometry": self.polyline}]}
        with self.fake(payload) as req:
            route = directions.fetch_route(self.start, self.finish)
        self.assertEqual(route.provider, "osrm")
        self.assertAlmostEqual(route.distance_miles, 100.0)
        self.assertIn("-120.2,38.5;-126.453,43.252", req.call_args.args[1])


class GeocodingTests(SimpleTestCase):
    """'City, ST' inputs resolve from data/us_places.csv with no network call."""

    def test_city_state_variants(self):
        from routing.services.geocoding import resolve_location

        with mock.patch("routing.services.geocoding.requests.get") as http:
            for query in ["Dallas, TX", "dallas, texas", "St. Louis, MO", "Saint Louis, Missouri, USA"]:
                loc = resolve_location(query)
                self.assertEqual(loc.source, "local", query)
                self.assertTrue(in_usa_bounds(loc.lat, loc.lon))
            http.assert_not_called()


class IndexTests(SimpleTestCase):
    def test_api_index_lists_endpoints(self):
        resp = self.client.get("/api/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("plan_route", resp.json()["endpoints"])

    def test_root_and_no_slash_redirect_to_index(self):
        self.assertRedirects(self.client.get("/"), "/api/", fetch_redirect_response=False)
        self.assertRedirects(self.client.get("/api"), "/api/", status_code=301, fetch_redirect_response=False)
