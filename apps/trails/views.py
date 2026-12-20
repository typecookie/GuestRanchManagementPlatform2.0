from django.contrib import messages
from django.conf import settings
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from apps.groups.decorators import module_permission_required
from apps.groups.utils import has_module_permission

from .forms import HomeAssistantConnectionForm, LocationReceiverForm, TrailForm
from .home_assistant import connection_settings, run_check
from .maps import map_config, map_settings, trail_feature_collection
from .models import HomeAssistantConnection, LocationReceiverSettings, Trail
from .receiver import (
    generate_token,
    hash_token,
    is_loopback_url,
    receiver_url,
    token_configured,
    token_source,
)
from .staff import PositionState, staff_feature_collection, staff_positions, tracking_settings


def staff_tracking_context(request, trails):
    """Staff positions are only computed and rendered for users with Staff Tracking access."""
    if not has_module_permission(request.user, "Staff Tracking", "read"):
        return {"show_staff": False}

    positions = staff_positions(trails)
    return {
        "show_staff": True,
        "staff_positions": positions,
        "staff_map_data": staff_feature_collection(positions),
        "staff_settings": tracking_settings(),
        "staff_legend": [
            (label, PositionState.COLORS[state])
            for state, label in PositionState.LABELS.items()
            if state != PositionState.NO_POSITION
        ],
    }


@module_permission_required("Staff Tracking", "read")
def home_assistant_check(request):
    context = run_check()
    location_api_url = receiver_url(request)
    receiver_settings = LocationReceiverSettings.load()
    context.update({
        "location_api_url": location_api_url,
        "location_api_configured": token_configured(),
        "location_api_source": token_source(),
        "location_api_token_hint": (
            receiver_settings.token_hint if receiver_settings and receiver_settings.token_hash else ""
        ),
        "location_api_loopback": is_loopback_url(location_api_url),
        "can_configure": has_module_permission(request.user, "Staff Tracking", "write"),
    })
    return render(request, "trails/home_assistant_check.html", context)


@module_permission_required("Staff Tracking", "write")
def home_assistant_settings(request):
    saved = HomeAssistantConnection.load()

    if request.method == "POST" and request.POST.get("action") == "remove":
        if saved is not None:
            saved.delete()
            messages.success(
                request,
                "Saved Home Assistant settings were removed. The server environment settings are used if present.",
            )
        return redirect("trails:home_assistant_settings")

    if request.method == "POST":
        form = HomeAssistantConnectionForm(request.POST, instance=saved)
        if form.is_valid():
            connection = form.save(commit=False)
            connection.updated_by = request.user
            connection.save()
            messages.success(request, "Home Assistant connection settings were saved. Running the connection check now.")
            return redirect("trails:home_assistant_check")
    else:
        initial = {}
        if saved is None:
            initial = {
                "url": getattr(settings, "TRAILS_HOME_ASSISTANT_URL", ""),
                "verify_ssl": getattr(settings, "TRAILS_HOME_ASSISTANT_VERIFY_SSL", True),
                "timeout_seconds": getattr(settings, "TRAILS_HOME_ASSISTANT_TIMEOUT_SECONDS", 5),
            }
        form = HomeAssistantConnectionForm(instance=saved, initial=initial)

    context = {
        "form": form,
        "saved": saved,
        "settings_source": connection_settings()["source"],
    }
    return render(request, "trails/home_assistant_settings.html", context)


