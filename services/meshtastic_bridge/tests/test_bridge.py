import io
import json
import time
import unittest
import urllib.error
from datetime import datetime, timezone

from services.meshtastic_bridge.bridge import (
    BridgeConfig,
    ConfigError,
    LocationApiClient,
    PositionForwarder,
)
from services.meshtastic_bridge.parsing import (
    PositionReport,
    SkipMessage,
    estimate_accuracy_m,
    node_id_from_number,
    parse_mqtt_message,
)

NOW = int(time.time())

# Captured-format sample of a Meshtastic JSON uplink position packet.
SAMPLE_JSON_POSITION = {
    "channel": 0,
    "from": 2130636288,
    "hops_away": 1,
    "id": 1802164233,
    "payload": {
        "PDOP": 185,
        "altitude": 2318,
        "ground_speed": 0,
        "ground_track": 0,
        "latitude_i": 443449666,
        "longitude_i": -1069607333,
        "precision_bits": 32,
        "sats_in_view": 9,
        "time": NOW - 30,
    },
    "rssi": -98,
    "sender": "!a1b2c3d4",
    "snr": 6.25,
    "timestamp": NOW - 5,
    "to": 4294967295,
    "type": "position",
}
JSON_TOPIC = "msh/US/2/json/LongFast/!a1b2c3d4"
PROTO_TOPIC = "msh/US/2/e/LongFast/!a1b2c3d4"


def json_bytes(**overrides):
    message = json.loads(json.dumps(SAMPLE_JSON_POSITION))
    payload_overrides = overrides.pop("payload", {})
    message.update(overrides)
    message["payload"].update(payload_overrides)
    return json.dumps(message).encode()


def load_protobufs():
    try:
        from meshtastic.protobuf import mesh_pb2, mqtt_pb2, portnums_pb2
    except ImportError:
        try:
            from meshtastic import mesh_pb2, mqtt_pb2, portnums_pb2
        except ImportError:
            return None
    return mesh_pb2, mqtt_pb2, portnums_pb2


PROTOBUFS = load_protobufs()


class JsonParsingTests(unittest.TestCase):
    def test_parses_sample_position(self):
        report = parse_mqtt_message(JSON_TOPIC, json_bytes())

        self.assertEqual(report.device_id, "!7efeee00")
        self.assertAlmostEqual(report.latitude, 44.3449666)
        self.assertAlmostEqual(report.longitude, -106.9607333)
        self.assertEqual(report.altitude_m, 2318.0)
        self.assertEqual(report.observed_at, datetime.fromtimestamp(NOW - 30, tz=timezone.utc))
        self.assertEqual(report.time_source, "gps")
        self.assertEqual(report.accuracy_m, 9.2)
        self.assertEqual(report.packet_id, 1802164233)

    def test_device_id_is_origin_node_not_gateway(self):
        report = parse_mqtt_message(JSON_TOPIC, json_bytes())
        self.assertNotEqual(report.device_id, SAMPLE_JSON_POSITION["sender"])

    def test_falls_back_to_gateway_timestamp_without_gps_time(self):
        report = parse_mqtt_message(JSON_TOPIC, json_bytes(payload={"time": 0}))
        self.assertEqual(report.observed_at, datetime.fromtimestamp(NOW - 5, tz=timezone.utc))
        self.assertEqual(report.time_source, "gateway")

    def test_reduced_precision_increases_accuracy_estimate(self):
        report = parse_mqtt_message(JSON_TOPIC, json_bytes(payload={"precision_bits": 16, "PDOP": 0}))
        self.assertGreater(report.accuracy_m, 300)

    def test_api_payload_contract(self):
        payload = parse_mqtt_message(JSON_TOPIC, json_bytes()).to_api_payload()
        self.assertEqual(
            set(payload), {"device_id", "latitude", "longitude", "observed_at", "altitude_m", "accuracy_m"}
        )
        self.assertTrue(payload["observed_at"].endswith("+00:00"))

    def test_skips_non_position_messages(self):
        for message_type in ("text", "telemetry", "nodeinfo"):
            with self.subTest(message_type=message_type):
                with self.assertRaises(SkipMessage):
                    parse_mqtt_message(JSON_TOPIC, json_bytes(type=message_type))

    def test_skips_position_without_fix(self):
        with self.assertRaises(SkipMessage):
            parse_mqtt_message(JSON_TOPIC, json_bytes(payload={"latitude_i": 0, "longitude_i": 0}))

    def test_skips_malformed_json_and_unknown_topics(self):
        with self.assertRaises(SkipMessage):
            parse_mqtt_message(JSON_TOPIC, b"{not json")
        with self.assertRaises(SkipMessage):
            parse_mqtt_message("msh/US/2/stat/!a1b2c3d4", b"online")

    def test_node_id_and_accuracy_helpers(self):
        self.assertEqual(node_id_from_number(0xA1B2C3D4), "!a1b2c3d4")
        self.assertIsNone(estimate_accuracy_m(32, None, None))
        self.assertEqual(estimate_accuracy_m(None, 120, None), 6.0)


