(function () {
    "use strict";

    var DEFAULT_CENTER = [-106.96, 44.34];

    function readJson(id) {
        var element = id ? document.getElementById(id) : null;
        if (!element) {
            return null;
        }
        try {
            return JSON.parse(element.textContent);
        } catch (error) {
            return null;
        }
    }

    function showFallback(container, message) {
        container.classList.add("trail-map-unavailable");
        container.textContent = message;
    }

    function buildPopup(properties) {
        var wrapper = document.createElement("div");
        wrapper.className = "trail-map-popup";

        var title = document.createElement("strong");
        if (properties.url) {
            var link = document.createElement("a");
            link.href = properties.url;
            link.textContent = properties.name;
            title.appendChild(link);
        } else {
            title.textContent = properties.name;
        }
        wrapper.appendChild(title);

        var status = document.createElement("div");
        status.textContent = properties.statusLabel || "";
        wrapper.appendChild(status);

        if (properties.statusNote) {
            var note = document.createElement("div");
            note.className = "trail-map-popup-note";
            note.textContent = properties.statusNote;
            wrapper.appendChild(note);
        }

        if (properties.distanceMiles !== null && properties.distanceMiles !== undefined) {
            var distance = document.createElement("div");
            distance.textContent = properties.distanceMiles + " mi";
            wrapper.appendChild(distance);
        }

        return wrapper;
    }

    function formatAge(seconds) {
        if (seconds === null || seconds === undefined) {
            return "";
        }
        if (seconds < 60) {
            return seconds + " s ago";
        }
        if (seconds < 3600) {
            return Math.round(seconds / 60) + " min ago";
        }
        if (seconds < 86400) {
            return Math.round(seconds / 3600) + " h ago";
        }
        return Math.round(seconds / 86400) + " d ago";
    }

    function addLine(wrapper, text, className) {
        var line = document.createElement("div");
        if (className) {
            line.className = className;
        }
        line.textContent = text;
        wrapper.appendChild(line);
    }

    function buildStaffPopup(properties) {
        var wrapper = document.createElement("div");
        wrapper.className = "trail-map-popup";

        var title = document.createElement("strong");
        title.textContent = properties.name;
        wrapper.appendChild(title);

        addLine(wrapper, properties.deviceId + (properties.label ? " · " + properties.label : ""), "trail-map-popup-note");
        addLine(wrapper, properties.stateLabel || "");
        addLine(wrapper, "Last seen " + formatAge(properties.ageSeconds));
        if (properties.accuracyM !== null && properties.accuracyM !== undefined) {
            addLine(wrapper, "GPS accuracy ±" + Math.round(properties.accuracyM) + " m");
        }
        if (properties.distanceM !== null && properties.distanceM !== undefined) {
            addLine(
                wrapper,
                Math.round(properties.distanceM) + " m from " + (properties.trailName || "trail")
            );
        }
        return wrapper;
    }

    function addStaffLayer(map, staff, colors) {
        map.addSource("staff", { type: "geojson", data: staff });

        map.addLayer({
            id: "staff-points",
            type: "circle",
            source: "staff",
            paint: {
                "circle-radius": 8,
                "circle-color": [
                    "match", ["get", "state"],
                    "on_trail", colors.on_trail || "#2f855a",
                    "near_boundary", colors.near_boundary || "#d69e2e",
                    "off_trail", colors.off_trail || "#c53030",
                    "stale", colors.stale || "#718096",
                    "low_accuracy", colors.low_accuracy || "#805ad5",
                    "#a0aec0"
                ],
                "circle-opacity": ["match", ["get", "state"], "stale", 0.55, 1],
                "circle-stroke-width": 2,
                "circle-stroke-color": "#ffffff"
            }
        });

        map.on("click", "staff-points", function (event) {
            var feature = event.features && event.features[0];
            if (!feature) {
                return;
            }
            new window.maplibregl.Popup({ closeButton: true })
                .setLngLat(feature.geometry.coordinates)
                .setDOMContent(buildStaffPopup(feature.properties))
                .addTo(map);
        });
        map.on("mouseenter", "staff-points", function () {
            map.getCanvas().style.cursor = "pointer";
        });
        map.on("mouseleave", "staff-points", function () {
            map.getCanvas().style.cursor = "";
        });
    }

    function initTrailMap(container) {
        var config = readJson(container.dataset.configId);
        var data = readJson(container.dataset.dataId);
        var staff = readJson(container.dataset.staffId);

        if (!config || !data) {
            showFallback(container, "Map data is unavailable.");
            return;
        }
        if (!window.maplibregl) {
            showFallback(container, "The map could not be loaded. Check the internet connection.");
            return;
        }

        var colors = config.statusColors || {};
        var map = new window.maplibregl.Map({
            container: container,
            style: config.styleUrl,
            center: DEFAULT_CENTER,
            zoom: 10
        });

        map.addControl(new window.maplibregl.NavigationControl(), "top-right");
        map.addControl(new window.maplibregl.FullscreenControl(), "top-right");
        map.addControl(new window.maplibregl.ScaleControl({ unit: "imperial" }), "bottom-left");

        map.on("load", function () {
            map.addSource("trails", { type: "geojson", data: data });

            map.addLayer({
                id: "trails-casing",
                type: "line",
                source: "trails",
                layout: { "line-join": "round", "line-cap": "round" },
                paint: { "line-color": "#ffffff", "line-width": 7, "line-opacity": 0.85 }
            });

            map.addLayer({
                id: "trails-line",
                type: "line",
                source: "trails",
                layout: { "line-join": "round", "line-cap": "round" },
                paint: {
                    "line-color": [
                        "match", ["get", "status"],
                        "open", colors.open || "#2f855a",
                        "caution", colors.caution || "#d69e2e",
                        "closed", colors.closed || "#c53030",
                        "#2b6cb0"
                    ],
                    "line-width": 4
                }
            });

            map.on("click", "trails-line", function (event) {
                var feature = event.features && event.features[0];
                if (!feature) {
                    return;
                }
                new window.maplibregl.Popup({ closeButton: true })
                    .setLngLat(event.lngLat)
                    .setDOMContent(buildPopup(feature.properties))
                    .addTo(map);
            });

            map.on("mouseenter", "trails-line", function () {
                map.getCanvas().style.cursor = "pointer";
            });
            map.on("mouseleave", "trails-line", function () {
                map.getCanvas().style.cursor = "";
            });

            if (staff && staff.features && staff.features.length) {
                addStaffLayer(map, staff, config.staffColors || {});
            }

            if (data.bbox) {
                map.fitBounds(
                    [[data.bbox[0], data.bbox[1]], [data.bbox[2], data.bbox[3]]],
                    { padding: 40, maxZoom: 15, duration: 0 }
                );
            }
        });
    }

    document.addEventListener("DOMContentLoaded", function () {
        var containers = document.querySelectorAll("[data-trail-map]");
        for (var i = 0; i < containers.length; i++) {
            initTrailMap(containers[i]);
        }
    });
})();
