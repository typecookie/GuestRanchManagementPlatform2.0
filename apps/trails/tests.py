import json
import urllib.error
from datetime import timedelta, timezone as dt_timezone
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.employees.models import Employee
from apps.groups.utils import set_module_permissions

from .geo import distance_to_route_m
from .home_assistant import bss_device_id, connection_settings, run_check
from .importers import RouteImportError, import_route_file
from .models import HomeAssistantConnection, LatestStaffLocation, LocationReceiverSettings, StaffTracker, Trail
from .receiver import hash_token, token_source
from .staff import PositionState, classify_position, staff_positions

User = get_user_model()


GPX_MULTI_SEGMENT = b"""<?xml version="1.0" encoding="UTF-8"?>
<gpx version="1.1" creator="Gaia GPS" xmlns="http://www.topografix.com/GPX/1/1">
  <metadata><name>Cougar Ridge Loop</name></metadata>
  <wpt lat="44.3500" lon="-106.9600"><name>Gate</name></wpt>
  <trk>
    <name>Cougar Ridge Track</name>
    <trkseg>
      <trkpt lat="44.344900" lon="-106.960800"><ele>2300</ele></trkpt>
      <trkpt lat="44.345900" lon="-106.960800"><ele>2310</ele></trkpt>
      <trkpt lat="44.346900" lon="-106.960800"><ele>2305</ele></trkpt>
    </trkseg>
    <trkseg>
      <trkpt lat="44.347900" lon="-106.959800"><ele>2320</ele></trkpt>
      <trkpt lat="44.348900" lon="-106.959800"><ele>2330</ele></trkpt>
    </trkseg>
  </trk>
</gpx>
"""

GPX_ROUTE_NO_ELEVATION = b"""<?xml version="1.0"?>
<gpx version="1.1" creator="AllTrails" xmlns="http://www.topografix.com/GPX/1/1">
  <rte>
    <name>Creek Crossing Ride</name>
    <rtept lat="44.1" lon="-106.9"></rtept>
    <rtept lat="44.2" lon="-106.8"></rtept>
  </rte>
</gpx>
"""

KML_LINESTRING = b"""<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
  <Document>
    <name>onX Markups</name>
    <Placemark>
      <name>Aspen Meadow Trail</name>
      <LineString>
        <coordinates>
          -106.960800,44.344900,2300 -106.950800,44.354900,2350
          -106.940800,44.364900,2340
        </coordinates>
      </LineString>
    </Placemark>
  </Document>
</kml>
"""

KML_GX_TRACK = b"""<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2" xmlns:gx="http://www.google.com/kml/ext/2.2">
  <Placemark>
    <name>Recorded Ride</name>
    <gx:Track>
      <when>2026-06-01T10:00:00Z</when>
      <when>2026-06-01T10:05:00Z</when>
      <gx:coord>-106.96 44.34 2300</gx:coord>
      <gx:coord>-106.95 44.35 2310</gx:coord>
    </gx:Track>
  </Placemark>
</kml>
"""

GEOJSON_FEATURE_COLLECTION = json.dumps({
    "type": "FeatureCollection",
    "features": [
        {
            "type": "Feature",
            "properties": {"name": "Lookout Point Trail"},
            "geometry": {
                "type": "LineString",
                "coordinates": [[-106.96, 44.34, 2300], [-106.95, 44.35, 2290], [-106.94, 44.36, 2310]],
            },
        },
        {
            "type": "Feature",
            "properties": {"name": "Trailhead"},
            "geometry": {"type": "Point", "coordinates": [-106.96, 44.34]},
        },
    ],
}).encode()

GEOJSON_MULTILINE = json.dumps({
    "type": "MultiLineString",
    "coordinates": [
        [[-106.96, 44.34], [-106.95, 44.35]],
        [[-106.94, 44.36], [-106.93, 44.37]],
    ],
}).encode()


def upload(name, content):
    return SimpleUploadedFile(name, content, content_type="application/octet-stream")


class RouteImporterTests(TestCase):
    def test_gpx_multi_segment_track_with_elevation(self):
        result = import_route_file(upload("cougar.gpx", GPX_MULTI_SEGMENT))

        self.assertEqual(result.source_format, "gpx")
        self.assertEqual(result.geometry["type"], "MultiLineString")
        self.assertEqual(len(result.geometry["coordinates"]), 2)
        self.assertEqual(result.geometry["coordinates"][0][0], [-106.9608, 44.3449, 2300.0])
        self.assertEqual(result.point_count, 5)
        self.assertEqual(result.suggested_name, "Cougar Ridge Loop")
        # Three 0.001° latitude steps within segments (~111 m each); the gap between segments is not counted.
        self.assertAlmostEqual(result.distance_m, 333.6, delta=1.0)
        self.assertEqual(result.elevation_gain_m, 20.0)
        self.assertEqual(result.elevation_loss_m, 5.0)
        self.assertEqual(result.min_elevation_m, 2300.0)
        self.assertEqual(result.max_elevation_m, 2330.0)

    def test_gpx_route_without_elevation(self):
        result = import_route_file(upload("creek.GPX", GPX_ROUTE_NO_ELEVATION))

        self.assertEqual(result.geometry["type"], "LineString")
        self.assertEqual(result.geometry["coordinates"], [[-106.9, 44.1], [-106.8, 44.2]])
        self.assertEqual(result.suggested_name, "Creek Crossing Ride")
        self.assertGreater(result.distance_m, 0)
        self.assertIsNone(result.elevation_gain_m)
        self.assertIsNone(result.min_elevation_m)

    def test_kml_linestring(self):
        result = import_route_file(upload("aspen.kml", KML_LINESTRING))

        self.assertEqual(result.source_format, "kml")
        self.assertEqual(result.geometry["type"], "LineString")
        self.assertEqual(result.point_count, 3)
        self.assertEqual(result.suggested_name, "onX Markups")
        self.assertEqual(result.elevation_gain_m, 50.0)
        self.assertEqual(result.elevation_loss_m, 10.0)

    def test_kml_gx_track(self):
        result = import_route_file(upload("ride.kml", KML_GX_TRACK))

        self.assertEqual(result.geometry["coordinates"], [[-106.96, 44.34, 2300.0], [-106.95, 44.35, 2310.0]])
        self.assertEqual(result.suggested_name, "Recorded Ride")

    def test_geojson_feature_collection_ignores_points(self):
        result = import_route_file(upload("lookout.geojson", GEOJSON_FEATURE_COLLECTION))

        self.assertEqual(result.source_format, "geojson")
        self.assertEqual(result.geometry["type"], "LineString")
        self.assertEqual(result.point_count, 3)
        self.assertEqual(result.suggested_name, "Lookout Point Trail")
        self.assertEqual(result.elevation_gain_m, 20.0)
        self.assertEqual(result.elevation_loss_m, 10.0)

    def test_geojson_multilinestring_geometry(self):
        result = import_route_file(upload("multi.json", GEOJSON_MULTILINE))

        self.assertEqual(result.geometry["type"], "MultiLineString")
        self.assertEqual(result.point_count, 4)
        self.assertIsNone(result.max_elevation_m)

    def test_rejects_unsupported_extension(self):
        with self.assertRaisesMessage(RouteImportError, "Unsupported file type"):
            import_route_file(upload("trail.fit", GPX_MULTI_SEGMENT))

    def test_rejects_empty_file(self):
        with self.assertRaisesMessage(RouteImportError, "empty"):
            import_route_file(upload("trail.gpx", b"   "))

    def test_rejects_malformed_xml(self):
        with self.assertRaisesMessage(RouteImportError, "malformed"):
            import_route_file(upload("trail.gpx", b"<gpx><trk><trkseg><trkpt lat='1' lon='2'>"))

    def test_rejects_malformed_json(self):
        with self.assertRaisesMessage(RouteImportError, "malformed"):
            import_route_file(upload("trail.geojson", b"{not json"))

    def test_rejects_xml_entities(self):
        payload = b"""<?xml version="1.0"?>
<!DOCTYPE gpx [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;&lol;">]>
<gpx><trk><name>&lol2;</name></trk></gpx>"""
        with self.assertRaisesMessage(RouteImportError, "forbidden XML"):
            import_route_file(upload("bomb.gpx", payload))

    def test_rejects_wrong_root_element(self):
        with self.assertRaisesMessage(RouteImportError, "not a GPX"):
            import_route_file(upload("trail.gpx", KML_LINESTRING))

    def test_rejects_out_of_range_coordinates(self):
        payload = GPX_ROUTE_NO_ELEVATION.replace(b'lat="44.1"', b'lat="144.1"')
        with self.assertRaisesMessage(RouteImportError, "out of range"):
            import_route_file(upload("trail.gpx", payload))

    def test_rejects_non_numeric_coordinates(self):
        payload = GPX_ROUTE_NO_ELEVATION.replace(b'lon="-106.9"', b'lon="west"')
        with self.assertRaisesMessage(RouteImportError, "invalid longitude"):
            import_route_file(upload("trail.gpx", payload))

    def test_rejects_waypoint_only_file(self):
        payload = b"""<gpx xmlns="http://www.topografix.com/GPX/1/1"><wpt lat="44" lon="-106"/></gpx>"""
        with self.assertRaisesMessage(RouteImportError, "No trail line"):
            import_route_file(upload("points.gpx", payload))

    @override_settings(TRAILS_MAX_UPLOAD_BYTES=100)
    def test_rejects_oversized_file(self):
        with self.assertRaisesMessage(RouteImportError, "too large"):
            import_route_file(upload("big.gpx", GPX_MULTI_SEGMENT))

    @override_settings(TRAILS_MAX_ROUTE_POINTS=4)
    def test_rejects_excessive_point_count(self):
        with self.assertRaisesMessage(RouteImportError, "too many points"):
            import_route_file(upload("dense.gpx", GPX_MULTI_SEGMENT))


class TrailUploadViewTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(
            username="trail_admin", password="password123", email="trail_admin@ranch.local"
        )
        self.client = Client()
        self.client.force_login(self.admin)

    def test_create_trail_from_gpx_upload(self):
        response = self.client.post(
            reverse("trails:trail_create"),
            {
                "name": "",
                "status": Trail.Status.OPEN,
                "status_note": "",
                "description": "Ridge loop with views.",
                "notes": "",
                "route_file": upload("cougar.gpx", GPX_MULTI_SEGMENT),
            },
        )

        trail = Trail.objects.get()
        self.assertRedirects(response, reverse("trails:trail_detail", args=[trail.pk]))
        self.assertEqual(trail.name, "Cougar Ridge Loop")
        self.assertEqual(trail.source_filename, "cougar.gpx")
        self.assertEqual(trail.source_format, Trail.SourceFormat.GPX)
        self.assertEqual(trail.route["type"], "MultiLineString")
        self.assertEqual(trail.point_count, 5)
        self.assertEqual(trail.elevation_gain_m, 20.0)

        detail = self.client.get(reverse("trails:trail_detail", args=[trail.pk]))
        self.assertContains(detail, "Cougar Ridge Loop")
        self.assertContains(detail, "cougar.gpx")

    def test_explicit_name_overrides_file_name(self):
        self.client.post(
            reverse("trails:trail_create"),
            {
                "name": "North Pasture Ride",
                "status": Trail.Status.CLOSED,
                "status_note": "Bridge out",
                "route_file": upload("aspen.kml", KML_LINESTRING),
            },
        )
        trail = Trail.objects.get()
        self.assertEqual(trail.name, "North Pasture Ride")
        self.assertEqual(trail.status, Trail.Status.CLOSED)
        self.assertEqual(trail.status_note, "Bridge out")

    def test_invalid_upload_shows_error_and_creates_nothing(self):
        response = self.client.post(
            reverse("trails:trail_create"),
            {
                "name": "Broken",
                "status": Trail.Status.OPEN,
                "route_file": upload("broken.gpx", b"<gpx><trk>"),
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "malformed")
        self.assertEqual(Trail.objects.count(), 0)

    def test_route_file_required_on_create(self):
        response = self.client.post(
            reverse("trails:trail_create"),
            {"name": "No File", "status": Trail.Status.OPEN},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Trail.objects.count(), 0)
        self.assertTrue(response.context["form"].has_error("route_file"))

    def test_update_without_file_keeps_route(self):
        self.client.post(
            reverse("trails:trail_create"),
            {"status": Trail.Status.OPEN, "route_file": upload("cougar.gpx", GPX_MULTI_SEGMENT)},
        )
        trail = Trail.objects.get()
        original_route = trail.route

        response = self.client.post(
            reverse("trails:trail_update", args=[trail.pk]),
            {"name": "Cougar Ridge", "status": Trail.Status.CAUTION, "status_note": "Muddy"},
        )

        self.assertRedirects(response, reverse("trails:trail_detail", args=[trail.pk]))
        trail.refresh_from_db()
        self.assertEqual(trail.name, "Cougar Ridge")
        self.assertEqual(trail.status, Trail.Status.CAUTION)
        self.assertEqual(trail.route, original_route)
        self.assertEqual(trail.source_filename, "cougar.gpx")

    def test_update_with_new_file_replaces_route(self):
        self.client.post(
            reverse("trails:trail_create"),
            {"status": Trail.Status.OPEN, "route_file": upload("cougar.gpx", GPX_MULTI_SEGMENT)},
        )
        trail = Trail.objects.get()

        self.client.post(
            reverse("trails:trail_update", args=[trail.pk]),
            {
                "name": trail.name,
                "status": Trail.Status.OPEN,
                "route_file": upload("multi.geojson", GEOJSON_MULTILINE),
            },
        )

        trail.refresh_from_db()
        self.assertEqual(trail.source_format, Trail.SourceFormat.GEOJSON)
        self.assertEqual(trail.source_filename, "multi.geojson")
        self.assertEqual(trail.point_count, 4)
        self.assertIsNone(trail.elevation_gain_m)

    def test_invalid_replacement_file_leaves_trail_unchanged(self):
        self.client.post(
            reverse("trails:trail_create"),
            {"status": Trail.Status.OPEN, "route_file": upload("cougar.gpx", GPX_MULTI_SEGMENT)},
        )
        trail = Trail.objects.get()
        original_route = trail.route

        response = self.client.post(
            reverse("trails:trail_update", args=[trail.pk]),
            {"name": "Renamed", "status": Trail.Status.OPEN, "route_file": upload("bad.kml", b"<kml>")},
        )

        self.assertEqual(response.status_code, 200)
        trail.refresh_from_db()
        self.assertEqual(trail.name, "Cougar Ridge Loop")
        self.assertEqual(trail.route, original_route)


class TrailPermissionTests(TestCase):
    def setUp(self):
        self.trail = Trail.objects.create(
            name="Sage Flats",
            route={"type": "LineString", "coordinates": [[-106.96, 44.34], [-106.95, 44.35]]},
        )
        self.client = Client()

    def make_user(self, username, *access_types):
        user = User.objects.create_user(username=username, password="password123")
        if access_types:
            group = Group.objects.create(name=f"{username}-group")
            for access_type in access_types:
                set_module_permissions(group, "Trails", access_type, True)
            user.groups.add(group)
        return user

    def test_anonymous_user_is_redirected_to_login(self):
        response = self.client.get(reverse("trails:trail_detail", args=[self.trail.pk]))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response["Location"])

    def test_user_without_trails_access_is_denied(self):
        self.client.force_login(self.make_user("no_access"))
        response = self.client.get(reverse("trails:trail_detail", args=[self.trail.pk]))
        self.assertEqual(response.status_code, 403)

    def test_read_only_user_can_view_but_not_write(self):
        self.client.force_login(self.make_user("reader", "read"))

        detail = self.client.get(reverse("trails:trail_detail", args=[self.trail.pk]))
        self.assertEqual(detail.status_code, 200)
        self.assertNotContains(detail, reverse("trails:trail_update", args=[self.trail.pk]))

        self.assertEqual(self.client.get(reverse("trails:trail_create")).status_code, 403)
        self.assertEqual(
            self.client.post(
                reverse("trails:trail_create"),
                {"status": Trail.Status.OPEN, "route_file": upload("cougar.gpx", GPX_MULTI_SEGMENT)},
            ).status_code,
            403,
        )
        self.assertEqual(Trail.objects.count(), 1)

    def test_writer_can_import_trail(self):
        self.client.force_login(self.make_user("writer", "read", "write"))

        response = self.client.post(
            reverse("trails:trail_create"),
            {"status": Trail.Status.OPEN, "route_file": upload("lookout.geojson", GEOJSON_FEATURE_COLLECTION)},
        )

        self.assertEqual(response.status_code, 302)
        self.assertTrue(Trail.objects.filter(name="Lookout Point Trail").exists())

    def test_list_requires_read_access(self):
        self.client.force_login(self.make_user("no_list_access"))
        self.assertEqual(self.client.get(reverse("trails:trail_list")).status_code, 403)

        self.client.force_login(self.make_user("list_reader", "read"))
        response = self.client.get(reverse("trails:trail_list"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, reverse("trails:trail_create"))

    def test_barn_navigation_shows_trails_link_only_with_read_access(self):
        self.client.force_login(self.make_user("nav_reader", "read"))
        response = self.client.get(reverse("trails:trail_list"))
        self.assertEqual(response.context["active_department"], "barn")
        self.assertContains(response, f'{reverse("trails:trail_list")}?dept=barn')

        horse_only = User.objects.create_user(username="horse_only", password="password123")
        group = Group.objects.create(name="horse-only-group")
        set_module_permissions(group, "Horses", "read", True)
        horse_only.groups.add(group)
        self.client.force_login(horse_only)
        response = self.client.get(f'{reverse("horses:horse_list")}?dept=barn')
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, f'{reverse("trails:trail_list")}?dept=barn')


