(() => {
  const liveMaps = new Map();
  const pendingLocations = new Map();
  const initializingMaps = new WeakSet();
  const routeRefreshInterval = 60000;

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

  function customerDeliveryCard(deliveryId) {
    return Array.from(
      document.querySelectorAll("[data-customer-delivery-id]"),
    ).find((card) => card.dataset.customerDeliveryId === deliveryId);
  }

  function updateDeliveryStatus(payload) {
    if (!payload || !Number.isInteger(Number(payload.delivery_id))) return;
    const deliveryId = String(payload.delivery_id);
    const card = customerDeliveryCard(deliveryId);
    if (!card) return;

    const status = payload.status;
    const statusLabels = {
      scheduled: payload.accepted ? "Received" : "Preparing",
      out_for_delivery: "On the way",
      delivered: "Delivered",
      cancelled: "Cancelled",
    };
    const statusElement = card.querySelector("[data-customer-delivery-status]");
    if (statusElement && statusLabels[status]) {
      statusElement.textContent = statusLabels[status];
      ["scheduled", "out-for-delivery", "delivered", "cancelled"].forEach(
        (name) => statusElement.classList.remove(`is-${name}`),
      );
      statusElement.classList.add(`is-${status.replace(/_/g, "-")}`);
    }

    const received = card.querySelector(
      '[data-customer-delivery-step="received"]',
    );
    const onTheWay = card.querySelector(
      '[data-customer-delivery-step="on-the-way"]',
    );
    const delivered = card.querySelector(
      '[data-customer-delivery-step="delivered"]',
    );
    received?.classList.toggle(
      "is-complete",
      Boolean(payload.accepted) || status === "out_for_delivery" || status === "delivered",
    );
    received?.classList.toggle(
      "is-current",
      status === "scheduled" && !payload.accepted,
    );
    onTheWay?.classList.toggle("is-complete", status === "delivered");
    onTheWay?.classList.toggle("is-current", status === "out_for_delivery");
    delivered?.classList.toggle("is-complete", status === "delivered");

    const routeMap = card.querySelector("[data-customer-route-map]");
    const routeSummary = card.querySelector("[data-customer-route-summary]");
    if (routeMap && routeSummary) {
      const active = status === "out_for_delivery";
      routeMap.hidden = !active;
      routeSummary.hidden = !active;
      if (active && !liveMaps.has(deliveryId)) renderMap(routeMap);
      if (!active) {
        liveMaps.get(deliveryId)?.map.remove();
        liveMaps.delete(deliveryId);
        pendingLocations.delete(deliveryId);
      }
    }
    const driverStatus = card.querySelector("footer small");
    if (driverStatus && statusLabels[status]) {
      driverStatus.textContent =
        status === "out_for_delivery" ? "Live route in progress" : statusLabels[status];
    }
  }

  function fitRoute(map, provider, geometry, driverLocation) {
    if (provider === "mapbox") {
      const bounds = new window.mapboxgl.LngLatBounds();
      geometry.forEach(([latitude, longitude]) =>
        bounds.extend([longitude, latitude]),
      );
      if (driverLocation) {
        bounds.extend([
          driverLocation.longitude,
          driverLocation.latitude,
        ]);
      }
      map.fitBounds(bounds, { padding: 24, maxZoom: 15, duration: 650 });
      return;
    }
    const bounds = window.L.latLngBounds(geometry);
    if (driverLocation) {
      bounds.extend([
        driverLocation.latitude,
        driverLocation.longitude,
      ]);
    }
    map.fitBounds(bounds, { padding: [18, 18], maxZoom: 15 });
  }

  async function renderMap(mapElement) {
    const deliveryId = String(mapElement.dataset.deliveryId);
    if (
      mapElement.hidden ||
      liveMaps.has(deliveryId) ||
      initializingMaps.has(mapElement)
    ) {
      return;
    }
    initializingMaps.add(mapElement);
    try {
      const response = await fetch(mapElement.dataset.routeUrl, {
        headers: { Accept: "application/json" },
      });
      if (!response.ok) throw new Error("Live route is unavailable.");
      const plan = await response.json();
      if (mapElement.hidden) return;
      const provider =
        mapElement.dataset.mapboxToken && window.mapboxgl
          ? "mapbox"
          : "leaflet";
      let map;
      const tracking = {
        map: null,
        provider,
        marker: null,
        mapLoaded: false,
        geometry: plan.route.geometry,
        driverLocation: plan.driver_location,
        routeLine: null,
        routeSource: null,
        routeSummary: mapElement.parentElement.querySelector(
          "[data-customer-route-summary]",
        ),
        routeRefreshAt: Date.now(),
        routeRefreshInProgress: false,
      };

      function updateDriverMarker(location) {
        tracking.driverLocation = location;
        if (!tracking.mapLoaded) return;
        if (provider === "mapbox") {
          if (!tracking.marker) {
            const driverElement = document.createElement("span");
            driverElement.className = "bc-customer-driver-marker";
            tracking.marker = new window.mapboxgl.Marker({
              element: driverElement,
              anchor: "center",
            }).addTo(map);
          }
          tracking.marker.setLngLat([location.longitude, location.latitude]);
        } else if (!tracking.marker) {
          tracking.marker = window.L.circleMarker(
            [location.latitude, location.longitude],
            {
              radius: 8,
              color: "#ffffff",
              weight: 3,
              fillColor: "#22c55e",
              fillOpacity: 1,
            },
          ).addTo(map);
        } else {
          tracking.marker.setLatLng([location.latitude, location.longitude]);
        }
      }
      tracking.updateDriverMarker = updateDriverMarker;
      tracking.refreshRoute = async (force = false) => {
        const now = Date.now();
        if (
          !tracking.mapLoaded ||
          tracking.routeRefreshInProgress ||
          (!force && now - tracking.routeRefreshAt < routeRefreshInterval)
        ) {
          return;
        }
        tracking.routeRefreshInProgress = true;
        tracking.routeRefreshAt = now;
        try {
          const response = await fetch(mapElement.dataset.routeUrl, {
            headers: { Accept: "application/json" },
          });
          if (!response.ok) throw new Error("Route estimate refresh failed.");
          const updatedPlan = await response.json();
          if (mapElement.hidden) return;

          tracking.geometry = updatedPlan.route.geometry;
          if (provider === "mapbox" && tracking.routeSource) {
            tracking.routeSource.setData({
              type: "Feature",
              geometry: {
                type: "LineString",
                coordinates: tracking.geometry.map(
                  ([latitude, longitude]) => [longitude, latitude],
                ),
              },
            });
          } else if (tracking.routeLine) {
            tracking.routeLine.setLatLngs(tracking.geometry);
          }
          if (updatedPlan.driver_location) {
            updateDriverMarker(updatedPlan.driver_location);
          }
          fitRoute(
            map,
            provider,
            tracking.geometry,
            updatedPlan.driver_location,
          );
          if (tracking.routeSummary) {
            const values = tracking.routeSummary.querySelectorAll("strong");
            if (values[0]) {
              values[0].textContent = formatDistance(
                updatedPlan.route.distance_meters,
              );
            }
            if (values[1]) {
              values[1].textContent = formatDuration(
                updatedPlan.route.duration_seconds,
              );
            }
          }
          const liveStatus = mapElement.parentElement.querySelector(
            "[data-customer-route-live-status]",
          );
          if (liveStatus) liveStatus.textContent = "Route estimate refreshed";
        } catch (error) {
          const liveStatus = mapElement.parentElement.querySelector(
            "[data-customer-route-live-status]",
          );
          if (liveStatus) {
            liveStatus.textContent =
              "Driver location is live; route estimate could not be refreshed";
          }
          console.error(error);
        } finally {
          tracking.routeRefreshInProgress = false;
        }
      };

      if (provider === "mapbox") {
        window.mapboxgl.accessToken = mapElement.dataset.mapboxToken;
        map = new window.mapboxgl.Map({
          container: mapElement,
          style: "mapbox://styles/mapbox/streets-v12",
          center: [plan.origin.longitude, plan.origin.latitude],
          zoom: 13,
          attributionControl: true,
          interactive: false,
        });
        map.on("load", () => {
          map.addSource("customer-route", {
            type: "geojson",
            data: {
              type: "Feature",
              geometry: {
                type: "LineString",
                coordinates: plan.route.geometry.map(
                  ([latitude, longitude]) => [longitude, latitude],
                ),
              },
            },
          });
          map.addLayer({
            id: "customer-route",
            type: "line",
            source: "customer-route",
            layout: { "line-cap": "round", "line-join": "round" },
            paint: {
              "line-color": "#c2410c",
              "line-width": 5,
              "line-opacity": 0.85,
            },
          });
          tracking.routeSource = map.getSource("customer-route");
          const destination = plan.stops[0];
          const destinationElement = document.createElement("span");
          destinationElement.className = "bc-customer-route-marker";
          new window.mapboxgl.Marker({
            element: destinationElement,
            anchor: "center",
          })
            .setLngLat([destination.longitude, destination.latitude])
            .addTo(map);
          tracking.mapLoaded = true;
          if (tracking.driverLocation) updateDriverMarker(tracking.driverLocation);
          fitRoute(map, provider, plan.route.geometry, tracking.driverLocation);
        });
      } else if (window.L) {
        map = window.L.map(mapElement, {
          zoomControl: false,
          attributionControl: true,
          dragging: false,
          scrollWheelZoom: false,
          doubleClickZoom: false,
        });
        window.L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
          maxZoom: 19,
          attribution: "&copy; OpenStreetMap contributors",
        }).addTo(map);
        tracking.routeLine = window.L.polyline(plan.route.geometry, {
          color: "#c2410c",
          weight: 5,
          opacity: 0.85,
        }).addTo(map);
        const destination = plan.stops[0];
        window.L.marker([destination.latitude, destination.longitude], {
          icon: window.L.divIcon({
            className: "bc-customer-route-marker",
            html: "<i></i>",
            iconSize: [22, 22],
            iconAnchor: [11, 11],
          }),
        }).addTo(map);
        tracking.mapLoaded = true;
        if (tracking.driverLocation) updateDriverMarker(tracking.driverLocation);
        fitRoute(map, provider, plan.route.geometry, plan.driver_location);
      } else {
        throw new Error("Map is unavailable.");
      }

      tracking.map = map;
      liveMaps.set(String(mapElement.dataset.deliveryId), tracking);
      const pendingLocation = pendingLocations.get(
        String(mapElement.dataset.deliveryId),
      );
      if (pendingLocation) {
        tracking.updateDriverMarker(pendingLocation);
        pendingLocations.delete(String(mapElement.dataset.deliveryId));
        tracking.refreshRoute(true);
      }
      mapElement.querySelector("span")?.remove();
      const summary = mapElement.parentElement.querySelector(
        "[data-customer-route-summary]",
      );
      if (summary) {
        const values = summary.querySelectorAll("strong");
        if (values[0]) {
          values[0].textContent = formatDistance(plan.route.distance_meters);
        }
        if (values[1]) {
          values[1].textContent = formatDuration(plan.route.duration_seconds);
        }
      }
      const liveStatus = mapElement.parentElement.querySelector(
        "[data-customer-route-live-status]",
      );
      if (liveStatus && plan.driver_location) {
        const updatedAt = new Date(plan.driver_location.updated_at);
        liveStatus.textContent = Number.isNaN(updatedAt.getTime())
          ? "Last driver location received"
          : `Last location received ${updatedAt.toLocaleTimeString([], {
              hour: "2-digit",
              minute: "2-digit",
            })}`;
      }
    } catch (error) {
      mapElement.textContent = error.message;
    } finally {
      initializingMaps.delete(mapElement);
    }
  }

  const socket =
    window.customerLiveSocket ||
    (typeof window.io === "function" ? window.io("/customer") : null);
  if (socket) {
    socket.on("delivery_status", updateDeliveryStatus);
    socket.on("connect_error", () => {
      document.querySelectorAll("[data-customer-route-map]").forEach((mapElement) => {
        const liveStatus = mapElement.parentElement.querySelector(
          "[data-customer-route-live-status]",
        );
        if (liveStatus) {
          liveStatus.textContent =
            "Live location unavailable; refresh to get the latest position";
        }
      });
    });
    socket.on("delivery_location", (payload) => {
      if (!payload || !Number.isInteger(Number(payload.delivery_id))) return;

      const latitude = Number(payload.latitude);
      const longitude = Number(payload.longitude);
      if (
        !Number.isFinite(latitude) ||
        !Number.isFinite(longitude) ||
        latitude < -90 ||
        latitude > 90 ||
        longitude < -180 ||
        longitude > 180
      ) {
        return;
      }

      const location = { latitude, longitude };
      const deliveryId = String(payload.delivery_id);
      const tracking = liveMaps.get(deliveryId);
      if (tracking) {
        tracking.updateDriverMarker(location);
        tracking.refreshRoute();
      }
      else pendingLocations.set(deliveryId, location);

      const mapElement = Array.from(maps).find(
        (element) => element.dataset.deliveryId === deliveryId,
      );
      const liveStatus = mapElement?.parentElement.querySelector(
        "[data-customer-route-live-status]",
      );
      if (liveStatus) {
        const updatedAt = new Date(payload.updated_at);
        liveStatus.textContent = Number.isNaN(updatedAt.getTime())
          ? "Driver location updated"
          : `Driver location updated ${updatedAt.toLocaleTimeString([], {
              hour: "2-digit",
              minute: "2-digit",
            })}`;
      }
    });
  }

  function initializeMaps(root = document) {
    root.querySelectorAll("[data-customer-route-map]").forEach((mapElement) => {
      if (!mapElement.hidden) renderMap(mapElement);
    });
  }

  initializeMaps();
  document.addEventListener("customer:content-updated", () => {
    initializeMaps(document.querySelector("#customer-deliveries") || document);
  });
})();
