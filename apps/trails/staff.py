"""
Staff position classification for trail maps.

Only the latest position per registered tracker exists. Each one is
classified relative to the trail(s) shown, taking freshness and reported GPS
accuracy into account so a drifting or old fix is not reported as "off trail".
This is an operational aid, not emergency-grade tracking.
"""
from dataclasses import dataclass

from django.conf import settings
from django.utils import timezone

from .geo import distance_to_route_m
from .models import StaffTracker

DEFAULT_BUFFER_M = 50
DEFAULT_STALE_SECONDS = 15 * 60
DEFAULT_LOW_ACCURACY_M = 100


class PositionState:
    ON_TRAIL = "on_trail"
    NEAR_BOUNDARY = "near_boundary"
    OFF_TRAIL = "off_trail"
    STALE = "stale"
    LOW_ACCURACY = "low_accuracy"
    NO_POSITION = "no_position"

    LABELS = {
        ON_TRAIL: "On trail",
        NEAR_BOUNDARY: "Near trail edge",
        OFF_TRAIL: "Off trail",
        STALE: "Stale position",
        LOW_ACCURACY: "Low GPS accuracy",
        NO_POSITION: "No position yet",
    }

    COLORS = {
        ON_TRAIL: "#2f855a",
        NEAR_BOUNDARY: "#d69e2e",
        OFF_TRAIL: "#c53030",
        STALE: "#718096",
        LOW_ACCURACY: "#805ad5",
        NO_POSITION: "#a0aec0",
    }

    BADGES = {
        ON_TRAIL: "badge-success",
        NEAR_BOUNDARY: "badge-warning",
        OFF_TRAIL: "badge-danger",
        STALE: "badge-neutral",
        LOW_ACCURACY: "badge-neutral",
        NO_POSITION: "badge-neutral",
    }


def tracking_settings():
    return {
        "buffer_m": float(getattr(settings, "TRAILS_OFF_TRAIL_BUFFER_M", DEFAULT_BUFFER_M)),
        "stale_seconds": int(getattr(settings, "TRAILS_STAFF_STALE_SECONDS", DEFAULT_STALE_SECONDS)),
        "low_accuracy_m": float(getattr(settings, "TRAILS_LOW_ACCURACY_M", DEFAULT_LOW_ACCURACY_M)),
    }


def classify_position(distance_m, accuracy_m, age_seconds, config=None):
    """
    Classify one position.

    * stale – older than the freshness window (location may have changed).
    * low_accuracy – the device reports a GPS error larger than the limit.
    * on_trail – within the buffer of the route.
    * near_boundary – outside the buffer, but within it once GPS error is allowed for.
    * off_trail – outside the buffer even after allowing for GPS error.
    """
    config = config or tracking_settings()
    if age_seconds > config["stale_seconds"]:
        return PositionState.STALE
    if accuracy_m is not None and accuracy_m > config["low_accuracy_m"]:
        return PositionState.LOW_ACCURACY
    if distance_m is None:
        return PositionState.OFF_TRAIL
    if distance_m <= config["buffer_m"]:
        return PositionState.ON_TRAIL
    if distance_m - (accuracy_m or 0) <= config["buffer_m"]:
        return PositionState.NEAR_BOUNDARY
    return PositionState.OFF_TRAIL


@dataclass
class StaffPosition:
    tracker: StaffTracker
    state: str
    latitude: float | None = None
    longitude: float | None = None
    accuracy_m: float | None = None
    observed_at: object = None
    age_seconds: int | None = None
    distance_m: float | None = None
    nearest_trail: object = None

    @property
    def employee_name(self):
        return self.tracker.employee.full_name

    @property
    def state_label(self):
        return PositionState.LABELS[self.state]

    @property
    def state_badge(self):
        return PositionState.BADGES[self.state]

    @property
    def has_position(self):
        return self.state != PositionState.NO_POSITION


def staff_positions(trails, now=None, config=None):
    """Return a StaffPosition for every active tracker, relative to the given trails."""
    config = config or tracking_settings()
    now = now or timezone.now()
    trails = [trail for trail in trails if trail.route]

    trackers = (
        StaffTracker.objects.filter(is_active=True)
        .select_related("employee", "latest_location")
        .order_by("employee__last_name", "employee__first_name", "device_id")
    )

    positions = []
    for tracker in trackers:
        location = getattr(tracker, "latest_location", None)
        if location is None:
            positions.append(StaffPosition(tracker=tracker, state=PositionState.NO_POSITION))
            continue

        nearest_trail = None
        nearest_distance = None
        for trail in trails:
            distance = distance_to_route_m(location.longitude, location.latitude, trail.route)
            if distance is not None and (nearest_distance is None or distance < nearest_distance):
                nearest_trail = trail
                nearest_distance = distance

        age_seconds = max(0, int((now - location.observed_at).total_seconds()))
        positions.append(StaffPosition(
            tracker=tracker,
            state=classify_position(nearest_distance, location.accuracy_m, age_seconds, config),
            latitude=location.latitude,
            longitude=location.longitude,
            accuracy_m=location.accuracy_m,
            observed_at=location.observed_at,
            age_seconds=age_seconds,
            distance_m=round(nearest_distance, 1) if nearest_distance is not None else None,
            nearest_trail=nearest_trail,
        ))
    return positions


def staff_feature_collection(positions):
    """GeoJSON points for positions that have a location (consumed by trails_map.js)."""
    features = []
    for position in positions:
        if not position.has_position:
            continue
        features.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [position.longitude, position.latitude]},
            "properties": {
                "name": position.employee_name,
                "deviceId": position.tracker.device_id,
                "label": position.tracker.label,
                "state": position.state,
                "stateLabel": position.state_label,
                "observedAt": position.observed_at.isoformat(),
                "ageSeconds": position.age_seconds,
                "accuracyM": position.accuracy_m,
                "distanceM": position.distance_m,
                "trailName": position.nearest_trail.name if position.nearest_trail else None,
            },
        })
    return {"type": "FeatureCollection", "features": features}