ROUTE_A = {"type": "LineString", "coordinates": [[-106.96, 44.34, 2300.0], [-106.95, 44.35, 2310.0]]}
ROUTE_B = {
    "type": "MultiLineString",
    "coordinates": [[[-107.10, 44.20], [-107.05, 44.25]], [[-107.00, 44.30], [-106.90, 44.40]]],
}


@override_settings(
    TRAILS_MAP_STYLE_URL="https://tiles.example.test/styles/ranch.json",
    TRAILS_MAP_ATTRIBUTION='© <a href="https://tiles.example.test">Example Tiles</a> © OpenStreetMap contributors',
)
class TrailDirectoryAndMapTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(
            username="trail_map_admin", password="password123", email="trail_map_admin@ranch.local"
        )
        self.client = Client()
        self.client.force_login(self.user)

        self.open_trail = Trail.objects.create(
            name="Cougar Ridge",
            description="Ridge loop above the creek.",
            status=Trail.Status.OPEN,
            route=ROUTE_A,
            distance_m=1609.344,
            elevation_gain_m=10,
            elevation_loss_m=0,
            min_elevation_m=2300,
            max_elevation_m=2310,
        )
        self.closed_trail = Trail.objects.create(
            name="Beaver Pond",
            notes="Muddy crossing at the inlet.",
            status=Trail.Status.CLOSED,
            status_note="Bridge washed out",
            route=ROUTE_B,
        )

    def map_payload(self, response):
        return response.context["map_data"]

    def test_list_shows_all_trails_and_status_counts(self):
        response = self.client.get(reverse("trails:trail_list"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual([trail.name for trail in response.context["trails"]], ["Beaver Pond", "Cougar Ridge"])
        self.assertEqual(response.context["open_trails"], 1)
        self.assertEqual(response.context["closed_trails"], 1)
        self.assertContains(response, "Bridge washed out")
        self.assertContains(response, "1.00 mi")

    def test_list_search_matches_name_notes_and_status_note(self):
        for query, expected in (("cougar", ["Cougar Ridge"]), ("muddy", ["Beaver Pond"]), ("washed", ["Beaver Pond"])):
            with self.subTest(query=query):
                response = self.client.get(reverse("trails:trail_list"), {"q": query})
                self.assertEqual([trail.name for trail in response.context["trails"]], expected)
                self.assertEqual(
                    [feature["properties"]["name"] for feature in self.map_payload(response)["features"]],
                    expected,
                )

    def test_list_status_filter(self):
        response = self.client.get(reverse("trails:trail_list"), {"status": Trail.Status.CLOSED})
        self.assertEqual([trail.name for trail in response.context["trails"]], ["Beaver Pond"])

    def test_list_empty_search_shows_empty_state_without_map(self):
        response = self.client.get(reverse("trails:trail_list"), {"q": "nonexistent"})
        self.assertContains(response, "No trails found")
        self.assertNotContains(response, "data-trail-map")

    def test_list_map_payload_includes_all_routes_and_bounds(self):
        response = self.client.get(reverse("trails:trail_list"))
        payload = self.map_payload(response)

        self.assertEqual(payload["type"], "FeatureCollection")
        features = {feature["properties"]["name"]: feature for feature in payload["features"]}
        self.assertEqual(features["Cougar Ridge"]["geometry"], ROUTE_A)
        self.assertEqual(features["Beaver Pond"]["geometry"], ROUTE_B)
        self.assertEqual(features["Beaver Pond"]["properties"]["status"], "closed")
        self.assertEqual(features["Beaver Pond"]["properties"]["statusNote"], "Bridge washed out")
        self.assertEqual(features["Cougar Ridge"]["properties"]["distanceMiles"], 1.0)
        self.assertEqual(
            features["Cougar Ridge"]["properties"]["url"],
            reverse("trails:trail_detail", args=[self.open_trail.pk]),
        )
        self.assertEqual(payload["bbox"], [-107.10, 44.20, -106.90, 44.40])

    def test_detail_renders_map_with_configured_style_and_attribution(self):
        response = self.client.get(reverse("trails:trail_detail", args=[self.closed_trail.pk]))

        self.assertEqual(response.status_code, 200)
        payload = self.map_payload(response)
        self.assertEqual(len(payload["features"]), 1)
        self.assertEqual(payload["features"][0]["geometry"], ROUTE_B)

        self.assertContains(response, 'id="trail-map-config"')
        self.assertContains(response, 'id="trail-map-data"')
        self.assertContains(response, "https://tiles.example.test/styles/ranch.json")
        self.assertContains(response, '<a href="https://tiles.example.test">Example Tiles</a>', html=False)
        self.assertContains(response, "OpenStreetMap contributors")
        self.assertContains(response, "maplibre-gl")
        self.assertContains(response, "js/trails_map.js")

    def test_map_payload_escapes_trail_names(self):
        self.open_trail.name = "</script><script>alert(1)</script>"
        self.open_trail.save()

        response = self.client.get(reverse("trails:trail_detail", args=[self.open_trail.pk]))

        self.assertNotContains(response, "</script><script>alert(1)</script>")
        self.assertEqual(
            self.map_payload(response)["features"][0]["properties"]["name"],
            "</script><script>alert(1)</script>",
        )


API_TOKEN = "test-bridge-token-0123456789"


@override_settings(TRAILS_LOCATION_API_TOKEN=API_TOKEN, TRAILS_LOCATION_API_REQUIRE_HTTPS=False)
class LocationApiTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.url = reverse("trails:api_location_update")
        self.employee = Employee.objects.create(first_name="Grace", last_name="Wrangler")
        self.tracker = StaffTracker.objects.create(employee=self.employee, device_id=" !7EFEEE00 ")

    def payload(self, **overrides):
        data = {
            "device_id": "!7efeee00",
            "latitude": 44.3449666,
            "longitude": -106.9607333,
            "observed_at": (timezone.now() - timedelta(seconds=30)).isoformat(),
            "accuracy_m": 9.2,
            "altitude_m": 2318,
        }
        data.update(overrides)
        return data

    def post(self, data, token=API_TOKEN, raw=None, **extra):
        headers = {}
        if token is not None:
            headers["HTTP_AUTHORIZATION"] = f"Bearer {token}"
        headers.update(extra)
        body = raw if raw is not None else json.dumps(data)
        return self.client.post(self.url, data=body, content_type="application/json", **headers)

    def test_tracker_device_id_is_normalized(self):
        self.assertEqual(self.tracker.device_id, "!7efeee00")

    def test_valid_update_creates_latest_location(self):
        response = self.post(self.payload())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "updated")
        location = LatestStaffLocation.objects.get(tracker=self.tracker)
        self.assertAlmostEqual(location.latitude, 44.3449666)
        self.assertAlmostEqual(location.longitude, -106.9607333)
        self.assertEqual(location.accuracy_m, 9.2)
        self.assertEqual(location.altitude_m, 2318)

    def test_registered_bss_tracker_id_is_accepted_by_location_api(self):
        device_id = "bss|sensor.camper_uv_pro_last_bss_packet|grace"
        tracker = StaffTracker.objects.create(employee=self.employee, device_id=device_id)

        response = self.post(self.payload(device_id=device_id, accuracy_m=None))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["device_id"], device_id)
        self.assertIsNone(tracker.latest_location.accuracy_m)

    def test_newer_update_replaces_position_without_history(self):
        self.post(self.payload(observed_at=(timezone.now() - timedelta(minutes=5)).isoformat()))
        response = self.post(self.payload(latitude=44.35, observed_at=timezone.now().isoformat()))

        self.assertEqual(response.json()["status"], "updated")
        self.assertEqual(LatestStaffLocation.objects.count(), 1)
        self.assertAlmostEqual(LatestStaffLocation.objects.get().latitude, 44.35)

    def test_out_of_order_update_is_ignored(self):
        newest = timezone.now() - timedelta(seconds=10)
        self.post(self.payload(latitude=44.35, observed_at=newest.isoformat()))

        for observed in (newest, newest - timedelta(minutes=2)):
            with self.subTest(observed=observed):
                response = self.post(self.payload(latitude=44.0, observed_at=observed.isoformat()))
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["status"], "ignored")
                self.assertEqual(response.json()["reason"], "out_of_order")

        self.assertAlmostEqual(LatestStaffLocation.objects.get().latitude, 44.35)

    def test_accepts_unix_timestamp_and_uppercase_device_id(self):
        response = self.post(self.payload(device_id="!7EFEEE00", observed_at=timezone.now().timestamp() - 5))
        self.assertEqual(response.json()["status"], "updated")

    def test_accepts_home_assistant_rest_command_payload(self):
        StaffTracker.objects.create(employee=self.employee, device_id="device_tracker.grace_radio")
        observed = timezone.now() - timedelta(seconds=3)
        # Shape rendered by services/home_assistant/guestranch_trails.yaml:
        # entity ID as device, HA's last_updated.isoformat(), unknown accuracy/altitude as null.
        body = json.dumps({
            "device_id": "device_tracker.grace_radio",
            "latitude": 44.3449666,
            "longitude": -106.9607333,
            "altitude_m": None,
            "accuracy_m": None,
            "observed_at": observed.astimezone(dt_timezone.utc).isoformat(),
        })

        response = self.post(None, raw=body)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "updated")
        location = LatestStaffLocation.objects.get(tracker__device_id="device_tracker.grace_radio")
        self.assertIsNone(location.accuracy_m)
        self.assertIsNone(location.altitude_m)
        self.assertEqual(location.observed_at, observed)

        response = self.post(None, raw=body)
        self.assertEqual(response.json()["status"], "ignored")

    def test_missing_or_invalid_token_is_rejected(self):
        for token in (None, "", "wrong-token"):
            with self.subTest(token=token):
                response = self.post(self.payload(), token=token)
                self.assertEqual(response.status_code, 401)
                self.assertIn("Bearer", response["WWW-Authenticate"])

        response = self.post(self.payload(), token=None, HTTP_AUTHORIZATION=f"Basic {API_TOKEN}")
        self.assertEqual(response.status_code, 401)
        self.assertFalse(LatestStaffLocation.objects.exists())

    @override_settings(TRAILS_LOCATION_API_TOKEN="")
    def test_api_disabled_without_configured_token(self):
        response = self.post(self.payload(), token="")
        self.assertEqual(response.status_code, 503)

    @override_settings(TRAILS_LOCATION_API_REQUIRE_HTTPS=True)
    def test_https_can_be_required(self):
        self.assertEqual(self.post(self.payload()).status_code, 403)
        response = self.post(self.payload(), secure=True)
        self.assertEqual(response.status_code, 200)

    def test_unknown_and_inactive_devices_are_rejected(self):
        response = self.post(self.payload(device_id="!deadbeef"))
        self.assertEqual(response.status_code, 403)

        self.tracker.is_active = False
        self.tracker.save()
        response = self.post(self.payload())
        self.assertEqual(response.status_code, 403)
        self.assertFalse(LatestStaffLocation.objects.exists())

    def test_invalid_coordinates_are_rejected(self):
        cases = [
            {"latitude": 91},
            {"latitude": -90.5},
            {"longitude": 181},
            {"longitude": "west"},
            {"latitude": None},
            {"latitude": True},
            {"latitude": 0, "longitude": 0},
            {"accuracy_m": -1},
        ]
        for overrides in cases:
            with self.subTest(overrides=overrides):
                response = self.post(self.payload(**overrides))
                self.assertEqual(response.status_code, 400)
        self.assertFalse(LatestStaffLocation.objects.exists())

    def test_invalid_timestamps_are_rejected(self):
        cases = [
            None,
            "not-a-date",
            "2026-06-01T10:00:00",
            (timezone.now() + timedelta(hours=1)).isoformat(),
            (timezone.now() - timedelta(days=3)).isoformat(),
            [],
        ]
        for observed_at in cases:
            with self.subTest(observed_at=observed_at):
                response = self.post(self.payload(observed_at=observed_at))
                self.assertEqual(response.status_code, 400)
        self.assertFalse(LatestStaffLocation.objects.exists())

    def test_malformed_and_oversized_bodies_are_rejected(self):
        self.assertEqual(self.post(None, raw="{not json").status_code, 400)
        self.assertEqual(self.post(None, raw="[1, 2]").status_code, 400)
        self.assertEqual(self.post(self.payload(device_id="")).status_code, 400)
        self.assertEqual(self.post(self.payload(padding="x" * 5000)).status_code, 413)

    def test_only_post_is_allowed(self):
        response = self.client.get(self.url, HTTP_AUTHORIZATION=f"Bearer {API_TOKEN}")
        self.assertEqual(response.status_code, 405)

    def test_endpoint_does_not_require_csrf_token(self):
        csrf_client = Client(enforce_csrf_checks=True)
        response = csrf_client.post(
            self.url,
            data=json.dumps(self.payload()),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {API_TOKEN}",
        )
        self.assertEqual(response.status_code, 200)