@never_cache
@module_permission_required("Staff Tracking", "write")
def location_receiver_settings(request):
    saved = LocationReceiverSettings.load()

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "generate":
            saved = saved or LocationReceiverSettings()
            generated_token = generate_token()
            saved.token_hash = hash_token(generated_token)
            saved.token_hint = generated_token[-4:]
            saved.updated_by = request.user
            saved.save()
            form = LocationReceiverForm(initial={"public_base_url": saved.public_base_url})
            return render(request, "trails/location_receiver_settings.html", {
                "form": form,
                "saved": saved,
                "token_source": token_source(),
                "receiver_url": receiver_url(request),
                "location_api_loopback": is_loopback_url(receiver_url(request)),
                "generated_token": generated_token,
            })

        if action == "remove_token":
            if saved is not None:
                saved.token_hash = ""
                saved.token_hint = ""
                saved.updated_by = request.user
                saved.save()
            messages.success(request, "The web-configured receiver token was removed. The server environment token is used if set.")
            return redirect("trails:location_receiver_settings")

        if action == "save_url":
            form = LocationReceiverForm(request.POST)
            if form.is_valid():
                saved = saved or LocationReceiverSettings()
                saved.public_base_url = form.cleaned_data["public_base_url"]
                saved.updated_by = request.user
                saved.save()
                messages.success(request, "The public Django receiver URL was saved.")
                return redirect("trails:location_receiver_settings")
        else:
            form = LocationReceiverForm(initial={"public_base_url": saved.public_base_url if saved else ""})
    else:
        form = LocationReceiverForm(initial={"public_base_url": saved.public_base_url if saved else ""})

    return render(request, "trails/location_receiver_settings.html", {
        "form": form,
        "saved": saved,
        "token_source": token_source(),
        "receiver_url": receiver_url(request),
        "location_api_loopback": is_loopback_url(receiver_url(request)),
    })


@module_permission_required('Trails', 'read')
def trail_list(request):
    search_query = request.GET.get("q", "").strip()
    status_filter = request.GET.get("status", "").strip()

    trails = Trail.objects.all()

    if search_query:
        trails = trails.filter(
            Q(name__icontains=search_query)
            | Q(description__icontains=search_query)
            | Q(notes__icontains=search_query)
            | Q(status_note__icontains=search_query)
        )

    if status_filter:
        trails = trails.filter(status=status_filter)

    trails = list(trails)

    context = {
        "trails": trails,
        "search_query": search_query,
        "status_filter": status_filter,
        "total_trails": Trail.objects.count(),
        "open_trails": Trail.objects.filter(status=Trail.Status.OPEN).count(),
        "caution_trails": Trail.objects.filter(status=Trail.Status.CAUTION).count(),
        "closed_trails": Trail.objects.filter(status=Trail.Status.CLOSED).count(),
        "search_result_count": len(trails),
        "status_choices": Trail.Status.choices,
        "map": map_settings(),
        "map_config": map_config(),
        "map_data": trail_feature_collection(trails),
    }
    context.update(staff_tracking_context(request, trails))

    return render(request, "trails/trail_list.html", context)


@module_permission_required('Trails', 'read')
def trail_detail(request, pk):
    trail = get_object_or_404(Trail, pk=pk)

    context = {
        "trail": trail,
        "map": map_settings(),
        "map_config": map_config(),
        "map_data": trail_feature_collection([trail]),
    }
    context.update(staff_tracking_context(request, [trail]))

    return render(request, "trails/trail_detail.html", context)


@module_permission_required('Trails', 'write')
def trail_create(request):
    if request.method == "POST":
        form = TrailForm(request.POST, request.FILES)

        if form.is_valid():
            trail = form.save()
            messages.success(request, f"Trail {trail.name} was imported with {trail.point_count} points.")
            for warning in form.route_import.warnings:
                messages.warning(request, warning)
            return redirect("trails:trail_detail", pk=trail.pk)
    else:
        form = TrailForm()

    context = {
        "form": form,
        "form_title": "Import Trail",
        "form_subtitle": "Upload a GPX, KML, or GeoJSON export from Gaia GPS, AllTrails, or onX.",
        "submit_label": "Import Trail",
    }

    return render(request, "trails/trail_form.html", context)


@module_permission_required('Trails', 'write')
def trail_update(request, pk):
    trail = get_object_or_404(Trail, pk=pk)

    if request.method == "POST":
        form = TrailForm(request.POST, request.FILES, instance=trail)

        if form.is_valid():
            trail = form.save()
            if form.route_import:
                messages.success(request, f"Trail {trail.name} was updated with a new route.")
                for warning in form.route_import.warnings:
                    messages.warning(request, warning)
            else:
                messages.success(request, f"Trail {trail.name} was updated.")
            return redirect("trails:trail_detail", pk=trail.pk)
    else:
        form = TrailForm(instance=trail)

    context = {
        "trail": trail,
        "form": form,
        "form_title": f"Edit {trail.name}",
        "form_subtitle": "Update trail details and status, or replace the route file.",
        "submit_label": "Save Trail",
    }

    return render(request, "trails/trail_form.html", context)
