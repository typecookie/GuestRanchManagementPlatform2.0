"""Read-only connection and position checks against Home Assistant."""
import json
import math
import socket
import ssl
import urllib.error
import urllib.request
from datetime import timedelta, timezone as dt_timezone
from urllib.parse import urlsplit, urlunsplit

from django.conf import settings
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .geo import haversine_m
from .models import HomeAssistantConnection, StaffTracker


NOT_CONFIGURED_MESSAGE = (
    "Home Assistant is not configured. Save a URL and token in Home Assistant connection settings, "
    "or set TRAILS_HOME_ASSISTANT_URL and TRAILS_HOME_ASSISTANT_TOKEN on the Django server."
)


class HomeAssistantError(Exception):
    """An expected connection, authorization, or response error from Home Assistant."""


def normalize_base_url(value, example="http://homeassistant.local:8123"):
    """Validate a Home Assistant base URL and return it without a trailing slash."""
    value = (value or "").strip().rstrip("/")
    try:
        parts = urlsplit(value)
        if parts.scheme not in {"http", "https"} or not parts.netloc or not parts.hostname:
            raise ValueError
        if parts.username or parts.password or parts.query or parts.fragment:
            raise HomeAssistantError(
                "Use the base URL without a username, password, or URL parameters."
            )
        if parts.port is not None and not 1 <= parts.port <= 65535:
            raise ValueError
    except ValueError:
        raise HomeAssistantError(f"Enter an absolute HTTP or HTTPS URL, e.g. {example}.")
    return value


def connection_settings():
    """Return the effective Home Assistant connection settings and where they come from.

    A URL saved from the web interface replaces the environment settings as a whole, so an
    environment token is never sent to a URL entered in the web interface.
    """
    saved = HomeAssistantConnection.load()
    if saved is not None and saved.url:
        return {
            "source": "web",
            "url": saved.url,
            "token": saved.token,
            "verify_ssl": saved.verify_ssl,
            "timeout": saved.timeout_seconds,
        }

    url = getattr(settings, "TRAILS_HOME_ASSISTANT_URL", "")
    token = getattr(settings, "TRAILS_HOME_ASSISTANT_TOKEN", "")
    return {
        "source": "environment" if (url or token) else "none",
        "url": url,
        "token": token,
        "verify_ssl": getattr(settings, "TRAILS_HOME_ASSISTANT_VERIFY_SSL", True),
        "timeout": getattr(settings, "TRAILS_HOME_ASSISTANT_TIMEOUT_SECONDS", 5),
    }


class HomeAssistantClient:
    def __init__(self, base_url, token, verify_ssl=True, timeout=5):
        self.base_url = (base_url or "").strip().rstrip("/")
        self.token = (token or "").strip()
        self.verify_ssl = verify_ssl
        self.timeout = timeout

    @property
    def configured(self):
        return bool(self.base_url and self.token)

    @property
    def display_url(self):
        """Return the configured origin/path without credentials or URL parameters."""
        try:
            parts = urlsplit(self.base_url)
            if not parts.scheme or not parts.hostname:
                return ""
            hostname = parts.hostname
            if ":" in hostname and not hostname.startswith("["):
                hostname = f"[{hostname}]"
            netloc = hostname
            if parts.port:
                netloc = f"{netloc}:{parts.port}"
            return urlunsplit((parts.scheme, netloc, parts.path.rstrip("/"), "", ""))
        except ValueError:
            return ""

    def _api_url(self, endpoint):
        if not self.configured:
            raise HomeAssistantError(NOT_CONFIGURED_MESSAGE)

        parts = urlsplit(normalize_base_url(self.base_url))
        base_path = parts.path.rstrip("/")
        return urlunsplit((parts.scheme, parts.netloc, f"{base_path}/api/{endpoint.lstrip('/')}", "", ""))

    def get_json(self, endpoint):
        url = self._api_url(endpoint)
        request = urllib.request.Request(
            url,
            headers={
                "Accept": "application/json",
                "Authorization": f"Bearer {self.token}",
            },
            method="GET",
        )

        try:
            if urlsplit(url).scheme == "https":
                context = ssl.create_default_context() if self.verify_ssl else ssl._create_unverified_context()
                response = urllib.request.urlopen(request, timeout=self.timeout, context=context)
            else:
                response = urllib.request.urlopen(request, timeout=self.timeout)
            with response:
                body = response.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                raise HomeAssistantError("Home Assistant rejected the long-lived access token (HTTP 401).")
            if exc.code == 403:
                raise HomeAssistantError("Home Assistant denied API access for this token (HTTP 403).")
            raise HomeAssistantError(f"Home Assistant returned an unexpected HTTP {exc.code} response.")
        except urllib.error.URLError as exc:
            reason = exc.reason
            if isinstance(reason, ssl.SSLError):
                raise HomeAssistantError(
                    "Home Assistant's TLS certificate could not be verified. Check the URL/certificate, "
                    "or disable SSL verification only for a trusted LAN test."
                )
            if isinstance(reason, (TimeoutError, socket.timeout)):
                raise HomeAssistantError(f"Home Assistant did not respond within {self.timeout} seconds.")
            raise HomeAssistantError(f"Could not reach Home Assistant at {self.display_url or 'the configured URL'}.")
        except ssl.SSLError:
            raise HomeAssistantError(
                "Home Assistant's TLS certificate could not be verified. Check the URL/certificate, "
                "or disable SSL verification only for a trusted LAN test."
            )
        except (TimeoutError, socket.timeout):
            raise HomeAssistantError(f"Home Assistant did not respond within {self.timeout} seconds.")
        except OSError:
            raise HomeAssistantError(f"Could not reach Home Assistant at {self.display_url or 'the configured URL'}.")

        try:
            return json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise HomeAssistantError("Home Assistant returned an unexpected response instead of JSON.")