# A straight north-south trail roughly 1.1 km long.
TRAIL_LON = -106.96
NORTH_SOUTH_ROUTE = {"type": "LineString", "coordinates": [[TRAIL_LON, 44.34], [TRAIL_LON, 44.35]]}
METERS_PER_DEGREE_LON = 111195 * 0.71488  # cos(44.345°)


def east_of_trail(meters, lat=44.345):
    return TRAIL_LON + meters / METERS_PER_DEGREE_LON, lat


TRACKING_CONFIG = {"buffer_m": 50.0, "stale_seconds": 900, "low_accuracy_m": 100.0}


class RouteDistanceTests(TestCase):
    def test_distance_perpendicular_to_segment(self):
        lon, lat = east_of_trail(120)
        self.assertAlmostEqual(distance_to_route_m(lon, lat, NORTH_SOUTH_ROUTE), 120, delta=1.5)

    def test_point_on_route_is_zero(self):
        self.assertAlmostEqual(distance_to_route_m(TRAIL_LON, 44.345, NORTH_SOUTH_ROUTE), 0, delta=0.01)

    def test_distance_beyond_endpoint_uses_nearest_vertex(self):
        distance = distance_to_route_m(TRAIL_LON, 44.351, NORTH_SOUTH_ROUTE)
        self.assertAlmostEqual(distance, 111.2, delta=1.0)

    def test_multilinestring_uses_closest_segment(self):
        route = {
            "type": "MultiLineString",
            "coordinates": [NORTH_SOUTH_ROUTE["coordinates"], [[-106.90, 44.34], [-106.90, 44.35]]],
        }
        lon, lat = east_of_trail(30)
        self.assertAlmostEqual(distance_to_route_m(lon, lat, route), 30, delta=1.0)

    def test_empty_route(self):
        self.assertIsNone(distance_to_route_m(TRAIL_LON, 44.345, {"type": "LineString", "coordinates": []}))


