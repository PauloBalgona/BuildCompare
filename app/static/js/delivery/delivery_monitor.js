(() => {
  const mapElement = document.querySelector("[data-delivery-monitor-map]");
  if (!mapElement) return;

  const data = mapElement.dataset;
  const deliveryId = Number(data.deliveryId);
  const provider =
    data.mapboxToken && window.mapboxgl ? "mapbox" : "leaflet";
  let map;
  let driverMarker;
  let routeLine;
  let routeGeometry = [];
  let lastLocationUpdatedAt = 0;

  function formatDistance(meters) {
    return meters >= 1000
      ? `${(meters / 1000).toFixed(1)} km`
      : `${Math.max(1, Math.round(meters))} m`;
  }

  function formatDuration(seconds) {
    const minutes = Math.max(1, Math.round(seconds / 60));
    if (minutes >= 60) {
      const hours = Math.floor(minutes / 60);
      const remaining = minutes % 60;
      return `${hours} hr ${remaining} min`;
    }
    return `${minutes} min`;
  }

  function initializeMap(plan) {
    const origin = plan.origin;
    if (provider === "mapbox") {
      window.mapboxgl.accessToken = data.mapboxToken;
      map = new window.mapboxgl.Map({
        container: mapElement,
        style: "mapbox://styles/mapbox/streets-v12",
        center: [origin.longitude, origin.latitude],
        zoom: 13,
        attributionControl: true,
      });
      map.addControl(
        new window.mapboxgl.NavigationControl({ visualizePitch: true }),
        "bottom-right",
      );
      map.on("load", () => renderPlan(plan));
    } else if (window.L) {
      map = window.L.map(mapElement, {
        zoomControl: false,
        attributionControl: true,
      }).setView([origin.latitude, origin.longitude], 13);
      window.L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
        maxZoom: 19,
        attribution: "&copy; OpenStreetMap contributors",
      }).addTo(map);
      window.L.control.zoom({ position: "bottomright" }).addTo(map);
      renderPlan(plan);
    } else {
      mapElement.textContent = "Map is unavailable.";
    }
  }

  function addStopMarkers(plan) {
    plan.stops.forEach((stop, index) => {
      if (provider === "mapbox") {
        const element = document.createElement("span");
        element.className = "owner-delivery-monitor-marker";
        element.textContent = String(index + 1);
        new window.mapboxgl.Marker({ element, anchor: "center" })
          .setLngLat([stop.longitude, stop.latitude])
          .setPopup(
            new window.mapboxgl.Popup().setText(
              `${stop.order_id} · ${stop.customer_name}`,
            ),
          )
          .addTo(map);
      } else {
        window.L.marker([stop.latitude, stop.longitude], {
          icon: window.L.divIcon({
            className: "owner-delivery-monitor-marker",
            html: `<span>${index + 1}</span>`,
            iconSize: [22, 22],
            iconAnchor: [11, 11],
          }),
        })
          .bindTooltip(`${stop.order_id} · ${stop.customer_name}`)
          .addTo(map);
      }
    });
  }

  function updateDriver(location) {
    if (!location || !map) return;
    lastLocationUpdatedAt = Date.parse(location.updated_at) || Date.now();
    if (provider === "mapbox") {
      if (!driverMarker) {
        const element = document.createElement("span");
        element.className = "owner-delivery-monitor-marker is-driver";
        driverMarker = new window.mapboxgl.Marker({
          element,
          anchor: "center",
        })
          .setLngLat([location.longitude, location.latitude])
          .addTo(map);
      } else {
        driverMarker.setLngLat([location.longitude, location.latitude]);
      }
    } else if (!driverMarker) {
      driverMarker = window.L.circleMarker(
        [location.latitude, location.longitude],
        {
          radius: 8,
          color: "#ffffff",
          weight: 3,
          fillColor: "#5140ee",
          fillOpacity: 1,
        },
      ).addTo(map);
    } else {
      driverMarker.setLatLng([location.latitude, location.longitude]);
    }

    const summary = document.querySelector("[data-monitor-summary]");
    if (summary) {
      const values = summary.querySelectorAll("strong");
      if (values[2]) {
        values[2].textContent =
          Date.now() - lastLocationUpdatedAt <= 2 * 60 * 1000 ? "Live" : "Stale";
      }
    }
  }

  function refreshLocationFreshness() {
    if (!lastLocationUpdatedAt) return;
    if (Date.now() - lastLocationUpdatedAt > 2 * 60 * 1000) {
      const summary = document.querySelector("[data-monitor-summary]");
      const values = summary?.querySelectorAll("strong");
      if (values?.[2]) values[2].textContent = "Stale";
    }
  }

  function fitRoute(plan) {
    if (provider === "mapbox") {
      const bounds = new window.mapboxgl.LngLatBounds();
      routeGeometry.forEach(([latitude, longitude]) =>
        bounds.extend([longitude, latitude]),
      );
      if (plan.driver_location) {
        bounds.extend([
          plan.driver_location.longitude,
          plan.driver_location.latitude,
        ]);
      }
      map.fitBounds(bounds, { padding: 28, maxZoom: 16, duration: 650 });
      return;
    }
    const bounds = window.L.latLngBounds(routeGeometry);
    if (plan.driver_location) {
      bounds.extend([
        plan.driver_location.latitude,
        plan.driver_location.longitude,
      ]);
    }
    map.fitBounds(bounds, { padding: [18, 18], maxZoom: 16 });
  }

  function renderPlan(plan) {
    routeGeometry = plan.route.geometry;
    if (provider === "mapbox") {
      map.addSource("monitor-route", {
        type: "geojson",
        data: {
          type: "Feature",
          geometry: {
            type: "LineString",
            coordinates: routeGeometry.map(([latitude, longitude]) => [
              longitude,
              latitude,
            ]),
          },
        },
      });
      map.addLayer({
        id: "monitor-route",
        type: "line",
        source: "monitor-route",
        layout: { "line-cap": "round", "line-join": "round" },
        paint: {
          "line-color": "#5140ee",
          "line-width": 6,
          "line-opacity": 0.85,
        },
      });
    } else {
      routeLine = window.L.polyline(routeGeometry, {
        color: "#5140ee",
        weight: 6,
        opacity: 0.85,
      }).addTo(map);
    }

    addStopMarkers(plan);
    updateDriver(plan.driver_location);
    fitRoute(plan);
    mapElement.querySelector("span")?.remove();

    const summary = document.querySelector("[data-monitor-summary]");
    if (summary) {
      const values = summary.querySelectorAll("strong");
      if (values[0]) {
        values[0].textContent =
          plan.route.distance_meters >= 1000
            ? `${(plan.route.distance_meters / 1000).toFixed(1)} km`
            : `${plan.route.distance_meters} m`;
      }
      if (values[1]) {
        const minutes = Math.max(
          1,
          Math.round(plan.route.duration_seconds / 60),
        );
        values[1].textContent = `${minutes} min`;
      }
    }
  }

  async function loadPlan() {
    try {
      const response = await fetch(data.routeUrl, {
        headers: { Accept: "application/json" },
      });
      if (!response.ok) throw new Error("Live tracking is unavailable.");
      const plan = await response.json();
      initializeMap(plan);
    } catch (error) {
      mapElement.textContent = error.message;
    }
  }

  document.addEventListener("buildcompare:delivery-location", (event) => {
    const payload = event.detail;
    if (payload.delivery_id !== deliveryId) return;
    updateDriver(payload);
  });

  window.setInterval(refreshLocationFreshness, 15000);
  loadPlan();
})();
