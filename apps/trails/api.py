"""
Location ingest API for external location sources: the Home Assistant
automation in ``services/home_assistant/`` or the Meshtastic MQTT bridge.

Sources never touch the database: they POST JSON to
``/trails/api/locations/`` with ``Authorization: Bearer <token>``.
Only registered, active ``StaffTracker`` devices are accepted, and only the
latest position per tracker is stored.
"""
import json
import math
from datetime import datetime, timedelta, timezone as dt_timezone

from django.conf import settings
from django.db import transaction
from django.http import JsonResponse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .models import LatestStaffLocation, StaffTracker, normalize_device_id
from .receiver import token_configured, token_matches

MAX_BODY_BYTES = 4096


class LocationPayloadError(ValueError):
    pass


def _error(status, message, **extra):
    response = JsonResponse({"status": "error", "error": message, **extra}, status=status)
    if status == 401:
        response["WWW-Authenticate"] = 'Bearer realm="trails-location-api"'
    return response


def _bearer_token(request):
    header = request.META.get("HTTP_AUTHORIZATION", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer":
        return ""
    return token.strip()


def _number(payload, key, required=True, minimum=None, maximum=None):
    value = payload.get(key)
    if value is None or value == "":
        if required:
            raise LocationPayloadError(f"'{key}' is required.")
        return None
    if isinstance(value, bool):
        raise LocationPayloadError(f"'{key}' must be a number.")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise LocationPayloadError(f"'{key}' must be a number.")
    if not math.isfinite(number):
        raise LocationPayloadError(f"'{key}' must be a finite number.")
    if minimum is not None and number < minimum:
        raise LocationPayloadError(f"'{key}' must be at least {minimum}.")
    if maximum is not None and number > maximum:
        raise LocationPayloadError(f"'{key}' must be at most {maximum}.")
    return number


def _observed_at(payload):
    value = payload.get("observed_at")
    if value is None or value == "":
        raise LocationPayloadError("'observed_at' is required.")

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            observed = datetime.fromtimestamp(float(value), tz=dt_timezone.utc)
        except (OverflowError, OSError, ValueError):
            raise LocationPayloadError("'observed_at' is not a valid timestamp.")
    elif isinstance(value, str):
        try:
            observed = parse_datetime(value.strip())
        except ValueError:
            observed = None
        if observed is None:
            raise LocationPayloadError("'observed_at' must be an ISO 8601 datetime or Unix timestamp.")
        if timezone.is_naive(observed):
            raise LocationPayloadError("'observed_at' must include a timezone offset (e.g. 'Z').")
    else:
        raise LocationPayloadError("'observed_at' must be an ISO 8601 datetime or Unix timestamp.")

    now = timezone.now()
    max_future = getattr(settings, "TRAILS_LOCATION_MAX_FUTURE_SECONDS", 300)
    max_age = getattr(settings, "TRAILS_LOCATION_MAX_AGE_SECONDS", 86400)
    if observed > now + timedelta(seconds=max_future):
        raise LocationPayloadError("'observed_at' is too far in the future; check the device clock.")
    if observed < now - timedelta(seconds=max_age):
        raise LocationPayloadError("'observed_at' is too old to be a current position.")
    return observed


def parse_location_payload(payload):
    if not isinstance(payload, dict):
        raise LocationPayloadError("Request body must be a JSON object.")

    device_id = payload.get("device_id")
    if not isinstance(device_id, str) or not device_id.strip():
        raise LocationPayloadError("'device_id' is required.")
    if len(device_id.strip()) > 64:
        raise LocationPayloadError("'device_id' is too long.")

    latitude = _number(payload, "latitude", minimum=-90, maximum=90)
    longitude = _number(payload, "longitude", minimum=-180, maximum=180)
    if latitude == 0 and longitude == 0:
        raise LocationPayloadError("Position 0,0 indicates the device has no GPS fix.")

    return {
        "device_id": normalize_device_id(device_id),
        "latitude": latitude,
        "longitude": longitude,
        "altitude_m": _number(payload, "altitude_m", required=False, minimum=-500, maximum=10000),
        "accuracy_m": _number(payload, "accuracy_m", required=False, minimum=0, maximum=100000),
        "observed_at": _observed_at(payload),
    }


@csrf_exempt
@require_POST
def location_update(request):
    if not token_configured():
        return _error(503, "The location API is not configured on this server.")

    if getattr(settings, "TRAILS_LOCATION_API_REQUIRE_HTTPS", False) and not request.is_secure():
        return _error(403, "HTTPS is required.")

    provided_token = _bearer_token(request)
    if not token_matches(provided_token):
        return _error(401, "Missing or invalid bearer token.")

    if len(request.body) > MAX_BODY_BYTES:
        return _error(413, "Request body is too large.")

    try:
        payload = json.loads(request.body.decode("utf-8"))
        data = parse_location_payload(payload)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _error(400, "Request body must be valid JSON.")
    except LocationPayloadError as exc:
        return _error(400, str(exc))

    with transaction.atomic():
        tracker = (
            StaffTracker.objects.select_for_update()
            .filter(device_id=data["device_id"], is_active=True)
            .first()
        )
        if tracker is None:
            return _error(403, "Unknown or inactive device.", device_id=data["device_id"])

        location = LatestStaffLocation.objects.select_for_update().filter(tracker=tracker).first()
        if location and location.observed_at >= data["observed_at"]:
            return JsonResponse({
                "status": "ignored",
                "reason": "out_of_order",
                "device_id": tracker.device_id,
                "latest_observed_at": location.observed_at.isoformat(),
            })

        if location is None:
            location = LatestStaffLocation(tracker=tracker)
        location.latitude = data["latitude"]
        location.longitude = data["longitude"]
        location.altitude_m = data["altitude_m"]
        location.accuracy_m = data["accuracy_m"]
        location.observed_at = data["observed_at"]
        location.save()

    return JsonResponse({
        "status": "updated",
        "device_id": tracker.device_id,
        "observed_at": location.observed_at.isoformat(),
    })
