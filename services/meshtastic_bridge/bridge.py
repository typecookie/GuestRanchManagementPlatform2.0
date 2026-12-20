"""
Meshtastic MQTT -> Guest Ranch location API bridge.

Runs as its own process (see deploy/meshtastic-bridge.service). It subscribes
to a *private*, authenticated MQTT broker that Meshtastic gateway nodes uplink
to, converts position packets to the location API contract, and POSTs them to
Django over HTTPS with a bearer token. It has no database access.

Configuration comes only from environment variables (see
meshtastic-bridge.env.example); never commit real credentials.

Run:  python -m services.meshtastic_bridge.bridge
"""
import json
import logging
import os
import ssl
import sys
import time
import urllib.error
import urllib.request
from collections import OrderedDict
from dataclasses import dataclass, field
from urllib.parse import urlparse

from .parsing import SkipMessage, parse_mqtt_message

logger = logging.getLogger("meshtastic_bridge")

TRUE_VALUES = {"1", "true", "yes", "on"}


class ConfigError(ValueError):
    pass


def _env_bool(env, name, default):
    value = env.get(name)
    if value is None or value == "":
        return default
    return value.strip().lower() in TRUE_VALUES


@dataclass
class BridgeConfig:
    api_url: str
    api_token: str
    mqtt_host: str
    mqtt_port: int = 8883
    mqtt_username: str = ""
    mqtt_password: str = ""
    mqtt_tls: bool = True
    mqtt_ca_certs: str = ""
    mqtt_topics: list = field(default_factory=lambda: ["msh/#"])
    mqtt_client_id: str = "guestranch-meshtastic-bridge"
    allow_insecure_http: bool = False
    api_timeout_seconds: float = 10.0
    api_max_attempts: int = 3

    @classmethod
    def from_env(cls, env=None):
        env = os.environ if env is None else env
        missing = [name for name in ("BRIDGE_API_URL", "BRIDGE_API_TOKEN", "MQTT_HOST") if not env.get(name)]
        if missing:
            raise ConfigError(f"Missing required environment variables: {', '.join(missing)}")

        config = cls(
            api_url=env["BRIDGE_API_URL"].strip(),
            api_token=env["BRIDGE_API_TOKEN"].strip(),
            mqtt_host=env["MQTT_HOST"].strip(),
            mqtt_port=int(env.get("MQTT_PORT") or 8883),
            mqtt_username=env.get("MQTT_USERNAME", ""),
            mqtt_password=env.get("MQTT_PASSWORD", ""),
            mqtt_tls=_env_bool(env, "MQTT_TLS", True),
            mqtt_ca_certs=env.get("MQTT_CA_CERTS", ""),
            mqtt_topics=[t.strip() for t in (env.get("MQTT_TOPICS") or "msh/#").split(",") if t.strip()],
            mqtt_client_id=env.get("MQTT_CLIENT_ID") or "guestranch-meshtastic-bridge",
            allow_insecure_http=_env_bool(env, "BRIDGE_ALLOW_INSECURE_HTTP", False),
            api_timeout_seconds=float(env.get("BRIDGE_API_TIMEOUT_SECONDS") or 10),
            api_max_attempts=max(1, int(env.get("BRIDGE_API_MAX_ATTEMPTS") or 3)),
        )
        config.validate()
        return config

    def validate(self):
        scheme = urlparse(self.api_url).scheme.lower()
        if scheme not in ("https", "http"):
            raise ConfigError("BRIDGE_API_URL must be an http(s) URL.")
        if scheme == "http" and not self.allow_insecure_http:
            raise ConfigError(
                "BRIDGE_API_URL must use HTTPS. Set BRIDGE_ALLOW_INSECURE_HTTP=true only for local testing."
            )