class PositionClassificationTests(TestCase):
    def classify(self, distance, accuracy=5, age=60):
        return classify_position(distance, accuracy, age, TRACKING_CONFIG)

    def test_on_trail_within_buffer(self):
        self.assertEqual(self.classify(10), PositionState.ON_TRAIL)
        self.assertEqual(self.classify(50), PositionState.ON_TRAIL)

    def test_off_trail_beyond_buffer_and_accuracy(self):
        self.assertEqual(self.classify(200, accuracy=10), PositionState.OFF_TRAIL)

    def test_near_boundary_when_gps_error_could_place_point_on_trail(self):
        self.assertEqual(self.classify(55, accuracy=10), PositionState.NEAR_BOUNDARY)
        self.assertEqual(self.classify(60, accuracy=10), PositionState.NEAR_BOUNDARY)
        self.assertEqual(self.classify(61, accuracy=10), PositionState.OFF_TRAIL)

    def test_unknown_accuracy_has_no_uncertainty_band(self):
        self.assertEqual(self.classify(51, accuracy=None), PositionState.OFF_TRAIL)

    def test_stale_takes_priority(self):
        self.assertEqual(self.classify(5, age=901), PositionState.STALE)
        self.assertEqual(self.classify(500, age=3600), PositionState.STALE)

    def test_low_accuracy_is_not_classified(self):
        self.assertEqual(self.classify(500, accuracy=150), PositionState.LOW_ACCURACY)


