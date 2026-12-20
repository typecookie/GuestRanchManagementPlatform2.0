"""Configuration helpers for the Django location receiver endpoint."""
import hashlib
import hmac
import ipaddress
import secrets
from urllib.parse import urlsplit

from django.conf import settings
from django.urls import reverse

from .models import LocationReceiverSettings


def token_source():
    saved = LocationReceiverSettings.load()
    if saved is not None and saved.token_hash:
        return "web"
    if getattr(settings, "TRAILS_LOCATION_API_TOKEN", ""):
        return "environment"
    return "none"


def token_configured():
    return token_source() != "none"


def token_matches(provided):
    if not provided:
        return False

    saved = LocationReceiverSettings.load()
    if saved is not None and saved.token_hash:
        provided_hash = hashlib.sha256(provided.encode("utf-8")).hexdigest()
        return hmac.compare_digest(provided_hash, saved.token_hash)

    expected_token = getattr(settings, "TRAILS_LOCATION_API_TOKEN", "")
    return bool(expected_token) and hmac.compare_digest(
        provided.encode("utf-8"), expected_token.encode("utf-8")
    )


def generate_token():
    return secrets.token_urlsafe(32)


def hash_token(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def receiver_url(request):
    saved = LocationReceiverSettings.load()
    path = reverse("trails:api_location_update")
    if saved is not None and saved.public_base_url:
        return f"{saved.public_base_url.rstrip('/')}{path}"
    return request.build_absolute_uri(path)


def is_loopback_url(value):
    try:
        hostname = urlsplit(value).hostname
        if not hostname:
            return False
        hostname = hostname.lower().rstrip(".")
        if hostname == "localhost" or hostname.endswith(".localhost"):
            return True
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False