class LocationApiClient:
    """Posts position reports to Django; 4xx responses are final, 5xx/network errors are retried."""

    def __init__(self, config, opener=None, sleep=time.sleep):
        self.config = config
        self.opener = opener or urllib.request.urlopen
        self.sleep = sleep

    def post(self, report):
        body = json.dumps(report.to_api_payload()).encode("utf-8")
        request = urllib.request.Request(
            self.config.api_url,
            data=body,
            method="POST",
            headers={
                "Authorization": f"Bearer {self.config.api_token}",
                "Content-Type": "application/json",
                "User-Agent": "guestranch-meshtastic-bridge/1",
            },
        )

        for attempt in range(1, self.config.api_max_attempts + 1):
            try:
                with self.opener(request, timeout=self.config.api_timeout_seconds) as response:
                    result = json.loads(response.read().decode("utf-8") or "{}")
                    status = result.get("status", "ok")
                    logger.info("API %s for %s (%s)", status, report.device_id, report.observed_at.isoformat())
                    return status
            except urllib.error.HTTPError as exc:
                if 400 <= exc.code < 500:
                    logger.warning("API rejected %s with HTTP %s: %s", report.device_id, exc.code, _error_text(exc))
                    return "rejected"
                logger.warning("API HTTP %s for %s (attempt %s)", exc.code, report.device_id, attempt)
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                logger.warning("API unreachable for %s (attempt %s): %s", report.device_id, attempt, exc)

            if attempt < self.config.api_max_attempts:
                self.sleep(min(2 ** attempt, 30))

        logger.error("Giving up on %s after %s attempts", report.device_id, self.config.api_max_attempts)
        return "failed"


def _error_text(exc):
    try:
        return exc.read().decode("utf-8")[:200]
    except Exception:
        return ""


class PositionForwarder:
    """Parses MQTT messages, de-duplicates gateway relays, and forwards new positions."""

    def __init__(self, api_client, dedupe_size=1024):
        self.api_client = api_client
        self.dedupe_size = dedupe_size
        self._seen_packets = OrderedDict()
        self._latest_observed = {}

    def handle(self, topic, payload_bytes):
        try:
            report = parse_mqtt_message(topic, payload_bytes)
        except SkipMessage as exc:
            logger.debug("Skipped %s: %s", topic, exc)
            return None

        if report.packet_id is not None:
            key = (report.device_id, report.packet_id)
            if key in self._seen_packets:
                logger.debug("Duplicate packet %s from %s", report.packet_id, report.device_id)
                return None
            self._seen_packets[key] = True
            if len(self._seen_packets) > self.dedupe_size:
                self._seen_packets.popitem(last=False)

        latest = self._latest_observed.get(report.device_id)
        if latest is not None and report.observed_at <= latest:
            logger.debug("Out-of-order position from %s ignored", report.device_id)
            return None

        status = self.api_client.post(report)
        if status in ("updated", "ignored", "ok"):
            self._latest_observed[report.device_id] = report.observed_at
        return status


def run(config):
    try:
        import paho.mqtt.client as mqtt
    except ImportError:
        raise SystemExit("paho-mqtt is required: pip install -r services/meshtastic_bridge/requirements.txt")

    forwarder = PositionForwarder(LocationApiClient(config))

    def on_connect(client, userdata, flags, reason_code, properties=None):
        if getattr(reason_code, "is_failure", False):
            logger.error("MQTT connection failed: %s", reason_code)
            return
        logger.info("Connected to MQTT %s:%s", config.mqtt_host, config.mqtt_port)
        for topic in config.mqtt_topics:
            client.subscribe(topic, qos=0)
            logger.info("Subscribed to %s", topic)

    def on_message(client, userdata, message):
        try:
            forwarder.handle(message.topic, message.payload)
        except Exception:
            logger.exception("Unexpected error handling message on %s", message.topic)

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=config.mqtt_client_id)
    if config.mqtt_username:
        client.username_pw_set(config.mqtt_username, config.mqtt_password)
    if config.mqtt_tls:
        client.tls_set(ca_certs=config.mqtt_ca_certs or None, cert_reqs=ssl.CERT_REQUIRED)
    client.on_connect = on_connect
    client.on_message = on_message
    client.reconnect_delay_set(min_delay=1, max_delay=60)

    client.connect(config.mqtt_host, config.mqtt_port, keepalive=60)
    client.loop_forever(retry_first_connection=True)


def main():
    logging.basicConfig(
        level=os.environ.get("BRIDGE_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        config = BridgeConfig.from_env()
    except (ConfigError, ValueError) as exc:
        logger.error("Configuration error: %s", exc)
        sys.exit(2)
    run(config)


if __name__ == "__main__":
    main()
