from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models


class Trail(models.Model):
    class Status(models.TextChoices):
        OPEN = "open", "Open"
        CAUTION = "caution", "Open with Caution"
        CLOSED = "closed", "Closed"

    class SourceFormat(models.TextChoices):
        GPX = "gpx", "GPX"
        GEOJSON = "geojson", "GeoJSON"
        KML = "kml", "KML"

    name = models.CharField(max_length=150)
    description = models.TextField(blank=True)

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.OPEN,
    )
    status_note = models.CharField(
        max_length=255,
        blank=True,
        help_text="Reason for a closure or caution, e.g. washed-out crossing, snow, wildlife.",
    )

    notes = models.TextField(blank=True)

    route = models.JSONField(
        help_text="Normalized GeoJSON LineString or MultiLineString geometry.",
    )
    source_filename = models.CharField(max_length=255, blank=True)
    source_format = models.CharField(
        max_length=20,
        choices=SourceFormat.choices,
        blank=True,
    )
    point_count = models.PositiveIntegerField(default=0)

    distance_m = models.FloatField(null=True, blank=True)
    elevation_gain_m = models.FloatField(null=True, blank=True)
    elevation_loss_m = models.FloatField(null=True, blank=True)
    min_elevation_m = models.FloatField(null=True, blank=True)
    max_elevation_m = models.FloatField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        indexes = [
            models.Index(fields=["name"]),
            models.Index(fields=["status"]),
        ]

    def __str__(self):
        return self.name

    @property
    def distance_km(self):
        if self.distance_m is None:
            return None
        return self.distance_m / 1000

    @property
    def distance_miles(self):
        if self.distance_m is None:
            return None
        return self.distance_m / 1609.344

    @property
    def has_elevation(self):
        return self.min_elevation_m is not None


class StaffTracker(models.Model):
    """A registered staff GPS device (e.g. a Meshtastic radio) allowed to report positions."""

    employee = models.ForeignKey(
        "employees.Employee",
        on_delete=models.CASCADE,
        related_name="staff_trackers",
    )
    device_id = models.CharField(
        max_length=64,
        unique=True,
        help_text=(
            "ID sent by the location source: the Home Assistant entity ID "
            "(e.g. device_tracker.grace_radio), a Meshtastic node ID from the MQTT bridge "
            "(e.g. !a1b2c3d4), or an HTCommander BSS sensor and callsign "
            "(e.g. bss|sensor.camper_uv_pro_last_bss_packet|grace)."
        ),
    )
    label = models.CharField(
        max_length=100,
        blank=True,
        help_text="Optional device label, e.g. 'Wrangler radio 2'.",
    )
    is_active = models.BooleanField(
        default=True,
        help_text="Inactive trackers are rejected by the location API.",
    )
    notes = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["employee__last_name", "employee__first_name", "device_id"]

    def save(self, *args, **kwargs):
        self.device_id = normalize_device_id(self.device_id)
        super().save(*args, **kwargs)

    def __str__(self):
        label = f" – {self.label}" if self.label else ""
        return f"{self.employee.full_name} ({self.device_id}){label}"


class LatestStaffLocation(models.Model):
    """The single most recent position for a tracker; no movement history is kept."""

    tracker = models.OneToOneField(
        StaffTracker,
        on_delete=models.CASCADE,
        related_name="latest_location",
    )
    latitude = models.FloatField()
    longitude = models.FloatField()
    altitude_m = models.FloatField(null=True, blank=True)
    accuracy_m = models.FloatField(
        null=True,
        blank=True,
        help_text="Estimated horizontal GPS accuracy in meters, when the device reports it.",
    )
    observed_at = models.DateTimeField(help_text="When the device took the GPS fix.")
    received_at = models.DateTimeField(auto_now=True, help_text="When Django last accepted an update.")

    class Meta:
        ordering = ["-observed_at"]

    def __str__(self):
        return f"{self.tracker}: {self.latitude:.5f}, {self.longitude:.5f} @ {self.observed_at:%Y-%m-%d %H:%M}"


class HomeAssistantConnection(models.Model):
    """Single-row Home Assistant API settings edited from the web interface.

    When a URL is saved here, these values replace the TRAILS_HOME_ASSISTANT_* environment settings.
    """

    SINGLETON_PK = 1

    url = models.CharField(
        max_length=255,
        blank=True,
        help_text="Home Assistant base URL, e.g. http://homeassistant.local:8123",
    )
    token = models.TextField(blank=True, help_text="Home Assistant long-lived access token.")
    verify_ssl = models.BooleanField(
        default=True,
        help_text="Verify the HTTPS certificate. Turn off only for a trusted LAN with a self-signed certificate.",
    )
    timeout_seconds = models.PositiveSmallIntegerField(
        default=5,
        validators=[MinValueValidator(1), MaxValueValidator(30)],
        help_text="How long to wait for Home Assistant to respond (1–30 seconds).",
    )
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )

    class Meta:
        verbose_name = "Home Assistant connection"

    def save(self, *args, **kwargs):
        self.pk = self.SINGLETON_PK
        super().save(*args, **kwargs)

    @classmethod
    def load(cls):
        return cls.objects.filter(pk=cls.SINGLETON_PK).first()

    def __str__(self):
        return self.url or "Home Assistant connection"


class LocationReceiverSettings(models.Model):
    """Single-row settings for the authenticated location endpoint."""

    SINGLETON_PK = 1

    token_hash = models.CharField(max_length=64, blank=True)
    token_hint = models.CharField(max_length=4, blank=True)
    public_base_url = models.CharField(
        max_length=255,
        blank=True,
        help_text="Public Django base URL that Home Assistant can reach, without a path.",
    )
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )

    class Meta:
        verbose_name = "Django location receiver settings"

    def save(self, *args, **kwargs):
        self.pk = self.SINGLETON_PK
        super().save(*args, **kwargs)

    @classmethod
    def load(cls):
        return cls.objects.filter(pk=cls.SINGLETON_PK).first()

    def __str__(self):
        return self.public_base_url or "Django location receiver"


def normalize_device_id(device_id):
    return (device_id or "").strip().lower()
