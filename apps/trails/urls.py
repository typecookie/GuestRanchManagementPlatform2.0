from django.urls import path

from . import api, views

app_name = "trails"

urlpatterns = [
    path("api/locations/", api.location_update, name="api_location_update"),
    path("home-assistant/", views.home_assistant_check, name="home_assistant_check"),
    path("home-assistant/settings/", views.home_assistant_settings, name="home_assistant_settings"),
    path("home-assistant/receiver/", views.location_receiver_settings, name="location_receiver_settings"),
    path("", views.trail_list, name="trail_list"),
    path("new/", views.trail_create, name="trail_create"),
    path("<int:pk>/", views.trail_detail, name="trail_detail"),
    path("<int:pk>/edit/", views.trail_update, name="trail_update"),
]