STATUS_LABELS = {
    "not_in_ha": "Not in Home Assistant",
    "unavailable": "Unavailable in Home Assistant",
    "no_coordinates": "No coordinates in Home Assistant",
    "no_matching_packet": "No matching received BSS packet",
    "not_received": "Not received by Django",
    "django_behind": "Django behind Home Assistant",
    "in_sync": "In sync",
}

BSS_DEVICE_ID_PREFIX = "bss|"


def bss_device_id(sensor_entity_id, callsign):
    """Return the registered tracker ID for one callsign reported by a BSS sensor."""
    if not isinstance(sensor_entity_id, str) or not isinstance(callsign, str):
        return None
    sensor_entity_id = sensor_entity_id.strip().lower()
    callsign = callsign.strip().lower()
    if (
        not sensor_entity_id.startswith("sensor.")
        or not callsign
        or "|" in sensor_entity_id
        or "|" in callsign
    ):
        return None
    device_id = f"{BSS_DEVICE_ID_PREFIX}{sensor_entity_id}|{callsign}"
    return device_id if len(device_id) <= 64 else None


def parse_bss_device_id(device_id):
    """Split a registered BSS tracker ID into its Home Assistant sensor and callsign."""
    if not isinstance(device_id, str):
        return None
    normalized_id = device_id.strip().lower()
    if not normalized_id.startswith(BSS_DEVICE_ID_PREFIX):
        return None
    sensor_entity_id, separator, callsign = normalized_id[len(BSS_DEVICE_ID_PREFIX):].partition("|")
    if not separator or bss_device_id(sensor_entity_id, callsign) != normalized_id:
        return None
    return sensor_entity_id, callsign


def _coordinate(value, minimum, maximum):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or not minimum <= number <= maximum:
        return None
    return number


def _parse_ha_datetime(value):
    if not isinstance(value, str):
        return None
    try:
        result = parse_datetime(value)
    except ValueError:
        return None
    if result is not None and timezone.is_naive(result):
        result = timezone.make_aware(result, timezone=dt_timezone.utc)
    return result