@unittest.skipIf(PROTOBUFS is None, "meshtastic package not installed")
class ProtobufParsingTests(unittest.TestCase):
    def envelope_bytes(self, encrypted=False, portnum=None, position_kwargs=None):
        mesh_pb2, mqtt_pb2, portnums_pb2 = PROTOBUFS
        position = mesh_pb2.Position(
            latitude_i=443449333,
            longitude_i=-1069608333,
            altitude=2325,
            time=NOW - 60,
            precision_bits=32,
            **(position_kwargs or {}),
        )
        envelope = mqtt_pb2.ServiceEnvelope(channel_id="LongFast", gateway_id="!a1b2c3d4")
        packet = envelope.packet
        setattr(packet, "from", 0x12345678)
        packet.id = 42
        packet.rx_time = NOW - 2
        if encrypted:
            packet.encrypted = b"\x01\x02\x03"
        else:
            packet.decoded.portnum = portnum if portnum is not None else portnums_pb2.PortNum.POSITION_APP
            packet.decoded.payload = position.SerializeToString()
        return envelope.SerializeToString()

    def test_parses_unencrypted_position_envelope(self):
        report = parse_mqtt_message(PROTO_TOPIC, self.envelope_bytes())

        self.assertEqual(report.device_id, "!12345678")
        self.assertAlmostEqual(report.latitude, 44.3449333)
        self.assertAlmostEqual(report.longitude, -106.9608333)
        self.assertEqual(report.altitude_m, 2325.0)
        self.assertEqual(report.observed_at, datetime.fromtimestamp(NOW - 60, tz=timezone.utc))
        self.assertEqual(report.packet_id, 42)

    def test_skips_encrypted_envelope(self):
        with self.assertRaisesRegex(SkipMessage, "encrypted"):
            parse_mqtt_message(PROTO_TOPIC, self.envelope_bytes(encrypted=True))

    def test_skips_non_position_port(self):
        _, _, portnums_pb2 = PROTOBUFS
        with self.assertRaises(SkipMessage):
            parse_mqtt_message(PROTO_TOPIC, self.envelope_bytes(portnum=portnums_pb2.PortNum.TEXT_MESSAGE_APP))


class ConfigTests(unittest.TestCase):
    BASE_ENV = {
        "BRIDGE_API_URL": "https://ranch.example.com/trails/api/locations/",
        "BRIDGE_API_TOKEN": "secret",
        "MQTT_HOST": "mqtt.example.com",
    }

    def test_defaults(self):
        config = BridgeConfig.from_env(dict(self.BASE_ENV))
        self.assertEqual(config.mqtt_port, 8883)
        self.assertTrue(config.mqtt_tls)
        self.assertEqual(config.mqtt_topics, ["msh/#"])

    def test_missing_required_values(self):
        with self.assertRaisesRegex(ConfigError, "BRIDGE_API_TOKEN"):
            BridgeConfig.from_env({"BRIDGE_API_URL": "https://x", "MQTT_HOST": "m"})

    def test_rejects_plain_http_unless_explicitly_allowed(self):
        env = dict(self.BASE_ENV, BRIDGE_API_URL="http://127.0.0.1:8000/trails/api/locations/")
        with self.assertRaisesRegex(ConfigError, "HTTPS"):
            BridgeConfig.from_env(env)
        env["BRIDGE_ALLOW_INSECURE_HTTP"] = "true"
        self.assertTrue(BridgeConfig.from_env(env).allow_insecure_http)

    def test_topics_are_comma_separated(self):
        env = dict(self.BASE_ENV, MQTT_TOPICS="msh/US/2/json/#, msh/US/2/e/#")
        self.assertEqual(BridgeConfig.from_env(env).mqtt_topics, ["msh/US/2/json/#", "msh/US/2/e/#"])


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class FakeOpener:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.requests = []

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return FakeResponse(json.dumps(outcome).encode())


