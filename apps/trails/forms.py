import os
from urllib.parse import urlsplit

from django import forms

from .home_assistant import HomeAssistantError, normalize_base_url
from .importers import RouteImportError, SUPPORTED_EXTENSIONS, import_route_file
from .models import HomeAssistantConnection, Trail


class TrailForm(forms.ModelForm):
    route_file = forms.FileField(
        required=False,
        help_text="GPX, KML, or GeoJSON export from Gaia GPS, AllTrails, onX, or similar apps.",
        widget=forms.ClearableFileInput(attrs={"accept": ",".join(SUPPORTED_EXTENSIONS)}),
    )

    class Meta:
        model = Trail
        fields = [
            "name",
            "status",
            "status_note",
            "description",
            "notes",
        ]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 4}),
            "notes": forms.Textarea(attrs={"rows": 4}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.route_import = None
        self.fields["name"].required = False
        self.fields["name"].help_text = "Leave blank to use the name stored in the route file."
        if not self.instance.pk:
            self.fields["route_file"].required = True
        else:
            self.fields["route_file"].help_text = "Upload a new file only to replace the current route."

    def clean_route_file(self):
        route_file = self.cleaned_data.get("route_file")
        if not route_file:
            return route_file
        try:
            self.route_import = import_route_file(route_file)
        except RouteImportError as exc:
            raise forms.ValidationError(str(exc))
        return route_file

    def clean(self):
        cleaned_data = super().clean()
        name = (cleaned_data.get("name") or "").strip()
        if not name and self.route_import:
            name = self.route_import.suggested_name
            if not name:
                route_file = cleaned_data.get("route_file")
                name = os.path.splitext(os.path.basename(route_file.name))[0][:150]
        if not name and self.instance.pk:
            name = self.instance.name
        if not name and not self.has_error("route_file"):
            self.add_error("name", "Enter a trail name.")
        cleaned_data["name"] = name
        return cleaned_data

    def save(self, commit=True):
        trail = super().save(commit=False)
        result = self.route_import
        if result:
            trail.route = result.geometry
            trail.source_filename = os.path.basename(self.cleaned_data["route_file"].name)[:255]
            trail.source_format = result.source_format
            trail.point_count = result.point_count
            trail.distance_m = result.distance_m
            trail.elevation_gain_m = result.elevation_gain_m
            trail.elevation_loss_m = result.elevation_loss_m
            trail.min_elevation_m = result.min_elevation_m
            trail.max_elevation_m = result.max_elevation_m
        if commit:
            trail.save()
        return trail


class HomeAssistantConnectionForm(forms.ModelForm):
    """Edits the saved Home Assistant connection; the stored token is never sent back to the browser."""

    url = forms.CharField(
        label="Home Assistant URL",
        max_length=255,
        help_text="Base URL that the Django server can reach, e.g. http://192.168.1.10:8123",
        widget=forms.TextInput(attrs={"placeholder": "http://homeassistant.local:8123", "autocomplete": "off"}),
    )
    token = forms.CharField(
        label="Long-lived access token",
        required=False,
        strip=True,
        widget=forms.PasswordInput(render_value=False, attrs={"autocomplete": "new-password"}),
    )

    class Meta:
        model = HomeAssistantConnection
        fields = ["url", "verify_ssl", "timeout_seconds"]
        labels = {
            "verify_ssl": "Verify SSL certificate",
            "timeout_seconds": "Timeout (seconds)",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.has_saved_token = bool(self.instance.pk and self.instance.token)
        self.saved_url = self.instance.url if self.instance.pk else ""
        self.fields["timeout_seconds"].widget.attrs.update({"min": 1, "max": 30})
        if self.has_saved_token:
            self.fields["token"].help_text = (
                "A token is saved. Leave blank to keep it, or paste a new one to replace it. "
                "Re-enter it whenever you change the URL."
            )
        else:
            self.fields["token"].help_text = (
                "Create one in Home Assistant under your profile → Security → Long-lived access tokens."
            )

    def clean_url(self):
        try:
            return normalize_base_url(self.cleaned_data.get("url"))
        except HomeAssistantError as exc:
            raise forms.ValidationError(str(exc))

    def clean_token(self):
        token = self.cleaned_data.get("token") or ""
        if token.lower().startswith("bearer "):
            token = token[7:].strip()
        if any(character.isspace() for character in token):
            raise forms.ValidationError("The token cannot contain spaces or line breaks.")
        return token

    def clean(self):
        cleaned_data = super().clean()
        url = cleaned_data.get("url")
        token = cleaned_data.get("token")
        if url and not token:
            if not self.has_saved_token:
                self.add_error("token", "Enter the Home Assistant long-lived access token.")
            elif url != self.saved_url:
                # Never send a saved token to a different host without the user re-entering it.
                self.add_error("token", "Re-enter the token when changing the Home Assistant URL.")
        return cleaned_data

    def save(self, commit=True):
        connection = super().save(commit=False)
        if self.cleaned_data.get("token"):
            connection.token = self.cleaned_data["token"]
        if commit:
            connection.save()
        return connection


class LocationReceiverForm(forms.Form):
    public_base_url = forms.CharField(
        label="Public Django base URL",
        required=False,
        max_length=255,
        help_text="The address Home Assistant can reach, e.g. https://ranch.example.com or http://192.168.1.25:8000.",
        widget=forms.TextInput(attrs={"placeholder": "https://ranch.example.com", "autocomplete": "url"}),
    )

    def clean_public_base_url(self):
        value = (self.cleaned_data.get("public_base_url") or "").strip()
        if not value:
            return ""
        try:
            base_url = normalize_base_url(value, example="https://ranch.example.com")
        except HomeAssistantError as exc:
            raise forms.ValidationError(str(exc))
        if urlsplit(base_url).path:
            raise forms.ValidationError("Enter only the base URL, without a path such as /trails/api/locations/.")
        return base_url
