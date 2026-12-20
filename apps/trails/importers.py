"""
Route-file importer for trail exports (Gaia GPS, AllTrails, onX, etc.).

Uploaded files are untrusted: XML is parsed with defusedxml (no DTDs,
entities, or external references), and size/point limits are enforced
before anything is persisted.
"""
import json
import math
import os
from dataclasses import dataclass, field
from xml.etree.ElementTree import ParseError

from defusedxml import DefusedXmlException
from defusedxml.ElementTree import fromstring as safe_xml_fromstring
from django.conf import settings

from .geo import haversine_m

DEFAULT_MAX_UPLOAD_BYTES = 5 * 1024 * 1024
DEFAULT_MAX_ROUTE_POINTS = 50000

SUPPORTED_EXTENSIONS = {
    ".gpx": "gpx",
    ".kml": "kml",
    ".geojson": "geojson",
    ".json": "geojson",
}

COORDINATE_DECIMALS = 6
ELEVATION_DECIMALS = 1


class RouteImportError(ValueError):
    """Raised when an uploaded route file cannot be accepted."""


@dataclass
class RouteImportResult:
    source_format: str
    geometry: dict
    point_count: int
    suggested_name: str = ""
    distance_m: float | None = None
    elevation_gain_m: float | None = None
    elevation_loss_m: float | None = None
    min_elevation_m: float | None = None
    max_elevation_m: float | None = None
    warnings: list = field(default_factory=list)


def get_max_upload_bytes():
    return getattr(settings, "TRAILS_MAX_UPLOAD_BYTES", DEFAULT_MAX_UPLOAD_BYTES)


def get_max_route_points():
    return getattr(settings, "TRAILS_MAX_ROUTE_POINTS", DEFAULT_MAX_ROUTE_POINTS)


def detect_format(filename):
    extension = os.path.splitext(filename or "")[1].lower()
    source_format = SUPPORTED_EXTENSIONS.get(extension)
    if not source_format:
        raise RouteImportError(
            "Unsupported file type. Upload a GPX, KML, or GeoJSON export "
            "(for example from Gaia GPS, AllTrails, or onX)."
        )
    return source_format


def import_route_file(uploaded_file):
    """Validate and normalize an uploaded route file into a RouteImportResult."""
    filename = getattr(uploaded_file, "name", "") or ""
    source_format = detect_format(filename)

    max_bytes = get_max_upload_bytes()
    size = getattr(uploaded_file, "size", None)
    if size is not None and size > max_bytes:
        raise RouteImportError(_too_large_message(max_bytes))

    if hasattr(uploaded_file, "seek"):
        uploaded_file.seek(0)
    data = uploaded_file.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise RouteImportError(_too_large_message(max_bytes))
    if not data.strip():
        raise RouteImportError("The uploaded file is empty.")

    return import_route_bytes(data, source_format)


def import_route_bytes(data, source_format):
    if source_format == "gpx":
        lines, name = _parse_gpx(data)
    elif source_format == "kml":
        lines, name = _parse_kml(data)
    elif source_format == "geojson":
        lines, name = _parse_geojson(data)
    else:
        raise RouteImportError("Unsupported route format.")

    return _build_result(source_format, lines, name)


def _too_large_message(max_bytes):
    return f"The file is too large. The maximum size is {max_bytes / (1024 * 1024):.1f} MB."


# ---------------------------------------------------------------------------
# Coordinate helpers
# ---------------------------------------------------------------------------

def _to_float(value, label):
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise RouteImportError(f"The file contains an invalid {label} value: {value!r}.")
    if not math.isfinite(number):
        raise RouteImportError(f"The file contains an invalid {label} value: {value!r}.")
    return number