def http_error(code):
    return urllib.error.HTTPError("https://x", code, "error", {}, io.BytesIO(b'{"error": "nope"}'))


def make_client(outcomes, attempts=3):
    config = BridgeConfig(
        api_url="https://ranch.example.com/trails/api/locations/",
        api_token="secret-token",
        mqtt_host="mqtt.example.com",
        api_max_attempts=attempts,
    )
    opener = FakeOpener(outcomes)
    sleeps = []
    return LocationApiClient(config, opener=opener, sleep=sleeps.append), opener, sleeps


REPORT = PositionReport(
    device_id="!7efeee00",
    latitude=44.3449666,
    longitude=-106.9607333,
    observed_at=datetime.fromtimestamp(NOW - 30, tz=timezone.utc),
    accuracy_m=9.2,
)


class LocationApiClientTests(unittest.TestCase):
    def test_posts_json_with_bearer_token(self):
        client, opener, _ = make_client([{"status": "updated"}])

        self.assertEqual(client.post(REPORT), "updated")
        request = opener.requests[0]
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Authorization"), "Bearer secret-token")
        self.assertEqual(request.get_header("Content-type"), "application/json")
        body = json.loads(request.data)
        self.assertEqual(body["device_id"], "!7efeee00")
        self.assertEqual(body["accuracy_m"], 9.2)

    def test_client_errors_are_not_retried(self):
        client, opener, sleeps = make_client([http_error(403)])
        self.assertEqual(client.post(REPORT), "rejected")
        self.assertEqual(len(opener.requests), 1)
        self.assertEqual(sleeps, [])

    def test_server_and_network_errors_are_retried(self):
        client, opener, sleeps = make_client(
            [http_error(503), urllib.error.URLError("down"), {"status": "updated"}]
        )
        self.assertEqual(client.post(REPORT), "updated")
        self.assertEqual(len(opener.requests), 3)
        self.assertEqual(sleeps, [2, 4])

    def test_gives_up_after_max_attempts(self):
        client, opener, _ = make_client([http_error(500), http_error(500)], attempts=2)
        self.assertEqual(client.post(REPORT), "failed")
        self.assertEqual(len(opener.requests), 2)


class RecordingClient:
    def __init__(self, status="updated"):
        self.status = status
        self.reports = []

    def post(self, report):
        self.reports.append(report)
        return self.status


class PositionForwarderTests(unittest.TestCase):
    def test_forwards_position(self):
        api = RecordingClient()
        forwarder = PositionForwarder(api)

        self.assertEqual(forwarder.handle(JSON_TOPIC, json_bytes()), "updated")
        self.assertEqual(api.reports[0].device_id, "!7efeee00")

    def test_drops_duplicate_packet_relayed_by_second_gateway(self):
        api = RecordingClient()
        forwarder = PositionForwarder(api)

        forwarder.handle(JSON_TOPIC, json_bytes())
        self.assertIsNone(forwarder.handle("msh/US/2/json/LongFast/!99999999", json_bytes(sender="!99999999")))
        self.assertEqual(len(api.reports), 1)

    def test_drops_out_of_order_positions(self):
        api = RecordingClient()
        forwarder = PositionForwarder(api)

        forwarder.handle(JSON_TOPIC, json_bytes(id=1, payload={"time": NOW - 10}))
        self.assertIsNone(forwarder.handle(JSON_TOPIC, json_bytes(id=2, payload={"time": NOW - 20})))
        self.assertEqual(forwarder.handle(JSON_TOPIC, json_bytes(id=3, payload={"time": NOW})), "updated")
        self.assertEqual([report.packet_id for report in api.reports], [1, 3])

    def test_failed_post_does_not_block_retry_of_same_time(self):
        api = RecordingClient(status="failed")
        forwarder = PositionForwarder(api)

        forwarder.handle(JSON_TOPIC, json_bytes(id=1))
        api.status = "updated"
        self.assertEqual(forwarder.handle(JSON_TOPIC, json_bytes(id=2)), "updated")

    def test_ignores_skipped_messages(self):
        api = RecordingClient()
        forwarder = PositionForwarder(api)
        self.assertIsNone(forwarder.handle(JSON_TOPIC, json_bytes(type="text")))
        self.assertEqual(api.reports, [])


if __name__ == "__main__":
    unittest.main()
