from django.urls import path

from . import views

app_name = "routing"

urlpatterns = [
    path("", views.api_index, name="index"),
    path("health/", views.health, name="health"),
    path("route/", views.RoutePlanView.as_view(), name="route-plan"),
    path("route/map/", views.route_map, name="route-map"),
]