def _make_point(lon, lat, ele=None):
    lon = _to_float(lon, "longitude")
    lat = _to_float(lat, "latitude")
    if not -180 <= lon <= 180:
        raise RouteImportError(f"Longitude {lon} is out of range (-180 to 180).")
    if not -90 <= lat <= 90:
        raise RouteImportError(f"Latitude {lat} is out of range (-90 to 90).")
    if ele is None or (isinstance(ele, str) and not ele.strip()):
        return (lon, lat, None)
    return (lon, lat, _to_float(ele, "elevation"))


class _PointCounter:
    def __init__(self):
        self.limit = get_max_route_points()
        self.count = 0

    def add(self, amount=1):
        self.count += amount
        if self.count > self.limit:
            raise RouteImportError(
                f"The route has too many points. The maximum is {self.limit:,}; "
                "simplify the track in your mapping app and export it again."
            )


# ---------------------------------------------------------------------------
# XML (GPX / KML)
# ---------------------------------------------------------------------------

def _local_name(tag):
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


def _parse_xml(data, label):
    try:
        return safe_xml_fromstring(data, forbid_dtd=True)
    except DefusedXmlException:
        raise RouteImportError(
            f"The {label} file contains forbidden XML features (DTDs or entities) and was rejected."
        )
    except (ParseError, ValueError):
        raise RouteImportError(f"The {label} file is malformed and could not be read.")


def _child_text(element, name):
    for child in element:
        if _local_name(child.tag) == name:
            return (child.text or "").strip()
    return ""


def _parse_gpx(data):
    root = _parse_xml(data, "GPX")
    if _local_name(root.tag) != "gpx":
        raise RouteImportError("The file is not a GPX document.")

    counter = _PointCounter()
    lines = []
    name = ""

    for element in root.iter():
        tag = _local_name(element.tag)
        if tag == "metadata" and not name:
            name = _child_text(element, "name")
        elif tag == "trk":
            if not name:
                name = _child_text(element, "name")
            for segment in element:
                if _local_name(segment.tag) == "trkseg":
                    lines.append(_gpx_points(segment, "trkpt", counter))
        elif tag == "rte":
            if not name:
                name = _child_text(element, "name")
            lines.append(_gpx_points(element, "rtept", counter))

    return lines, name


def _gpx_points(parent, point_tag, counter):
    points = []
    for point in parent:
        if _local_name(point.tag) != point_tag:
            continue
        counter.add()
        if point.get("lat") is None or point.get("lon") is None:
            raise RouteImportError("A GPX point is missing its latitude or longitude.")
        points.append(_make_point(point.get("lon"), point.get("lat"), _child_text(point, "ele") or None))
    return points


def _parse_kml(data):
    root = _parse_xml(data, "KML")
    if _local_name(root.tag) != "kml":
        raise RouteImportError("The file is not a KML document.")

    counter = _PointCounter()
    lines = []
    name = ""

    for element in root.iter():
        tag = _local_name(element.tag)
        if tag in ("Document", "Folder", "Placemark") and not name:
            name = _child_text(element, "name")
        elif tag == "LineString":
            coordinates = _child_text(element, "coordinates")
            lines.append(_kml_coordinates(coordinates, counter))
        elif tag == "Track":
            points = []
            for child in element:
                if _local_name(child.tag) != "coord":
                    continue
                counter.add()
                parts = (child.text or "").split()
                if len(parts) < 2:
                    raise RouteImportError("A KML track coordinate is incomplete.")
                points.append(_make_point(parts[0], parts[1], parts[2] if len(parts) > 2 else None))
            lines.append(points)

    return lines, name


def _kml_coordinates(text, counter):
    points = []
    for token in text.split():
        counter.add()
        parts = token.split(",")
        if len(parts) < 2:
            raise RouteImportError("A KML coordinate is incomplete.")
        points.append(_make_point(parts[0], parts[1], parts[2] if len(parts) > 2 else None))
    return points


# ---------------------------------------------------------------------------
# GeoJSON
# ---------------------------------------------------------------------------

