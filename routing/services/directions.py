"""Driving directions from a free routing API. Exactly one HTTP call per route.

Two providers, same output (a `Route`):
  * OpenRouteService (ORS): used when ORS_API_KEY is set. Free key, fast
    servers, and a heavy-goods-vehicle (truck) profile.
  * OSRM public server: used otherwise. No key needed, but the demo server is
    rate-limited and can be slow to send long routes.

Both return the road geometry as an encoded polyline, which is about 10x smaller
than a GeoJSON coordinate list.
"""

import logging
import time
from dataclasses import dataclass

import requests
from django.conf import settings

from routing.geo import METERS_PER_MILE, decode_polyline

from .exceptions import NoRouteFound, RoutingServiceError

logger = logging.getLogger(__name__)


@dataclass
class Route:
    distance_miles: float
    duration_hours: float
    points: list  # [(lat, lon), ...] following the roads
    provider: str = ""


def fetch_route(start, finish):
    provider = _ors_route if settings.ORS_API_KEY else _osrm_route
    began = time.perf_counter()
    route = provider(start, finish)
    logger.info(
        "%s route: %.0f mi, %d points in %.2fs",
        route.provider, route.distance_miles, len(route.points), time.perf_counter() - began,
    )
    return route


def _ors_route(start, finish):
    url = f"{settings.ORS_BASE_URL}/v2/directions/{settings.ORS_PROFILE}"
    body = {
        "coordinates": [[start.lon, start.lat], [finish.lon, finish.lat]],  # ORS wants [lon, lat]
        "units": "mi",
        "instructions": False,
    }
    headers = {"Authorization": settings.ORS_API_KEY, "User-Agent": settings.HTTP_USER_AGENT}
    data = _request("post", url, json=body, headers=headers)

    if "error" in data or not data.get("routes"):
        error = data.get("error") or {}
        message = error.get("message", "unknown error") if isinstance(error, dict) else str(error)
        # 2009 = route not found, 2010 = no road near a point, 2004 = route too long
        if isinstance(error, dict) and error.get("code") in {2004, 2009, 2010}:
            raise NoRouteFound(f"No drivable route: {message}")
        raise RoutingServiceError(f"Routing service error: {message}")

    route = data["routes"][0]
    return Route(
        distance_miles=route["summary"]["distance"],
        duration_hours=route["summary"]["duration"] / 3600,
        points=decode_polyline(route["geometry"]),
        provider="openrouteservice",
    )


def _osrm_route(start, finish):
    coords = f"{start.lon},{start.lat};{finish.lon},{finish.lat}"  # OSRM wants lon,lat
    url = f"{settings.OSRM_BASE_URL}/route/v1/driving/{coords}"
    params = {"overview": "full", "geometries": "polyline", "steps": "false"}
    data = _request("get", url, params=params, headers={"User-Agent": settings.HTTP_USER_AGENT})

    if data.get("code") != "Ok" or not data.get("routes"):
        if data.get("code") in {"NoRoute", "NoSegment"}:
            raise NoRouteFound("No drivable route between these locations.")
        raise RoutingServiceError(f"Routing service error: {data.get('message') or data.get('code')}")

    route = data["routes"][0]
    return Route(
        distance_miles=route["distance"] / METERS_PER_MILE,
        duration_hours=route["duration"] / 3600,
        points=decode_polyline(route["geometry"]),
        provider="osrm",
    )


def _request(method, url, **kwargs):
    try:
        resp = requests.request(method, url, timeout=settings.ROUTING_REQUEST_TIMEOUT, **kwargs)
        return resp.json()  # both APIs send a JSON error body on 4xx
    except requests.Timeout as exc:
        raise RoutingServiceError("Routing service timed out; please retry.") from exc
    except (requests.RequestException, ValueError) as exc:
        raise RoutingServiceError(f"Routing service unavailable: {exc}") from exc
