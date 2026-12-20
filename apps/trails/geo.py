import math

EARTH_RADIUS_M = 6371008.8


def haversine_m(lon1, lat1, lon2, lat2):
    """Great-circle distance in meters between two WGS84 points."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


def iter_lines(geometry):
    """Yield coordinate lists for a LineString or MultiLineString geometry."""
    if not geometry:
        return
    geometry_type = geometry.get("type")
    coordinates = geometry.get("coordinates") or []
    if geometry_type == "LineString":
        yield coordinates
    elif geometry_type == "MultiLineString":
        yield from coordinates


def _segment_distance(px, py, ax, ay, bx, by):
    dx = bx - ax
    dy = by - ay
    length_sq = dx * dx + dy * dy
    if length_sq == 0:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length_sq))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def distance_to_route_m(lon, lat, geometry):
    """
    Shortest distance in meters from a point to a route geometry.

    Uses a local equirectangular projection centred on the point, which is
    accurate to well under a meter at trail scales (a few kilometers).
    Returns None for an empty route.
    """
    meters_per_radian = EARTH_RADIUS_M
    cos_lat = math.cos(math.radians(lat))

    def project(position):
        x = math.radians(position[0] - lon) * cos_lat * meters_per_radian
        y = math.radians(position[1] - lat) * meters_per_radian
        return x, y

    best = None
    for line in iter_lines(geometry):
        if not line:
            continue
        previous = project(line[0])
        if len(line) == 1:
            candidate = math.hypot(*previous)
            best = candidate if best is None else min(best, candidate)
            continue
        for position in line[1:]:
            current = project(position)
            candidate = _segment_distance(0.0, 0.0, previous[0], previous[1], current[0], current[1])
            if best is None or candidate < best:
                best = candidate
            previous = current
    return best
