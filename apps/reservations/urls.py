from django.urls import path

from . import views


app_name = "reservations"

urlpatterns = [
    path("", views.reservation_list, name="reservation_list"),
    path("grid/", views.reservation_grid, name="reservation_grid"),
    path("grid/reorder-cabins/", views.reorder_cabins, name="reorder_cabins"),
    path("new/", views.reservation_create, name="reservation_create"),
    path("operating-dates/", views.operating_dates_list, name="operating_dates_list"),
    path("operating-dates/new/", views.operating_season_create, name="operating_season_create"),
    path("operating-dates/reset-defaults/", views.operating_season_reset_defaults, name="operating_season_reset_defaults"),
    path("operating-dates/<int:pk>/edit/", views.operating_season_update, name="operating_season_update"),
    path("operating-dates/<int:pk>/delete/", views.operating_season_delete, name="operating_season_delete"),
    path("operating-dates/<int:pk>/staffing/", views.operating_season_staffing_plan, name="operating_season_staffing_plan"),

    path("<int:pk>/", views.reservation_detail, name="reservation_detail"),
    path("<int:pk>/edit/", views.reservation_update, name="reservation_update"),

    path(
        "<int:pk>/cabins/new/",
        views.reservation_cabin_create,
        name="reservation_cabin_create",
    ),
    path(
        "cabins/<int:pk>/delete/",
        views.reservation_cabin_delete,
        name="reservation_cabin_delete",
    ),

    path(
        "<int:pk>/flights/new/",
        views.reservation_flight_create,
        name="reservation_flight_create",
    ),
    path(
        "flights/<int:pk>/edit/",
        views.reservation_flight_update,
        name="reservation_flight_update",
    ),
    path(
        "flights/<int:pk>/delete/",
        views.reservation_flight_delete,
        name="reservation_flight_delete",
    ),

    path(
        "<int:pk>/guests/new/",
        views.reservation_guest_create,
        name="reservation_guest_create",
    ),
    path(
        "<int:pk>/guests/new-client/",
        views.reservation_guest_create_new_client,
        name="reservation_guest_create_new_client",
    ),
    path(
        "<int:pk>/guests/add-household/",
        views.reservation_add_household_guests,
        name="reservation_add_household_guests",
    ),
    path(
        "<int:pk>/guests/add-travel-group/",
        views.reservation_add_travel_group_guests,
        name="reservation_add_travel_group_guests",
    ),
    path(
        "guests/<int:pk>/edit/",
        views.reservation_guest_update,
        name="reservation_guest_update",
    ),
    path(
        "guests/<int:pk>/delete/",
        views.reservation_guest_delete,
        name="reservation_guest_delete",
    ),
    path(
        "api/<int:pk>/quick-add-item/",
        views.quick_add_reservation_item,
        name="quick_add_reservation_item",
    ),
    path(
        "guests/<int:pk>/assign-cabin/",
        views.reservation_guest_assign_cabin,
        name="reservation_guest_assign_cabin",
    ),
    path(
        "guests/<int:pk>/unassign-cabin/",
        views.reservation_guest_unassign_cabin,
        name="reservation_guest_unassign_cabin",
    ),
    path(
        "<int:pk>/toggle-deposit-request/",
        views.reservation_toggle_deposit_request,
        name="reservation_toggle_deposit_request",
    ),
    path(
        "<int:pk>/toggle-deposit-received/",
        views.reservation_toggle_deposit_received,
        name="reservation_toggle_deposit_received",
    ),
    path(
        "guests/<int:pk>/toggle-release/",
        views.reservation_guest_toggle_release,
        name="reservation_guest_toggle_release",
    ),
]