def _tracking_row(tracker, ha_state, bss_callsign=None):
    location = getattr(tracker, "latest_location", None)
    row = {
        "tracker": tracker,
        "entity_id": tracker.device_id,
        "home_assistant_state": None,
        "ha_latitude": None,
        "ha_longitude": None,
        "ha_last_updated": None,
        "django_location": location,
        "distance_m": None,
    }

    if ha_state is None:
        row["status"] = "not_in_ha"
    elif ha_state.get("state") in {"unavailable", "unknown"}:
        row["home_assistant_state"] = ha_state.get("state")
        row["status"] = "unavailable"
    else:
        attributes = ha_state.get("attributes")
        if not isinstance(attributes, dict):
            attributes = {}
        if bss_callsign is not None:
            packet_callsign = attributes.get("callsign")
            has_location_packet = (
                isinstance(packet_callsign, str)
                and packet_callsign.strip().lower() == bss_callsign
                and str(attributes.get("direction", "")).strip().lower() == "rx"
                and isinstance(attributes.get("location_hex"), str)
                and bool(attributes["location_hex"].strip())
            )
            if not has_location_packet:
                row["home_assistant_state"] = "Waiting for matching BSS location packet"
                row["status"] = "no_matching_packet"
                row["status_label"] = STATUS_LABELS[row["status"]]
                return row
            row["home_assistant_state"] = f"Received BSS packet from {packet_callsign.strip()}"
        else:
            row["home_assistant_state"] = ha_state.get("state")
        latitude = _coordinate(attributes.get("latitude"), -90, 90)
        longitude = _coordinate(attributes.get("longitude"), -180, 180)
        row["ha_last_updated"] = _parse_ha_datetime(ha_state.get("last_updated"))
        if latitude is None or longitude is None:
            row["status"] = "no_coordinates"
        elif latitude == 0 and longitude == 0:
            row["status"] = "no_coordinates"
        else:
            row["ha_latitude"] = latitude
            row["ha_longitude"] = longitude
            if location is None:
                row["status"] = "not_received"
            else:
                row["distance_m"] = round(
                    haversine_m(location.longitude, location.latitude, longitude, latitude), 1
                )
                ha_is_newer = (
                    row["ha_last_updated"] is not None
                    and row["ha_last_updated"] > location.observed_at + timedelta(seconds=60)
                )
                if ha_is_newer or row["distance_m"] > 25:
                    row["status"] = "django_behind"
                else:
                    row["status"] = "in_sync"

    row["status_label"] = STATUS_LABELS[row["status"]]
    return row


def run_check():
    config_settings = connection_settings()
    client = HomeAssistantClient(
        base_url=config_settings["url"],
        token=config_settings["token"],
        verify_ssl=config_settings["verify_ssl"],
        timeout=config_settings["timeout"],
    )
    result = {
        "settings_source": config_settings["source"],
        "configured": client.configured,
        "home_assistant_url": client.display_url,
        "connected": False,
        "error": None,
        "version": None,
        "location_name": None,
        "rows": [],
        "unregistered_entities": [],
    }
    if not client.configured:
        result["error"] = NOT_CONFIGURED_MESSAGE
        return result

    try:
        api_status = client.get_json("/")
        config = client.get_json("config")
        states = client.get_json("states")
        if not isinstance(api_status, dict) or not isinstance(config, dict) or not isinstance(states, list):
            raise HomeAssistantError("Home Assistant returned an unexpected API response structure.")
        if any(not isinstance(state, dict) for state in states):
            raise HomeAssistantError("Home Assistant returned an unexpected entity state.")
    except HomeAssistantError as exc:
        result["error"] = str(exc)
        return result

    result.update({
        "connected": True,
        "version": config.get("version"),
        "location_name": config.get("location_name"),
    })

    states_by_entity = {
        state.get("entity_id", "").lower(): state
        for state in states
        if isinstance(state.get("entity_id"), str)
    }
    active_trackers = list(
        StaffTracker.objects.filter(is_active=True).select_related("employee", "latest_location")
    )
    registered_ids = set(StaffTracker.objects.values_list("device_id", flat=True))
    rows = []
    for tracker in active_trackers:
        bss_source = parse_bss_device_id(tracker.device_id)
        if bss_source is None:
            rows.append(_tracking_row(tracker, states_by_entity.get(tracker.device_id)))
        else:
            sensor_entity_id, callsign = bss_source
            rows.append(_tracking_row(
                tracker,
                states_by_entity.get(sensor_entity_id),
                bss_callsign=callsign,
            ))
    result["rows"] = rows

    unregistered_entities = {
        entity_id
        for entity_id in states_by_entity
        if entity_id.startswith("device_tracker.") and entity_id not in registered_ids
    }
    for entity_id, state in states_by_entity.items():
        attributes = state.get("attributes")
        if not isinstance(attributes, dict):
            continue
        latitude = _coordinate(attributes.get("latitude"), -90, 90)
        longitude = _coordinate(attributes.get("longitude"), -180, 180)
        if (
            not entity_id.startswith("sensor.")
            or str(attributes.get("direction", "")).strip().lower() != "rx"
            or not isinstance(attributes.get("location_hex"), str)
            or not attributes["location_hex"].strip()
            or latitude is None
            or longitude is None
            or (latitude == 0 and longitude == 0)
        ):
            continue
        suggested_id = bss_device_id(entity_id, attributes.get("callsign"))
        if suggested_id is not None and suggested_id not in registered_ids:
            unregistered_entities.add(suggested_id)
    result["unregistered_entities"] = sorted(unregistered_entities)
    return result