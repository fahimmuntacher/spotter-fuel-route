from urllib.parse import urlencode

from django.shortcuts import render
from django.urls import reverse
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response
from rest_framework.views import APIView

from .serializers import RouteRequestSerializer
from .services.exceptions import RoutePlannerError
from .services.planner import plan_trip


@api_view(["GET"])
def api_index(request):
    """GET /api/ - lists the endpoints, with a ready-to-click example."""
    example = urlencode({"start": "New York, NY", "finish": "Los Angeles, CA"})
    url = request.build_absolute_uri
    return Response({
        "endpoints": {
            "plan_route": {
                "url": url(reverse("routing:route-plan")),
                "methods": ["GET", "POST"],
                "params": {"start": "'City, ST', 'lat,lon' or a US address", "finish": "same as start"},
                "example": url(reverse("routing:route-plan")) + "?" + example,
            },
            "route_map": {
                "url": url(reverse("routing:route-map")),
                "example": url(reverse("routing:route-map")) + "?" + example,
            },
            "health": url(reverse("routing:health")),
        }
    })


@api_view(["GET"])
def health(request):
    return Response({"status": "ok"})


class RoutePlanView(APIView):
    """
    Plan a trip with the cheapest fuel stops.

    GET  /api/route/?start=Dallas, TX&finish=Chicago, IL
    POST /api/route/   {"start": "Dallas, TX", "finish": "Chicago, IL"}

    `start`/`finish` accept "City, ST", "lat,lon" or a free-form US address.
    """

    def get(self, request):
        return self._plan(request, request.query_params)

    def post(self, request):
        return self._plan(request, request.data)

    def _plan(self, request, data):
        serializer = RouteRequestSerializer(data=data)
        serializer.is_valid(raise_exception=True)  # -> 400 with field errors
        start, finish = serializer.validated_data["start"], serializer.validated_data["finish"]

        try:
            result = plan_trip(start, finish)
        except RoutePlannerError as exc:
            return Response({"error": exc.code, "detail": exc.message}, status=exc.status_code)

        map_path = reverse("routing:route-map") + "?" + urlencode({"start": start, "finish": finish})
        return Response({**result, "map_url": request.build_absolute_uri(map_path)}, status=status.HTTP_200_OK)


def route_map(request):
    """HTML map (Leaflet + OpenStreetMap tiles) of the same plan.

    Re-uses the cached plan from the API call, so it costs no extra routing call.
    """
    serializer = RouteRequestSerializer(data=request.GET)
    if not serializer.is_valid():
        return render(request, "routing/map.html", {"error": serializer.errors}, status=400)
    try:
        plan = plan_trip(serializer.validated_data["start"], serializer.validated_data["finish"])
    except RoutePlannerError as exc:
        return render(request, "routing/map.html", {"error": exc.message}, status=exc.status_code)
    return render(request, "routing/map.html", {"plan": plan})
