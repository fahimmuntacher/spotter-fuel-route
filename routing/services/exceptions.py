"""Errors raised by the services. Each carries the HTTP status the API should use."""


class RoutePlannerError(Exception):
    status_code = 400
    code = "error"

    def __init__(self, message):
        super().__init__(message)
        self.message = message


class LocationNotFound(RoutePlannerError):
    status_code = 400
    code = "location_not_found"


class RoutingServiceError(RoutePlannerError):
    status_code = 502
    code = "routing_service_error"


class NoRouteFound(RoutePlannerError):
    status_code = 422
    code = "no_route_found"


class FuelPlanError(RoutePlannerError):
    status_code = 422
    code = "unreachable_fuel_gap"
