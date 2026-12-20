from django.conf import settings
from django.urls import reverse

from .geo import iter_lines
from .staff import PositionState

DEFAULT_STYLE_URL = "https://tiles.openfreemap.org/styles/liberty"

STATUS_COLORS = {
    "open": "#2f855a",
    "caution": "#d69e2e",
    "closed": "#c53030",
}


def map_settings():
    """Renderer/tile configuration shared by all trail map templates."""
    return {
        "maplibre_js_url": getattr(settings, "TRAILS_MAPLIBRE_JS_URL", ""),
        "maplibre_css_url": getattr(settings, "TRAILS_MAPLIBRE_CSS_URL", ""),
        "attribution": getattr(settings, "TRAILS_MAP_ATTRIBUTION", ""),
    }


def map_config():
    """JSON-serializable configuration consumed by static/js/trails_map.js."""
    return {
        "styleUrl": getattr(settings, "TRAILS_MAP_STYLE_URL", DEFAULT_STYLE_URL),
        "statusColors": STATUS_COLORS,
        "staffColors": PositionState.COLORS,
    }


def route_bounds(geometry):
    """Return [[min_lon, min_lat], [max_lon, max_lat]] for a route, or None."""
    lons = []
    lats = []
    for line in iter_lines(geometry):
        for position in line:
            lons.append(position[0])
            lats.append(position[1])
    if not lons:
        return None
    return [[min(lons), min(lats)], [max(lons), max(lats)]]


def trail_feature(trail):
    return {
        "type": "Feature",
        "id": trail.pk,
        "properties": {
            "id": trail.pk,
            "name": trail.name,
            "status": trail.status,
            "statusLabel": trail.get_status_display(),
            "statusNote": trail.status_note,
            "distanceMiles": round(trail.distance_miles, 2) if trail.distance_m is not None else None,
            "url": reverse("trails:trail_detail", args=[trail.pk]),
        },
        "geometry": trail.route,
    }


def trail_feature_collection(trails):
    features = [trail_feature(trail) for trail in trails if trail.route]
    bounds = None
    for feature in features:
        feature_bounds = route_bounds(feature["geometry"])
        if not feature_bounds:
            continue
        if bounds is None:
            bounds = feature_bounds
        else:
            bounds = [
                [min(bounds[0][0], feature_bounds[0][0]), min(bounds[0][1], feature_bounds[0][1])],
                [max(bounds[1][0], feature_bounds[1][0]), max(bounds[1][1], feature_bounds[1][1])],
            ]
    return {
        "type": "FeatureCollection",
        "features": features,
        "bbox": [bounds[0][0], bounds[0][1], bounds[1][0], bounds[1][1]] if bounds else None,
    }
