from django.contrib import admin

from .models import LatestStaffLocation, StaffTracker, Trail


@admin.register(StaffTracker)
class StaffTrackerAdmin(admin.ModelAdmin):
    list_display = [
        "device_id",
        "employee",
        "label",
        "is_active",
        "updated_at",
    ]
    list_filter = [
        "is_active",
    ]
    search_fields = [
        "device_id",
        "label",
        "employee__first_name",
        "employee__last_name",
    ]


@admin.register(LatestStaffLocation)
class LatestStaffLocationAdmin(admin.ModelAdmin):
    list_display = [
        "tracker",
        "latitude",
        "longitude",
        "accuracy_m",
        "observed_at",
        "received_at",
    ]
    readonly_fields = [
        "tracker",
        "latitude",
        "longitude",
        "altitude_m",
        "accuracy_m",
        "observed_at",
        "received_at",
    ]

    def has_add_permission(self, request):
        return False


@admin.register(Trail)
class TrailAdmin(admin.ModelAdmin):
    list_display = [
        "name",
        "status",
        "source_format",
        "point_count",
        "distance_m",
        "updated_at",
    ]
    list_filter = [
        "status",
        "source_format",
    ]
    search_fields = [
        "name",
        "description",
        "notes",
        "status_note",
        "source_filename",
    ]
    readonly_fields = [
        "source_filename",
        "source_format",
        "point_count",
        "distance_m",
        "elevation_gain_m",
        "elevation_loss_m",
        "min_elevation_m",
        "max_elevation_m",
        "created_at",
        "updated_at",
    ]