def _parse_geojson(data):
    try:
        document = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        raise RouteImportError("The GeoJSON file is malformed and could not be read.")

    if not isinstance(document, dict) or "type" not in document:
        raise RouteImportError("The file is not a GeoJSON document.")

    counter = _PointCounter()
    lines = []
    name = ""

    def handle_geometry(geometry):
        if not isinstance(geometry, dict):
            return
        geometry_type = geometry.get("type")
        coordinates = geometry.get("coordinates")
        if geometry_type == "LineString":
            lines.append(_geojson_positions(coordinates, counter))
        elif geometry_type == "MultiLineString":
            if not isinstance(coordinates, list):
                raise RouteImportError("A GeoJSON MultiLineString has invalid coordinates.")
            for line in coordinates:
                lines.append(_geojson_positions(line, counter))
        elif geometry_type == "GeometryCollection":
            for child in geometry.get("geometries") or []:
                handle_geometry(child)

    def handle_feature(feature):
        nonlocal name
        if not isinstance(feature, dict):
            return
        properties = feature.get("properties")
        if not name and isinstance(properties, dict):
            name = str(properties.get("name") or properties.get("title") or "").strip()
        handle_geometry(feature.get("geometry"))

    document_type = document.get("type")
    if document_type == "FeatureCollection":
        features = document.get("features")
        if not isinstance(features, list):
            raise RouteImportError("The GeoJSON FeatureCollection has no features list.")
        for feature in features:
            handle_feature(feature)
    elif document_type == "Feature":
        handle_feature(document)
    else:
        handle_geometry(document)

    if not name and isinstance(document.get("name"), str):
        name = document["name"].strip()

    return lines, name


def _geojson_positions(positions, counter):
    if not isinstance(positions, list):
        raise RouteImportError("A GeoJSON line has invalid coordinates.")
    points = []
    for position in positions:
        counter.add()
        if not isinstance(position, list) or len(position) < 2:
            raise RouteImportError("A GeoJSON coordinate is incomplete.")
        points.append(_make_point(position[0], position[1], position[2] if len(position) > 2 else None))
    return points


# ---------------------------------------------------------------------------
# Normalization and metadata
# ---------------------------------------------------------------------------

def _build_result(source_format, lines, name):
    usable_lines = [line for line in lines if len(line) >= 2]
    if not usable_lines:
        raise RouteImportError(
            "No trail line was found in the file. Export the trail as a track or route, "
            "not only as waypoints."
        )

    normalized_lines = []
    distance = 0.0
    gain = 0.0
    loss = 0.0
    elevations = []

    for line in usable_lines:
        has_elevation = all(point[2] is not None for point in line)
        normalized = []
        for index, (lon, lat, ele) in enumerate(line):
            position = [round(lon, COORDINATE_DECIMALS), round(lat, COORDINATE_DECIMALS)]
            if has_elevation:
                position.append(round(ele, ELEVATION_DECIMALS))
                elevations.append(ele)
            normalized.append(position)

            if index:
                prev_lon, prev_lat, prev_ele = line[index - 1]
                distance += haversine_m(prev_lon, prev_lat, lon, lat)
                if has_elevation:
                    delta = ele - prev_ele
                    if delta > 0:
                        gain += delta
                    else:
                        loss -= delta
        normalized_lines.append(normalized)

    if len(normalized_lines) == 1:
        geometry = {"type": "LineString", "coordinates": normalized_lines[0]}
    else:
        geometry = {"type": "MultiLineString", "coordinates": normalized_lines}

    result = RouteImportResult(
        source_format=source_format,
        geometry=geometry,
        point_count=sum(len(line) for line in normalized_lines),
        suggested_name=(name or "")[:150],
        distance_m=round(distance, 1),
    )
    if elevations:
        result.elevation_gain_m = round(gain, 1)
        result.elevation_loss_m = round(loss, 1)
        result.min_elevation_m = round(min(elevations), 1)
        result.max_elevation_m = round(max(elevations), 1)
    if len(usable_lines) < len(lines):
        result.warnings.append("Segments with fewer than two points were skipped.")
    return result