@override_settings(TRAILS_OFF_TRAIL_BUFFER_M=50, TRAILS_STAFF_STALE_SECONDS=900, TRAILS_LOW_ACCURACY_M=100)
class StaffMapTests(TestCase):
    def setUp(self):
        self.trail = Trail.objects.create(name="Creek Trail", route=NORTH_SOUTH_ROUTE)
        self.other_trail = Trail.objects.create(
            name="Far Ridge", route={"type": "LineString", "coordinates": [[-106.90, 44.34], [-106.90, 44.35]]}
        )
        self.now = timezone.now()

        self.on_trail = self.add_tracker("Ann", "On", "!00000001", meters=10, accuracy=5)
        self.near = self.add_tracker("Ben", "Near", "!00000002", meters=58, accuracy=12)
        self.off_trail = self.add_tracker("Cal", "Off", "!00000003", meters=250, accuracy=8)
        self.stale = self.add_tracker("Dee", "Stale", "!00000004", meters=5, accuracy=5, age=timedelta(hours=2))
        self.fuzzy = self.add_tracker("Eve", "Fuzzy", "!00000005", meters=20, accuracy=300)
        self.no_position = self.add_tracker("Fay", "None", "!00000006")
        inactive = self.add_tracker("Gus", "Inactive", "!00000007", meters=5, accuracy=5)
        inactive.is_active = False
        inactive.save()

    def add_tracker(self, first, last, device_id, meters=None, accuracy=None, age=timedelta(minutes=1)):
        employee = Employee.objects.create(first_name=first, last_name=last)
        tracker = StaffTracker.objects.create(employee=employee, device_id=device_id, label=f"{first}'s radio")
        if meters is not None:
            lon, lat = east_of_trail(meters)
            LatestStaffLocation.objects.create(
                tracker=tracker, latitude=lat, longitude=lon, accuracy_m=accuracy, observed_at=self.now - age
            )
        return tracker

    def states(self, positions):
        return {position.tracker.device_id: position.state for position in positions}

    def test_positions_are_classified_against_trail(self):
        positions = staff_positions([self.trail], now=self.now)

        self.assertEqual(self.states(positions), {
            "!00000001": PositionState.ON_TRAIL,
            "!00000002": PositionState.NEAR_BOUNDARY,
            "!00000003": PositionState.OFF_TRAIL,
            "!00000004": PositionState.STALE,
            "!00000005": PositionState.LOW_ACCURACY,
            "!00000006": PositionState.NO_POSITION,
        })
        distances = {position.tracker.device_id: position.distance_m for position in positions}
        self.assertAlmostEqual(distances["!00000003"], 250, delta=3)
        self.assertIsNone(distances["!00000006"])

    def test_list_compares_with_nearest_displayed_trail(self):
        lon, lat = -106.90 + 20 / METERS_PER_DEGREE_LON, 44.345
        LatestStaffLocation.objects.filter(tracker=self.off_trail).update(longitude=lon, latitude=lat)

        positions = staff_positions([self.trail, self.other_trail], now=self.now)
        off = next(p for p in positions if p.tracker == self.off_trail)
        self.assertEqual(off.state, PositionState.ON_TRAIL)
        self.assertEqual(off.nearest_trail, self.other_trail)

    def make_user(self, username, modules):
        user = User.objects.create_user(username=username, password="password123")
        group = Group.objects.create(name=f"{username}-group")
        for module in modules:
            set_module_permissions(group, module, "read", True)
        user.groups.add(group)
        return user

    def test_authorized_user_sees_staff_markers_and_table(self):
        self.client.force_login(self.make_user("tracker_viewer", ["Trails", "Staff Tracking"]))

        response = self.client.get(reverse("trails:trail_detail", args=[self.trail.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["show_staff"])
        features = response.context["staff_map_data"]["features"]
        self.assertEqual(len(features), 5)
        by_device = {feature["properties"]["deviceId"]: feature for feature in features}
        self.assertEqual(by_device["!00000003"]["properties"]["state"], PositionState.OFF_TRAIL)
        self.assertEqual(by_device["!00000003"]["properties"]["trailName"], "Creek Trail")
        self.assertEqual(by_device["!00000001"]["properties"]["accuracyM"], 5)
        self.assertNotIn("!00000006", by_device)
        self.assertNotIn("!00000007", by_device)

        self.assertContains(response, 'id="trail-map-staff"')
        self.assertContains(response, 'data-staff-id="trail-map-staff"')
        self.assertContains(response, "Staff Positions")
        self.assertContains(response, "Fay None")
        self.assertContains(response, "No position yet")
        self.assertContains(response, 'data-staff-state="off_trail"')
        self.assertContains(response, 'data-staff-state="stale"')
        self.assertContains(response, 'data-staff-state="low_accuracy"')
        self.assertContains(response, 'data-staff-state="near_boundary"')
        self.assertContains(response, "±300 m")

    def test_authorized_user_sees_staff_on_trail_list(self):
        self.client.force_login(self.make_user("list_tracker_viewer", ["Trails", "Staff Tracking"]))

        response = self.client.get(reverse("trails:trail_list"))

        self.assertTrue(response.context["show_staff"])
        self.assertContains(response, 'id="trail-map-staff"')
        self.assertEqual(len(response.context["staff_map_data"]["features"]), 5)

    def test_trails_only_user_does_not_receive_staff_locations(self):
        self.client.force_login(self.make_user("trail_only", ["Trails"]))

        for url in (reverse("trails:trail_detail", args=[self.trail.pk]), reverse("trails:trail_list")):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertFalse(response.context["show_staff"])
                self.assertNotIn("staff_map_data", response.context)
                self.assertNotContains(response, "trail-map-staff")
                self.assertNotContains(response, "Staff Positions")
                self.assertNotContains(response, "!00000001")

    def test_map_still_renders_with_no_trackers(self):
        StaffTracker.objects.all().delete()
        self.client.force_login(self.make_user("empty_viewer", ["Trails", "Staff Tracking"]))

        response = self.client.get(reverse("trails:trail_detail", args=[self.trail.pk]))

        self.assertEqual(response.context["staff_map_data"]["features"], [])
        self.assertContains(response, "No staff trackers are registered yet")


class FakeHomeAssistantResponse:
    def __init__(self, payload):
        self.body = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def read(self):
        return self.body


@override_settings(
    TRAILS_HOME_ASSISTANT_URL="http://home-assistant.test:8123",
    TRAILS_HOME_ASSISTANT_TOKEN="ha-long-lived-test-token",
    TRAILS_HOME_ASSISTANT_VERIFY_SSL=True,
    TRAILS_HOME_ASSISTANT_TIMEOUT_SECONDS=3,
    TRAILS_LOCATION_API_TOKEN=API_TOKEN,
)
class HomeAssistantCheckTests(TestCase):
    def setUp(self):
        self.url = reverse("trails:home_assistant_check")
        self.user = self.make_user("tracking_admin", ["Trails", "Staff Tracking"])
        self.client.force_login(self.user)

    def make_user(self, username, modules):
        user = User.objects.create_user(username=username, password="password123")
        group = Group.objects.create(name=f"{username}-group")
        for module in modules:
            set_module_permissions(group, module, "read", True)
        user.groups.add(group)
        return user

    def add_tracker(self, entity_id, position=None, observed_at=None):
        employee = Employee.objects.create(first_name="Staff", last_name=entity_id.rsplit(".", 1)[-1].title())
        tracker = StaffTracker.objects.create(employee=employee, device_id=entity_id)
        if position is not None:
            LatestStaffLocation.objects.create(
                tracker=tracker,
                latitude=position[0],
                longitude=position[1],
                observed_at=observed_at or timezone.now(),
            )
        return tracker

    @staticmethod
    def state(entity_id, state="not_home", latitude=44.3449, longitude=-106.9608, last_updated=None):
        attributes = {}
        if latitude is not None:
            attributes["latitude"] = latitude
        if longitude is not None:
            attributes["longitude"] = longitude
        return {
            "entity_id": entity_id,
            "state": state,
            "attributes": attributes,
            "last_updated": (last_updated or timezone.now()).isoformat(),
        }

    def mock_home_assistant(self, states):
        payloads = [
            {"message": "API running."},
            {"version": "2026.12.1", "location_name": "Guest Ranch"},
            states,
        ]
        return patch(
            "apps.trails.home_assistant.urllib.request.urlopen",
            side_effect=[FakeHomeAssistantResponse(payload) for payload in payloads],
        )

    def test_successful_check_compares_all_tracker_states(self):
        now = timezone.now()
        self.add_tracker("device_tracker.in_sync", (44.3449, -106.9608), now - timedelta(seconds=5))
        self.add_tracker("device_tracker.time_behind", (44.3449, -106.9608), now - timedelta(minutes=2))
        self.add_tracker("device_tracker.position_behind", (44.346, -106.9608), now - timedelta(seconds=5))
        self.add_tracker("device_tracker.not_received")
        self.add_tracker("device_tracker.missing")
        self.add_tracker("device_tracker.unavailable")
        self.add_tracker("device_tracker.no_coordinates")
        states = [
            self.state("device_tracker.in_sync", last_updated=now),
            self.state("device_tracker.time_behind", last_updated=now),
            self.state("device_tracker.position_behind", last_updated=now),
            self.state("device_tracker.not_received", last_updated=now),
            self.state("device_tracker.unavailable", state="unavailable", latitude=None, longitude=None),
            self.state("device_tracker.no_coordinates", latitude="north", longitude=None),
            self.state("device_tracker.unregistered", last_updated=now),
        ]

        with self.mock_home_assistant(states) as urlopen:
            result = run_check()

        self.assertTrue(result["connected"])
        self.assertEqual(result["version"], "2026.12.1")
        self.assertEqual(result["location_name"], "Guest Ranch")
        statuses = {row["entity_id"]: row["status"] for row in result["rows"]}
        self.assertEqual(statuses, {
            "device_tracker.in_sync": "in_sync",
            "device_tracker.time_behind": "django_behind",
            "device_tracker.position_behind": "django_behind",
            "device_tracker.not_received": "not_received",
            "device_tracker.missing": "not_in_ha",
            "device_tracker.unavailable": "unavailable",
            "device_tracker.no_coordinates": "no_coordinates",
        })
        self.assertEqual(result["unregistered_entities"], ["device_tracker.unregistered"])
        self.assertEqual(urlopen.call_count, 3)

    def test_bss_packet_matches_registered_sensor_and_callsign_with_meshtastic(self):
        now = timezone.now()
        bss_device_id = "bss|sensor.camper_uv_pro_last_bss_packet|grace"
        self.add_tracker(bss_device_id, (44.3449333, -106.9608), now)
        self.add_tracker("device_tracker.meshtastic_grace", (44.3449, -106.9608), now)
        states = [
            self.state("device_tracker.meshtastic_grace", last_updated=now),
            {
                "entity_id": "sensor.camper_uv_pro_last_bss_packet",
                "state": "2026-12-23T18:37:33.227175",
                "attributes": {
                    "direction": "rx",
                    "callsign": "Grace",
                    "location_hex": "144CACCF0988092200000093",
                    "latitude": 44.34493333333333,
                    "longitude": -106.9608,
                    "altitude": 2338,
                },
                "last_updated": now.isoformat(),
            },
        ]

        with self.mock_home_assistant(states):
            result = run_check()

        rows = {row["entity_id"]: row for row in result["rows"]}
        self.assertEqual(rows[bss_device_id]["status"], "in_sync")
        self.assertAlmostEqual(rows[bss_device_id]["ha_latitude"], 44.34493333333333)
        self.assertEqual(rows["device_tracker.meshtastic_grace"]["status"], "in_sync")

    def test_bss_comparison_hides_nonmatching_callsign_and_transmitted_packets(self):
        bss_device_id = "bss|sensor.camper_uv_pro_last_bss_packet|grace"
        self.add_tracker(bss_device_id)

        for direction, callsign, location_hex in (
            ("rx", "Wrangler", "144CACCF0988092200000093"),
            ("tx", "Grace", "144CACCF0988092200000093"),
            ("rx", "Grace", None),
        ):
            with self.subTest(direction=direction, callsign=callsign, location_hex=location_hex):
                states = [{
                    "entity_id": "sensor.camper_uv_pro_last_bss_packet",
                    "state": "2026-12-23T18:37:33.227175",
                    "attributes": {
                        "direction": direction,
                        "callsign": callsign,
                        "location_hex": location_hex,
                        "latitude": 44.5,
                        "longitude": -106.5,
                    },
                    "last_updated": timezone.now().isoformat(),
                }]

                with self.mock_home_assistant(states):
                    result = run_check()

                row = result["rows"][0]
                self.assertEqual(row["status"], "no_matching_packet")
                self.assertIsNone(row["ha_latitude"])
                self.assertIsNone(row["ha_longitude"])

    def test_bss_device_id_normalizes_case_and_rejects_ids_over_api_limit(self):
        self.assertEqual(
            bss_device_id(" SENSOR.Camper_BSS ", " Grace "),
            "bss|sensor.camper_bss|grace",
        )
        self.assertIsNone(bss_device_id("sensor." + "a" * 50, "Grace"))

    def test_unregistered_bss_packet_suggests_composite_tracker_id(self):
        states = [
            {
                "entity_id": "sensor.camper_uv_pro_last_bss_packet",
                "state": "2026-12-23T18:37:33.227175",
                "attributes": {
                    "direction": "rx",
                    "callsign": "Grace",
                    "location_hex": "144CACCF0988092200000093",
                    "latitude": 44.34493333333333,
                    "longitude": -106.9608,
                },
                "last_updated": timezone.now().isoformat(),
            },
            {
                "entity_id": "sensor.invalid_location_packet",
                "state": "2026-12-23T18:37:34.227175",
                "attributes": {
                    "direction": "rx",
                    "callsign": "NoFix",
                    "location_hex": "000000000000000000000000",
                    "latitude": 0,
                    "longitude": 0,
                },
                "last_updated": timezone.now().isoformat(),
            },
        ]

        with self.mock_home_assistant(states):
            result = run_check()

        self.assertEqual(
            result["unregistered_entities"],
            ["bss|sensor.camper_uv_pro_last_bss_packet|grace"],
        )

    def test_401_reports_a_bad_token(self):
        error = urllib.error.HTTPError("http://home-assistant.test:8123/api/", 401, "Unauthorized", {}, None)
        with patch("apps.trails.home_assistant.urllib.request.urlopen", side_effect=error):
            result = run_check()

        self.assertFalse(result["connected"])
        self.assertIn("rejected the long-lived access token", result["error"])

    def test_connection_error_reports_home_assistant_unreachable(self):
        error = urllib.error.URLError(ConnectionRefusedError("connection refused"))
        with patch("apps.trails.home_assistant.urllib.request.urlopen", side_effect=error):
            result = run_check()

        self.assertFalse(result["connected"])
        self.assertIn("Could not reach Home Assistant", result["error"])

    def test_unconfigured_page_shows_setup_without_http_calls(self):
        with override_settings(TRAILS_HOME_ASSISTANT_URL="", TRAILS_HOME_ASSISTANT_TOKEN=""):
            with patch("apps.trails.home_assistant.urllib.request.urlopen") as urlopen:
                response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "<code>TRAILS_HOME_ASSISTANT_URL</code>", html=True)
        self.assertContains(response, "TRAILS_HOME_ASSISTANT_TOKEN")
        self.assertContains(response, "Not configured")
        self.assertTrue(response.context["location_api_configured"])
        self.assertEqual(
            response.context["location_api_url"],
            response.wsgi_request.build_absolute_uri(reverse("trails:api_location_update")),
        )
        urlopen.assert_not_called()

    def test_trails_access_without_staff_tracking_cannot_open_check(self):
        user = self.make_user("trails_only_check", ["Trails"])
        self.client.force_login(user)

        with patch("apps.trails.home_assistant.urllib.request.urlopen") as urlopen:
            response = self.client.get(self.url)

        self.assertEqual(response.status_code, 403)
        urlopen.assert_not_called()

    def test_staff_positions_section_links_to_check_page(self):
        trail = Trail.objects.create(name="Creek Trail", route=NORTH_SOUTH_ROUTE)
        response = self.client.get(reverse("trails:trail_detail", args=[trail.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse("trails:home_assistant_check"))
        self.assertContains(response, "Check Home Assistant link")

    def test_success_page_never_renders_home_assistant_token(self):
        with self.mock_home_assistant([]):
            response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Connected")
        self.assertContains(response, "http://home-assistant.test:8123")
        self.assertNotContains(response, "ha-long-lived-test-token")


@override_settings(
    TRAILS_HOME_ASSISTANT_URL="http://env-home-assistant.test:8123",
    TRAILS_HOME_ASSISTANT_TOKEN="env-token",
    TRAILS_HOME_ASSISTANT_VERIFY_SSL=True,
    TRAILS_HOME_ASSISTANT_TIMEOUT_SECONDS=5,
)
class HomeAssistantSettingsTests(TestCase):
    def setUp(self):
        self.url = reverse("trails:home_assistant_settings")
        self.check_url = reverse("trails:home_assistant_check")
        self.editor = self.make_user("tracking_editor", write=True)
        self.client.force_login(self.editor)

    def make_user(self, username, write=False):
        user = User.objects.create_user(username=username, password="password123")
        group = Group.objects.create(name=f"{username}-group")
        for module in ["Trails", "Staff Tracking"]:
            set_module_permissions(group, module, "read", True)
        if write:
            set_module_permissions(group, "Staff Tracking", "write", True)
        user.groups.add(group)
        return user

    def post_settings(self, **overrides):
        data = {
            "url": "https://ha.ranch.test:8123/",
            "token": "web-token",
            "verify_ssl": "on",
            "timeout_seconds": "8",
        }
        data.update(overrides)
        return self.client.post(self.url, {key: value for key, value in data.items() if value is not None})

    def test_environment_settings_are_used_until_web_settings_are_saved(self):
        self.assertEqual(connection_settings()["source"], "environment")
        self.assertEqual(connection_settings()["url"], "http://env-home-assistant.test:8123")

        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Server environment")
        self.assertEqual(response.context["form"]["url"].value(), "http://env-home-assistant.test:8123")
        self.assertNotContains(response, "env-token")

    def test_saving_settings_redirects_to_check_and_replaces_environment(self):
        response = self.post_settings()

        self.assertRedirects(response, self.check_url, fetch_redirect_response=False)
        saved = HomeAssistantConnection.load()
        self.assertEqual(saved.url, "https://ha.ranch.test:8123")
        self.assertEqual(saved.token, "web-token")
        self.assertEqual(saved.timeout_seconds, 8)
        self.assertTrue(saved.verify_ssl)
        self.assertEqual(saved.updated_by, self.editor)
        self.assertEqual(connection_settings(), {
            "source": "web",
            "url": "https://ha.ranch.test:8123",
            "token": "web-token",
            "verify_ssl": True,
            "timeout": 8,
        })

    def test_check_uses_saved_settings_and_bearer_token(self):
        self.post_settings(url="http://ha.ranch.test:8123", verify_ssl=None)
        payloads = [{"message": "API running."}, {"version": "2026.12.1"}, []]

        with patch(
            "apps.trails.home_assistant.urllib.request.urlopen",
            side_effect=[FakeHomeAssistantResponse(payload) for payload in payloads],
        ) as urlopen:
            response = self.client.get(self.check_url)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["connected"])
        self.assertEqual(response.context["settings_source"], "web")
        self.assertContains(response, "Web interface")
        request = urlopen.call_args_list[0].args[0]
        self.assertEqual(request.full_url, "http://ha.ranch.test:8123/api/")
        self.assertEqual(request.get_header("Authorization"), "Bearer web-token")
        self.assertEqual(urlopen.call_args_list[0].kwargs["timeout"], 8)
        self.assertNotContains(response, "web-token")

    def test_saved_token_is_never_rendered_and_is_kept_when_blank(self):
        self.post_settings()

        response = self.client.get(self.url)
        self.assertNotContains(response, "web-token")
        self.assertContains(response, "A token is saved")

        response = self.post_settings(token="", timeout_seconds="12")
        self.assertRedirects(response, self.check_url, fetch_redirect_response=False)
        saved = HomeAssistantConnection.load()
        self.assertEqual(saved.token, "web-token")
        self.assertEqual(saved.timeout_seconds, 12)

    def test_changing_url_requires_token_again(self):
        self.post_settings()

        response = self.post_settings(url="http://other-host.test:8123", token="")

        self.assertEqual(response.status_code, 200)
        self.assertFormError(
            response.context["form"], "token", "Re-enter the token when changing the Home Assistant URL."
        )
        self.assertEqual(HomeAssistantConnection.load().url, "https://ha.ranch.test:8123")

    def test_first_save_requires_token(self):
        response = self.post_settings(token="")

        self.assertEqual(response.status_code, 200)
        self.assertFormError(response.context["form"], "token", "Enter the Home Assistant long-lived access token.")
        self.assertIsNone(HomeAssistantConnection.load())

    def test_bearer_prefix_is_removed_from_pasted_token(self):
        self.post_settings(token="Bearer pasted-token")

        self.assertEqual(HomeAssistantConnection.load().token, "pasted-token")

    def test_invalid_urls_and_timeouts_are_rejected(self):
        for url in ["homeassistant.local:8123", "ftp://ha.test", "http://user:pass@ha.test", "http://ha.test/?x=1"]:
            with self.subTest(url=url):
                response = self.post_settings(url=url)
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.context["form"].has_error("url"))

        response = self.post_settings(timeout_seconds="0")
        self.assertTrue(response.context["form"].has_error("timeout_seconds"))
        response = self.post_settings(timeout_seconds="31")
        self.assertTrue(response.context["form"].has_error("timeout_seconds"))
        self.assertIsNone(HomeAssistantConnection.load())

    def test_remove_restores_environment_settings(self):
        self.post_settings()

        response = self.client.post(self.url, {"action": "remove"})

        self.assertRedirects(response, self.url, fetch_redirect_response=False)
        self.assertIsNone(HomeAssistantConnection.load())
        self.assertEqual(connection_settings()["source"], "environment")

    def test_read_only_staff_cannot_open_or_change_settings(self):
        self.client.force_login(self.make_user("tracking_reader"))

        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.post_settings().status_code, 403)
        self.assertIsNone(HomeAssistantConnection.load())

        with override_settings(TRAILS_HOME_ASSISTANT_URL="", TRAILS_HOME_ASSISTANT_TOKEN=""):
            response = self.client.get(self.check_url)
        self.assertFalse(response.context["can_configure"])
        self.assertNotContains(response, self.url)

    def test_check_page_links_editors_to_settings(self):
        with override_settings(TRAILS_HOME_ASSISTANT_URL="", TRAILS_HOME_ASSISTANT_TOKEN=""):
            response = self.client.get(self.check_url)

        self.assertTrue(response.context["can_configure"])
        self.assertContains(response, self.url)
        self.assertContains(response, "Connection settings")


