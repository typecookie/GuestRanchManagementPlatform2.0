"""
Parse Meshtastic MQTT messages into normalized position reports.

Two uplink formats are supported:

* JSON (``msh/<region>/2/json/<channel>/<gateway>``): requires "JSON output
  enabled" on the gateway node (ESP32 firmware only).
* Protobuf ServiceEnvelope (``msh/<region>/2/e/<channel>/<gateway>``): requires
  the optional ``meshtastic`` Python package. Packets must reach the broker
  unencrypted (disable "Encryption enabled" on the MQTT module of the gateway and
  rely on the private broker's TLS + authentication instead); encrypted packets
  are skipped.
"""
import json
import math
from dataclasses import dataclass
from datetime import datetime, timezone

# Typical GPS user-equivalent range error, used to turn DOP into meters.
GPS_UERE_M = 5.0
METERS_PER_DEGREE = 111_320.0


@dataclass(frozen=True)
class PositionReport:
    device_id: str
    latitude: float
    longitude: float
    observed_at: datetime
    altitude_m: float | None = None
    accuracy_m: float | None = None
    packet_id: int | None = None
    time_source: str = "gps"

    def to_api_payload(self):
        payload = {
            "device_id": self.device_id,
            "latitude": self.latitude,
            "longitude": self.longitude,
            "observed_at": self.observed_at.isoformat(),
        }
        if self.altitude_m is not None:
            payload["altitude_m"] = self.altitude_m
        if self.accuracy_m is not None:
            payload["accuracy_m"] = self.accuracy_m
        return payload


class SkipMessage(Exception):
    """The MQTT message is valid but carries no usable position."""


def node_id_from_number(number):
    return f"!{int(number) & 0xFFFFFFFF:08x}"


def estimate_accuracy_m(precision_bits=None, hdop=None, pdop=None):
    """
    Rough horizontal accuracy estimate in meters.

    ``precision_bits`` < 32 means the channel deliberately truncates positions;
    ``hdop``/``pdop`` are Meshtastic DOP values in hundredths.
    """
    estimates = []
    if precision_bits and 0 < precision_bits < 32:
        cell_degrees = (2 ** (32 - precision_bits)) * 1e-7
        estimates.append(cell_degrees * METERS_PER_DEGREE / 2)
    dop = hdop or pdop
    if dop and dop > 0:
        estimates.append(dop / 100 * GPS_UERE_M)
    if not estimates:
        return None
    return round(max(estimates), 1)


def _to_datetime(seconds):
    if not seconds:
        return None
    try:
        value = float(seconds)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    try:
        return datetime.fromtimestamp(value, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def build_report(node_number, latitude_i, longitude_i, *, fix_time=None, receive_time=None,
                 altitude=None, precision_bits=None, hdop=None, pdop=None, packet_id=None):
    if node_number is None:
        raise SkipMessage("missing sender node number")
    if not latitude_i and not longitude_i:
        raise SkipMessage("position has no GPS fix")

    latitude = int(latitude_i) * 1e-7
    longitude = int(longitude_i) * 1e-7
    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        raise SkipMessage("position is out of range")

    observed_at = _to_datetime(fix_time)
    time_source = "gps"
    if observed_at is None:
        observed_at = _to_datetime(receive_time)
        time_source = "gateway"
    if observed_at is None:
        raise SkipMessage("position has no timestamp")

    return PositionReport(
        device_id=node_id_from_number(node_number),
        latitude=round(latitude, 7),
        longitude=round(longitude, 7),
        observed_at=observed_at,
        altitude_m=float(altitude) if altitude not in (None, "") else None,
        accuracy_m=estimate_accuracy_m(precision_bits, hdop, pdop),
        packet_id=int(packet_id) if packet_id not in (None, "") else None,
        time_source=time_source,
    )


def parse_json_message(payload_bytes):
    try:
        message = json.loads(payload_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise SkipMessage("not valid JSON")
    if not isinstance(message, dict):
        raise SkipMessage("not a JSON object")
    if message.get("type") != "position":
        raise SkipMessage(f"ignoring message type {message.get('type')!r}")

    position = message.get("payload")
    if not isinstance(position, dict):
        raise SkipMessage("position message has no payload")

    return build_report(
        message.get("from"),
        position.get("latitude_i"),
        position.get("longitude_i"),
        fix_time=position.get("time") or position.get("timestamp"),
        receive_time=message.get("timestamp"),
        altitude=position.get("altitude"),
        precision_bits=position.get("precision_bits"),
        hdop=position.get("HDOP"),
        pdop=position.get("PDOP"),
        packet_id=message.get("id"),
    )


def _load_protobufs():
    try:
        from meshtastic.protobuf import mesh_pb2, mqtt_pb2, portnums_pb2
    except ImportError:
        try:
            from meshtastic import mesh_pb2, mqtt_pb2, portnums_pb2
        except ImportError:
            return None
    return mesh_pb2, mqtt_pb2, portnums_pb2


def parse_protobuf_message(payload_bytes):
    modules = _load_protobufs()
    if modules is None:
        raise SkipMessage("protobuf uplink received but the 'meshtastic' package is not installed")
    mesh_pb2, mqtt_pb2, portnums_pb2 = modules

    envelope = mqtt_pb2.ServiceEnvelope()
    try:
        envelope.ParseFromString(payload_bytes)
    except Exception:
        raise SkipMessage("not a valid ServiceEnvelope")

    packet = envelope.packet
    if not packet.HasField("decoded"):
        raise SkipMessage("packet is encrypted; disable MQTT encryption on the gateway or enable JSON output")
    if packet.decoded.portnum != portnums_pb2.PortNum.POSITION_APP:
        raise SkipMessage("ignoring non-position packet")

    position = mesh_pb2.Position()
    try:
        position.ParseFromString(packet.decoded.payload)
    except Exception:
        raise SkipMessage("position payload could not be decoded")

    try:
        altitude = position.altitude if position.HasField("altitude") else None
    except ValueError:
        # Older protobuf definitions declare altitude without field presence.
        altitude = position.altitude or None

    return build_report(
        getattr(packet, "from"),
        position.latitude_i,
        position.longitude_i,
        fix_time=position.time or position.timestamp,
        receive_time=packet.rx_time,
        altitude=altitude,
        precision_bits=position.precision_bits,
        hdop=position.HDOP,
        pdop=position.PDOP,
        packet_id=packet.id,
    )


def parse_mqtt_message(topic, payload_bytes):
    """Dispatch on the Meshtastic topic layout and return a PositionReport."""
    parts = topic.split("/")
    if "json" in parts:
        return parse_json_message(payload_bytes)
    if "e" in parts:
        return parse_protobuf_message(payload_bytes)
    if "stat" in parts or "map" in parts:
        raise SkipMessage("ignoring status/map topic")
    raise SkipMessage(f"unrecognized topic {topic!r}")