@override_settings(TRAILS_LOCATION_API_TOKEN=API_TOKEN, TRAILS_LOCATION_API_REQUIRE_HTTPS=False)
class LocationReceiverSettingsTests(TestCase):
    def setUp(self):
        self.settings_url = reverse("trails:location_receiver_settings")
        self.check_url = reverse("trails:home_assistant_check")
        self.api_url = reverse("trails:api_location_update")
        self.editor = self.make_user("receiver_editor", write=True)
        self.client.force_login(self.editor)
        employee = Employee.objects.create(first_name="Grace", last_name="Wrangler")
        self.tracker = StaffTracker.objects.create(employee=employee, device_id="device_tracker.grace_radio")

    def make_user(self, username, write=False):
        user = User.objects.create_user(username=username, password="password123")
        group = Group.objects.create(name=f"{username}-group")
        set_module_permissions(group, "Staff Tracking", "read", True)
        if write:
            set_module_permissions(group, "Staff Tracking", "write", True)
        user.groups.add(group)
        return user

    def post_api(self, token):
        payload = {
            "device_id": self.tracker.device_id,
            "latitude": 44.3449,
            "longitude": -106.9608,
            "observed_at": timezone.now().isoformat(),
        }
        return self.client.post(
            self.api_url,
            data=json.dumps(payload),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {token}",
        )

    def generate_token(self):
        response = self.client.post(self.settings_url, {"action": "generate"})
        self.assertEqual(response.status_code, 200)
        return response, response.context["generated_token"]

    def test_generated_token_is_shown_once_hashed_and_accepted_by_api(self):
        response, generated_token = self.generate_token()
        saved = LocationReceiverSettings.load()

        self.assertTrue(generated_token)
        self.assertEqual(response.content.decode().count(generated_token), 1)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(saved.token_hash, hash_token(generated_token))
        self.assertEqual(saved.token_hint, generated_token[-4:])
        self.assertNotEqual(saved.token_hash, generated_token)
        self.assertEqual(saved.updated_by, self.editor)
        self.assertEqual(self.post_api(generated_token).status_code, 200)

    def test_web_token_replaces_environment_token_and_wrong_token_is_rejected(self):
        _, generated_token = self.generate_token()

        self.assertEqual(self.post_api(API_TOKEN).status_code, 401)
        self.assertEqual(self.post_api("incorrect-token").status_code, 401)
        self.assertEqual(self.post_api(generated_token).status_code, 200)

    def test_rotating_token_invalidates_the_previous_web_token(self):
        _, old_token = self.generate_token()
        _, new_token = self.generate_token()

        self.assertNotEqual(old_token, new_token)
        self.assertEqual(self.post_api(old_token).status_code, 401)
        self.assertEqual(self.post_api(new_token).status_code, 200)

    def test_removing_web_token_falls_back_to_environment_token(self):
        self.generate_token()

        response = self.client.post(self.settings_url, {"action": "remove_token"})

        self.assertRedirects(response, self.settings_url, fetch_redirect_response=False)
        saved = LocationReceiverSettings.load()
        self.assertEqual(saved.token_hash, "")
        self.assertEqual(saved.token_hint, "")
        self.assertEqual(token_source(), "environment")
        self.assertEqual(self.post_api(API_TOKEN).status_code, 200)

    @override_settings(TRAILS_LOCATION_API_TOKEN="")
    def test_api_is_disabled_after_removal_when_no_environment_token_exists(self):
        self.generate_token()
        self.client.post(self.settings_url, {"action": "remove_token"})

        self.assertEqual(token_source(), "none")
        self.assertEqual(self.post_api(API_TOKEN).status_code, 503)

    def test_public_base_url_is_saved_and_used_by_check_page(self):
        response = self.client.post(self.settings_url, {
            "action": "save_url",
            "public_base_url": "https://ranch.example.com/",
        })

        self.assertRedirects(response, self.settings_url, fetch_redirect_response=False)
        self.assertEqual(
            LocationReceiverSettings.load().public_base_url,
            "https://ranch.example.com",
        )
        with patch("apps.trails.views.run_check", return_value={"configured": False, "connected": False}):
            check_response = self.client.get(self.check_url)
        self.assertContains(check_response, "https://ranch.example.com/trails/api/locations/")
        self.assertFalse(check_response.context["location_api_loopback"])

    def test_paths_are_rejected_and_loopback_address_is_warned(self):
        response = self.client.post(self.settings_url, {
            "action": "save_url",
            "public_base_url": "https://ranch.example.com/trails",
        })

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["form"].has_error("public_base_url"))
        self.assertIsNone(LocationReceiverSettings.load())

        self.client.post(self.settings_url, {
            "action": "save_url",
            "public_base_url": "http://127.0.0.1:8000",
        })
        with patch("apps.trails.views.run_check", return_value={"configured": False, "connected": False}):
            check_response = self.client.get(self.check_url)
        self.assertTrue(check_response.context["location_api_loopback"])
        self.assertContains(check_response, "Home Assistant will try to reach itself")

    def test_read_only_staff_cannot_open_receiver_settings(self):
        self.client.force_login(self.make_user("receiver_reader"))

        self.assertEqual(self.client.get(self.settings_url).status_code, 403)
        self.assertEqual(self.client.post(self.settings_url, {"action": "generate"}).status_code, 403)
        self.assertIsNone(LocationReceiverSettings.load())

    def test_check_page_never_displays_generated_token(self):
        _, generated_token = self.generate_token()
        with patch("apps.trails.views.run_check", return_value={"configured": False, "connected": False}):
            response = self.client.get(self.check_url)

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, generated_token)
        self.assertContains(response, f"ends in {generated_token[-4:]}")
