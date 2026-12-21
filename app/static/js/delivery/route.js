(() => {
  const mapElement = document.querySelector("[data-delivery-map]");
  if (!mapElement) return;

  const data = mapElement.dataset;
  const statusElement = document.querySelector("[data-gps-status]");
  const statusText = statusElement?.querySelector("span");
  const gpsStepStatus = document.querySelector("[data-gps-step-status]");
  const locationText = document.querySelector("[data-gps-location]");
  const updatedText = document.querySelector("[data-gps-updated]");
  const toggleButton = document.querySelector("[data-gps-toggle]");
  const centerButton = document.querySelector("[data-map-center]");
  const voiceButton = document.querySelector("[data-voice-toggle]");
  const routeSummary = document.querySelector("[data-route-summary]");
  const routeStops = document.querySelector("[data-route-stops]");
  const routeInstructions = document.querySelector("[data-route-instructions]");
  const currentInstruction = document.querySelector("[data-current-instruction]");
  const nextInstruction = document.querySelector("[data-next-instruction]");
  const remainingDistance = document.querySelector("[data-remaining-distance]");
  const estimatedArrival = document.querySelector("[data-estimated-arrival]");
  const nextManeuverDistance = document.querySelector(
    "[data-next-maneuver-distance]",
  );
  const arrivalBanner = document.querySelector("[data-arrival-banner]");
  const gpsNotice = document.querySelector("[data-gps-notice]");
  const deliveryId = Number(data.deliveryId);
  const readCoordinate = (value) => {
    if (!value) return null;
    const coordinate = Number(value);
    return Number.isFinite(coordinate) ? coordinate : null;
  };
  const storeLatitude = readCoordinate(data.storeLatitude);
  const storeLongitude = readCoordinate(data.storeLongitude);
  const destinationLatitude = readCoordinate(data.destinationLatitude);
  const destinationLongitude = readCoordinate(data.destinationLongitude);
  const savedLatitude = readCoordinate(data.currentLatitude);
  const savedLongitude = readCoordinate(data.currentLongitude);
  const initialLatitude =
    savedLatitude ?? storeLatitude ?? destinationLatitude ?? 0;
  const initialLongitude =
    savedLongitude ?? storeLongitude ?? destinationLongitude ?? 0;

  let map;
  let mapProvider = "leaflet";
  let driverMarker;
  let stopMarkers = [];
  let traveledRouteLine = null;
  let remainingRouteLine = null;
  let routeGeometry = [];
  let routeGeometryDistance = 0;
  let routeProgressMeters = 0;
  let lastRouteProgress = null;
  let routeInstructionsData = [];
  let routeDistance = 0;
  let routeDuration = 0;
  let activeInstructionIndex = 0;
  let lastAnnouncedInstructionIndex = -1;
  let lastAnnouncedUpcomingIndex = -1;
  let arrivalAnnounced = false;
  let voiceGuidanceEnabled = false;
  let lastKnownPosition =
    savedLatitude !== null && savedLongitude !== null
      ? [savedLatitude, savedLongitude]
      : null;
  let watchId = null;
  let followDriver = true;
  let routeRequestInProgress = false;
  let queuedRouteOrigin = null;
  let pendingRoutePlan = null;
  let lastLocationPost = 0;
  let locationPostInProgress = false;
  let lastRerouteAt = 0;
  let lastRouteRequestAt = 0;
  let routePlanFailed = false;
  let routeFailureIsRetryable = false;
  let liveOriginRouteRequested = false;
  const MAX_LOCATION_ACCURACY_METERS = 150;
  const ROUTE_RETRY_INTERVAL_MS = 15000;

  function speakInstruction(message) {
    if (
      !voiceGuidanceEnabled ||
      !("speechSynthesis" in window) ||
      !window.SpeechSynthesisUtterance
    ) {
      return;
    }
    window.speechSynthesis.cancel();
    const utterance = new window.SpeechSynthesisUtterance(message);
    utterance.rate = 0.95;
    utterance.lang = "en-PH";
    window.speechSynthesis.speak(utterance);
  }

  function formatDistance(meters) {
    return meters >= 1000
      ? `${(meters / 1000).toFixed(1)} km`
      : `${Math.max(0, Math.round(meters))} m`;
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

  function toRadians(value) {
    return (value * Math.PI) / 180;
  }

  function haversine(first, second) {
    const latitudeDelta = toRadians(second[0] - first[0]);
    const longitudeDelta = toRadians(second[1] - first[1]);
    const a =
      Math.sin(latitudeDelta / 2) ** 2 +
      Math.cos(toRadians(first[0])) *
        Math.cos(toRadians(second[0])) *
        Math.sin(longitudeDelta / 2) ** 2;
    return 6371000 * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
  }

  function geometryDistance(geometry) {
    let distance = 0;
    for (let index = 1; index < geometry.length; index += 1) {
      distance += haversine(geometry[index - 1], geometry[index]);
    }
    return distance;
  }

  function pointToSegmentDistance(point, start, end) {
    const x = point[1];
    const y = point[0];
    const x1 = start[1];
    const y1 = start[0];
    const x2 = end[1];
    const y2 = end[0];
    const dx = x2 - x1;
    const dy = y2 - y1;
    if (dx === 0 && dy === 0) return haversine(point, start);
    const projection = Math.max(
      0,
      Math.min(1, ((x - x1) * dx + (y - y1) * dy) / (dx * dx + dy * dy)),
    );
    return haversine(point, [
      y1 + projection * dy,
      x1 + projection * dx,
    ]);
  }

  function nearestRouteProgress(latitude, longitude) {
    if (routeGeometry.length < 2) {
      return {
        distance: 0,
        index: 0,
        traveled: 0,
        totalDistance: routeGeometryDistance,
        point: routeGeometry[0] || [latitude, longitude],
      };
    }
    let nearestDistance = Infinity;
    let nearestIndex = 0;
    let accumulated = 0;
    let accumulatedAtNearest = 0;
    let nearestPoint = routeGeometry[0];
    for (let index = 1; index < routeGeometry.length; index += 1) {
      const start = routeGeometry[index - 1];
      const end = routeGeometry[index];
      const distance = pointToSegmentDistance([latitude, longitude], start, end);
      if (distance < nearestDistance) {
        nearestDistance = distance;
        nearestIndex = index;
        accumulatedAtNearest = accumulated;
        const x = longitude;
        const y = latitude;
        const x1 = start[1];
        const y1 = start[0];
        const x2 = end[1];
        const y2 = end[0];
        const dx = x2 - x1;
        const dy = y2 - y1;
        const projection =
          dx === 0 && dy === 0
            ? 0
            : Math.max(
                0,
                Math.min(
                  1,
                  ((x - x1) * dx + (y - y1) * dy) /
                    (dx * dx + dy * dy),
                ),
              );
        nearestPoint = [
          y1 + projection * dy,
          x1 + projection * dx,
        ];
      }
      accumulated += haversine(start, end);
    }
    return {
      distance: nearestDistance,
      index: nearestIndex,
      traveled:
        accumulatedAtNearest +
        haversine(routeGeometry[nearestIndex - 1] || nearestPoint, nearestPoint),
      totalDistance: accumulated,
      point: nearestPoint,
    };
  }

  function updateRouteProgressGeometry(progress) {
    if (!routeGeometry.length || !progress.point) return;
    const traveledGeometry = [
      routeGeometry[0],
      ...routeGeometry.slice(1, progress.index),
      progress.point,
    ];
    const remainingGeometry = [progress.point, ...routeGeometry.slice(progress.index)];

    if (mapProvider === "mapbox") {
      const updateSource = (sourceId, geometry) => {
        const source = map.getSource(sourceId);
        const geojson = {
          type: "Feature",
          geometry: {
            type: "LineString",
            coordinates: geometry.map(([latitude, longitude]) => [
              longitude,
              latitude,
            ]),
          },
        };
        if (source) source.setData(geojson);
        else {
          map.addSource(sourceId, { type: "geojson", data: geojson });
          map.addLayer({
            id: sourceId,
            type: "line",
            source: sourceId,
            layout: { "line-cap": "round", "line-join": "round" },
            paint:
              sourceId === "delivery-route-traveled"
                ? {
                    "line-color": "#22c55e",
                    "line-width": 8,
                    "line-opacity": 0.95,
                  }
                : {
                    "line-color": "#5140ee",
                    "line-width": 7,
                    "line-opacity": 0.86,
                  },
          });
        }
      };
      updateSource("delivery-route-traveled", traveledGeometry);
      updateSource("delivery-route-remaining", remainingGeometry);
      return;
    }

    if (traveledRouteLine) traveledRouteLine.remove();
    if (remainingRouteLine) remainingRouteLine.remove();
    traveledRouteLine = window.L.polyline(traveledGeometry, {
      color: "#22c55e",
      weight: 8,
      opacity: 0.95,
      lineCap: "round",
      lineJoin: "round",
    }).addTo(map);
    remainingRouteLine = window.L.polyline(remainingGeometry, {
      color: "#5140ee",
      weight: 7,
      opacity: 0.86,
      lineCap: "round",
      lineJoin: "round",
    }).addTo(map);
  }

  function setStatus(label, state = "ready") {
    statusElement?.classList.toggle("is-active", state === "active");
    statusElement?.classList.toggle("is-error", state === "error");
    if (statusText) statusText.textContent = label;
    if (gpsStepStatus) {
      gpsStepStatus.textContent =
        state === "active"
          ? "GPS location is sharing"
          : state === "error"
            ? "GPS needs attention"
            : state === "ready"
              ? "GPS paused"
              : "GPS is connecting";
    }
  }

  function setMapView(latitude, longitude, zoom) {
    if (!map) return;
    if (mapProvider === "mapbox") {
      map.easeTo({ center: [longitude, latitude], zoom, duration: 550 });
    } else {
      map.setView([latitude, longitude], zoom, { animate: true });
    }
  }

  function addDriverMarker(latitude, longitude) {
    if (mapProvider === "mapbox") {
      if (!driverMarker) {
        const element = document.createElement("span");
        element.className = "delivery-driver-marker";
        driverMarker = new window.mapboxgl.Marker({
          element,
          anchor: "center",
        })
          .setLngLat([longitude, latitude])
          .addTo(map);
      } else {
        driverMarker.setLngLat([longitude, latitude]);
      }
      return;
    }
    if (!driverMarker) {
      driverMarker = window.L.circleMarker([latitude, longitude], {
        radius: 9,
        color: "#ffffff",
        weight: 3,
        fillColor: "#5140ee",
        fillOpacity: 1,
      }).addTo(map);
    } else {
      driverMarker.setLatLng([latitude, longitude]);
    }
  }

  function updateMarker(latitude, longitude, accuracy) {
    if (!map) return;
    lastKnownPosition = [latitude, longitude];
    addDriverMarker(latitude, longitude);
    if (followDriver) setMapView(latitude, longitude, Math.max(map.getZoom(), 15));
    if (locationText) {
      locationText.textContent = `${latitude.toFixed(5)}, ${longitude.toFixed(5)}`;
    }
    if (updatedText) {
      updatedText.textContent = `Accuracy ${Math.round(accuracy)} m · updated now`;
    }
  }

  function updateNavigationProgress(latitude, longitude, accuracy = 0) {
    if (!routeGeometry.length) return;
    let progress = nearestRouteProgress(latitude, longitude);
    const measuredProgress =
      progress.totalDistance > 0
        ? (progress.traveled / progress.totalDistance) * routeDistance
        : 0;
    if (
      lastRouteProgress &&
      measuredProgress + 10 < routeProgressMeters
    ) {
      progress = lastRouteProgress;
    } else {
      routeProgressMeters = Math.max(routeProgressMeters, measuredProgress);
      lastRouteProgress = progress;
    }
    updateRouteProgressGeometry(progress);
    const traveled = Math.min(routeDistance, routeProgressMeters);
    const remaining = Math.max(0, routeDistance - traveled);
    const arrivedAtRouteEnd =
      haversine([latitude, longitude], routeGeometry.at(-1)) <= 50;
    if (remainingDistance) {
      remainingDistance.textContent = formatDistance(remaining);
    }
    if (estimatedArrival) {
      estimatedArrival.textContent = arrivedAtRouteEnd
        ? "Arrived"
        : formatDuration(routeDuration * (remaining / Math.max(routeDistance, 1)));
    }

    let currentIndex = 0;
    let fallbackStartDistance = 0;
    for (let index = 0; index < routeInstructionsData.length; index += 1) {
      const instruction = routeInstructionsData[index];
      const startDistance =
        Number.isFinite(instruction.distance_from_start)
          ? instruction.distance_from_start
          : fallbackStartDistance;
      if (startDistance <= traveled) currentIndex = index;
      else break;
      fallbackStartDistance += instruction.distance || 0;
    }
    if (currentInstruction) {
      currentInstruction.textContent =
        routeInstructionsData[currentIndex]?.instruction ||
        "Continue on the highlighted route";
    }
    if (nextInstruction) {
      nextInstruction.textContent =
        routeInstructionsData[currentIndex + 1]?.instruction ||
        (arrivedAtRouteEnd
          ? "You have arrived at your destination"
          : "Arrive at your destination");
    }
    if (
      voiceGuidanceEnabled &&
      currentIndex !== lastAnnouncedInstructionIndex
    ) {
      if (lastAnnouncedUpcomingIndex === currentIndex) {
        lastAnnouncedUpcomingIndex = -1;
      } else {
        speakInstruction(
          routeInstructionsData[currentIndex]?.instruction ||
            "Continue on the highlighted route",
        );
      }
      lastAnnouncedInstructionIndex = currentIndex;
    }
    activeInstructionIndex = currentIndex;
    if (nextManeuverDistance) {
      const next = routeInstructionsData[currentIndex + 1];
      const nextStart = next
        ? Number.isFinite(next.distance_from_start)
          ? next.distance_from_start
          : routeInstructionsData
              .slice(0, currentIndex + 1)
              .reduce((distance, instruction) => distance + (instruction.distance || 0), 0)
        : routeDistance;
      nextManeuverDistance.textContent =
        nextStart > traveled
          ? `In ${formatDistance(nextStart - traveled)}`
          : "At destination";
      if (
        voiceGuidanceEnabled &&
        next &&
        nextStart > traveled &&
        nextStart - traveled <= 300 &&
        lastAnnouncedUpcomingIndex !== currentIndex + 1
      ) {
        speakInstruction(
          `In ${formatDistance(nextStart - traveled)}, ${next.instruction}`,
        );
        lastAnnouncedUpcomingIndex = currentIndex + 1;
      }
    }
    routeInstructions?.querySelectorAll("[data-route-step]").forEach((item) => {
      item.classList.toggle(
        "is-current",
        Number(item.dataset.routeStep) === currentIndex,
      );
    });

    if (arrivalBanner && routeGeometry.length) {
      arrivalBanner.hidden = !arrivedAtRouteEnd;
      if (arrivedAtRouteEnd && voiceGuidanceEnabled && !arrivalAnnounced) {
        speakInstruction("You have arrived at the delivery destination.");
        arrivalAnnounced = true;
      }
    }

    const now = Date.now();
    if (
      progress.distance > Math.max(100, accuracy * 1.5) &&
      now - lastRerouteAt > 30000 &&
      !routeRequestInProgress
    ) {
      lastRerouteAt = now;
      setStatus("Rerouting", "active");
      loadRoutePlan([latitude, longitude]);
    }
  }

  async function postLocation(position) {
    const { latitude, longitude, accuracy } = position.coords;
    if (accuracy > MAX_LOCATION_ACCURACY_METERS) {
      setStatus("Weak GPS signal", "error");
      if (updatedText) {
        updatedText.textContent = `Accuracy ${Math.round(accuracy)} m · waiting for a clearer fix`;
      }
      if (gpsNotice) {
        gpsNotice.textContent =
          "GPS accuracy is too low to update the route. Move to a clearer area and wait for a better fix.";
      }
      return;
    }
    updateMarker(latitude, longitude, accuracy);
    updateNavigationProgress(latitude, longitude, accuracy);
    if (!liveOriginRouteRequested) {
      liveOriginRouteRequested = true;
      loadRoutePlan([latitude, longitude]);
    } else if (
      !routeGeometry.length &&
      routePlanFailed &&
      routeFailureIsRetryable &&
      Date.now() - lastRouteRequestAt >= ROUTE_RETRY_INTERVAL_MS
    ) {
      loadRoutePlan([latitude, longitude]);
    }

    const now = Date.now();
    if (now - lastLocationPost < 4000 || locationPostInProgress) return;
    lastLocationPost = now;
    locationPostInProgress = true;
    try {
      const response = await fetch(data.locationUrl, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": data.csrfToken,
        },
        body: JSON.stringify({
          delivery_id: deliveryId,
          latitude,
          longitude,
          accuracy,
        }),
      });
      if (!response.ok) {
        const result = await response.json().catch(() => ({}));
        if (response.status === 409) {
          stopTracking();
          setStatus("Delivery no longer active", "error");
          if (gpsNotice) {
            gpsNotice.textContent =
              "GPS sharing has stopped because this delivery is no longer active.";
          }
          return;
        }
        if (response.status === 401 || response.status === 403) {
          stopTracking();
          setStatus("GPS access ended", "error");
          if (gpsNotice) {
            gpsNotice.textContent =
              "GPS sharing stopped because this session is no longer authorized. Sign in again or contact your store owner.";
          }
          return;
        }
        throw new Error(result.error || "Location update failed.");
      }
      setStatus("GPS live", "active");
      if (gpsNotice) {
        gpsNotice.textContent =
          "Live location is shared with your store. Keep this page open; background tracking may pause.";
      }
    } catch (error) {
      setStatus("GPS connection lost", "error");
      if (gpsNotice) {
        gpsNotice.textContent =
          "Can't reach the server. GPS stays on and will retry when your connection returns.";
      }
    } finally {
      locationPostInProgress = false;
    }
  }

  function updateTrackingButton(active, label) {
    toggleButton?.classList.toggle("is-active", active);
    if (toggleButton) toggleButton.querySelector("span").textContent = label;
  }

  function stopTracking() {
    if (watchId !== null && navigator.geolocation) {
      navigator.geolocation.clearWatch(watchId);
    }
    watchId = null;
    updateTrackingButton(false, "Start live GPS");
    setStatus("GPS ready");
    if (gpsNotice) {
      gpsNotice.textContent =
        "Location sharing is paused. Start GPS again when you are ready to continue.";
    }
  }

  function startTracking() {
    if (!window.isSecureContext) {
      setStatus("Secure connection required", "error");
      if (gpsNotice) {
        gpsNotice.textContent =
          "Browser GPS requires HTTPS on the hosted app. Open the secure site and try again.";
      }
      return;
    }
    if (!navigator.geolocation) {
      setStatus("GPS unavailable", "error");
      if (gpsNotice) {
        gpsNotice.textContent =
          "This browser does not support location access. Use an up-to-date mobile browser.";
      }
      return;
    }
    followDriver = true;
    setStatus("Connecting GPS");
    watchId = navigator.geolocation.watchPosition(
      postLocation,
      (error) => {
        if (error.code === error.PERMISSION_DENIED) {
          stopTracking();
          setStatus("Location permission denied", "error");
          updateTrackingButton(false, "Try GPS again");
          if (gpsNotice) {
            gpsNotice.textContent =
              "Allow location access in your browser settings, then try GPS again.";
          }
        } else {
          setStatus("Waiting for GPS signal", "error");
          if (gpsNotice) {
            gpsNotice.textContent =
              "Waiting for a reliable GPS fix. Keep the page open and check your device location settings.";
          }
        }
      },
      { enableHighAccuracy: true, maximumAge: 3000, timeout: 20000 },
    );
    updateTrackingButton(true, "Pause GPS");
    if (gpsNotice) {
      gpsNotice.textContent =
        "Requesting live location. Your browser may ask for permission; keep this page open during delivery.";
    }
  }

  function clearStopMarkers() {
    stopMarkers.forEach((markerItem) => markerItem.remove());
    stopMarkers = [];
  }

  function addStopMarker(stop, index) {
    if (mapProvider === "mapbox") {
      const element = document.createElement("span");
      element.className = "delivery-route-stop-icon";
      element.textContent = String(index + 1);
      const markerItem = new window.mapboxgl.Marker({
        element,
        anchor: "center",
      })
        .setLngLat([stop.longitude, stop.latitude])
        .setPopup(
          new window.mapboxgl.Popup({ offset: 16 }).setText(
            `${stop.order_id} · ${stop.customer_name}`,
          ),
        )
        .addTo(map);
      stopMarkers.push(markerItem);
      return;
    }
    const markerItem = window.L.marker([stop.latitude, stop.longitude], {
      icon: window.L.divIcon({
        className: "delivery-route-stop-icon",
        html: `<span>${index + 1}</span>`,
        iconSize: [30, 30],
        iconAnchor: [15, 15],
      }),
    })
      .bindTooltip(`${stop.order_id} · ${stop.customer_name}`)
      .addTo(map);
    stopMarkers.push(markerItem);
  }

  function fitRouteBounds() {
    if (!routeGeometry.length) return;
    if (mapProvider === "mapbox") {
      const bounds = new window.mapboxgl.LngLatBounds();
      routeGeometry.forEach(([latitude, longitude]) =>
        bounds.extend([longitude, latitude]),
      );
      if (driverMarker) bounds.extend(driverMarker.getLngLat());
      map.fitBounds(bounds, { padding: 55, maxZoom: 16, duration: 650 });
      return;
    }
    const bounds = window.L.latLngBounds(routeGeometry);
    if (driverMarker) bounds.extend(driverMarker.getLatLng());
    map.fitBounds(bounds, { padding: [28, 28], maxZoom: 16 });
  }

  function renderRoutePlan(plan) {
    if (!map) return;
    if (mapProvider === "mapbox" && !map.isStyleLoaded()) {
      pendingRoutePlan = plan;
      return;
    }
    if (
      !plan?.route?.geometry?.length ||
      !Array.isArray(plan.stops) ||
      !Array.isArray(plan.route.instructions)
    ) {
      throw new Error("The routing service returned an incomplete route.");
    }
    pendingRoutePlan = null;
    routeGeometry = plan.route.geometry;
    routeGeometryDistance = geometryDistance(routeGeometry);
    routeProgressMeters = 0;
    lastRouteProgress = null;
    activeInstructionIndex = 0;
    lastAnnouncedInstructionIndex = -1;
    lastAnnouncedUpcomingIndex = -1;
    arrivalAnnounced = false;
    routeInstructionsData = plan.route.instructions || [];
    routeDistance = plan.route.distance_meters;
    routeDuration = plan.route.duration_seconds;

    if (mapProvider === "mapbox") {
      if (map.getSource("delivery-route")) {
        map.removeLayer("delivery-route");
        map.removeSource("delivery-route");
      }
      if (map.getSource("delivery-route-traveled")) {
        map.removeLayer("delivery-route-traveled");
        map.removeSource("delivery-route-traveled");
      }
      if (map.getSource("delivery-route-remaining")) {
        map.removeLayer("delivery-route-remaining");
        map.removeSource("delivery-route-remaining");
      }
    } else if (window.L) {
      if (traveledRouteLine) traveledRouteLine.remove();
      if (remainingRouteLine) remainingRouteLine.remove();
      traveledRouteLine = null;
      remainingRouteLine = null;
    }

    clearStopMarkers();
    plan.stops.forEach((stop, index) => addStopMarker(stop, index));
    fitRouteBounds();
    const progressPosition = lastKnownPosition || [
      plan.origin.latitude,
      plan.origin.longitude,
    ];

    if (routeSummary) {
      const values = routeSummary.querySelectorAll("strong");
      if (values[0]) {
        values[0].textContent =
          plan.route.provider === "mapbox"
            ? "Mapbox driving directions"
            : "Community road directions · no live traffic";
      }
      if (values[1]) values[1].textContent = formatDistance(routeDistance);
      if (values[2]) values[2].textContent = formatDuration(routeDuration);
    }

    if (routeStops) {
      routeStops.replaceChildren();
      plan.stops.forEach((stop, index) => {
        const item = document.createElement("li");
        if (stop.delivery_id === deliveryId) item.className = "is-current";
        const number = document.createElement("span");
        number.textContent = String(index + 1);
        const copy = document.createElement("div");
        const title = document.createElement("strong");
        title.textContent = `${stop.order_id} · ${stop.customer_name}`;
        const address = document.createElement("small");
        address.textContent = stop.address;
        copy.append(title, address);
        item.append(number, copy);
        routeStops.append(item);
      });
    }

    if (routeInstructions) {
      routeInstructions.replaceChildren();
      if (routeInstructionsData.length) {
        routeInstructionsData.forEach((instruction, index) => {
          const item = document.createElement("li");
          item.dataset.routeStep = String(index);
          const number = document.createElement("span");
          number.textContent = String(index + 1);
          const copy = document.createElement("div");
          const title = document.createElement("strong");
          title.textContent = instruction.instruction;
          const detail = document.createElement("small");
          const detailParts = [];
          if (instruction.distance > 0) {
            detailParts.push(formatDistance(instruction.distance));
          }
          if (instruction.duration > 0) {
            detailParts.push(formatDuration(instruction.duration));
          }
          detail.textContent = detailParts.join(" · ") || "Destination reached";
          copy.append(title, detail);
          item.append(number, copy);
          routeInstructions.append(item);
        });
      } else {
        const item = document.createElement("li");
        item.innerHTML =
          '<span><i data-lucide="route"></i></span><div><strong>Follow the highlighted route</strong><small>No additional turn instructions were returned.</small></div>';
        routeInstructions.append(item);
      }
      if (window.lucide) window.lucide.createIcons();
    }
    updateNavigationProgress(progressPosition[0], progressPosition[1]);
  }

  async function loadRoutePlan(origin = null) {
    if (!data.routeUrl) return;
    if (routeRequestInProgress) {
      if (origin) queuedRouteOrigin = origin;
      return;
    }
    routeRequestInProgress = true;
    lastRouteRequestAt = Date.now();
    try {
      const routeUrl = new URL(data.routeUrl, window.location.href);
      if (origin) {
        routeUrl.searchParams.set("latitude", String(origin[0]));
        routeUrl.searchParams.set("longitude", String(origin[1]));
      }
      const response = await fetch(routeUrl.toString(), {
        headers: { Accept: "application/json" },
      });
      if (!response.ok) {
        const result = await response.json().catch(() => ({}));
        throw new Error(result.error || "Route calculation failed.");
      }
      renderRoutePlan(await response.json());
      routePlanFailed = false;
      routeFailureIsRetryable = false;
    } catch (error) {
      routePlanFailed = true;
      routeFailureIsRetryable = !/address|coordinate|locat/i.test(
        error.message,
      );
      setStatus("Route unavailable", "error");
      if (routeSummary) {
        const routeStatus = routeSummary.querySelector("strong");
        if (routeStatus) routeStatus.textContent = error.message;
      }
      if (routeInstructions) {
        const item = document.createElement("li");
        const icon = document.createElement("span");
        icon.innerHTML = '<i data-lucide="circle-alert"></i>';
        const copy = document.createElement("div");
        const title = document.createElement("strong");
        title.textContent = "Route unavailable";
        const detail = document.createElement("small");
        detail.textContent = /address|coordinate|locat/i.test(error.message)
          ? "Ask the store to check the delivery address and map pin."
          : "Check your connection. The route will retry automatically.";
        copy.append(title, detail);
        item.append(icon, copy);
        routeInstructions.replaceChildren(item);
      }
      if (window.lucide) window.lucide.createIcons();
    } finally {
      routeRequestInProgress = false;
      if (queuedRouteOrigin) {
        const origin = queuedRouteOrigin;
        queuedRouteOrigin = null;
        loadRoutePlan(origin);
      }
    }
  }

  function initializeMap() {
    if (data.mapboxToken && window.mapboxgl) {
      mapProvider = "mapbox";
      window.mapboxgl.accessToken = data.mapboxToken;
      map = new window.mapboxgl.Map({
        container: mapElement,
        style: "mapbox://styles/mapbox/streets-v12",
        center: [initialLongitude, initialLatitude],
        zoom: 14,
        attributionControl: true,
      });
      map.addControl(
        new window.mapboxgl.NavigationControl({ visualizePitch: true }),
        "bottom-right",
      );
      map.on("dragstart", () => {
        followDriver = false;
      });
      map.on("load", () => {
        if (pendingRoutePlan) renderRoutePlan(pendingRoutePlan);
      });
    } else if (window.L) {
      mapProvider = "leaflet";
      map = window.L.map(mapElement, {
        zoomControl: false,
        attributionControl: true,
      }).setView([initialLatitude, initialLongitude], 14);
      window.L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
        maxZoom: 19,
        attribution: "&copy; OpenStreetMap contributors",
      }).addTo(map);
      window.L.control.zoom({ position: "bottomright" }).addTo(map);
      map.on("dragstart", () => {
        followDriver = false;
      });
    } else {
      setStatus("Map unavailable", "error");
      return;
    }

    if (storeLatitude !== null && storeLongitude !== null) {
      if (mapProvider === "mapbox") {
        const element = document.createElement("span");
        element.className = "delivery-store-marker";
        new window.mapboxgl.Marker({ element, anchor: "center" })
          .setLngLat([storeLongitude, storeLatitude])
          .setPopup(new window.mapboxgl.Popup().setText("Assigned store"))
          .addTo(map);
      } else {
        window.L.circleMarker([storeLatitude, storeLongitude], {
          radius: 7,
          color: "#ffffff",
          weight: 2,
          fillColor: "#f59e0b",
          fillOpacity: 1,
        })
          .bindTooltip("Assigned store")
          .addTo(map);
      }
    }
    if (lastKnownPosition) {
      updateMarker(lastKnownPosition[0], lastKnownPosition[1], 0);
      const lastUpdated = new Date(data.currentUpdatedAt);
      if (updatedText) {
        updatedText.textContent = Number.isNaN(lastUpdated.getTime())
          ? "Using the last recent GPS fix"
          : `Last GPS fix at ${lastUpdated.toLocaleTimeString([], {
              hour: "2-digit",
              minute: "2-digit",
            })}`;
      }
    }
    mapElement.querySelector(".delivery-map-fallback")?.remove();
  }

  toggleButton?.addEventListener("click", () => {
    if (watchId === null) startTracking();
    else stopTracking();
  });

  centerButton?.addEventListener("click", () => {
    followDriver = true;
    if (driverMarker) {
      if (mapProvider === "mapbox") {
        map.easeTo({
          center: driverMarker.getLngLat(),
          zoom: Math.max(map.getZoom(), 16),
          duration: 550,
        });
      } else {
        map.setView(driverMarker.getLatLng(), Math.max(map.getZoom(), 16), {
          animate: true,
        });
      }
      return;
    }
    setMapView(initialLatitude, initialLongitude, 14);
  });

  voiceButton?.addEventListener("click", () => {
    if (
      !("speechSynthesis" in window) ||
      !window.SpeechSynthesisUtterance
    ) {
      if (gpsNotice) {
        gpsNotice.textContent =
          "Voice guidance is not supported by this browser. On-screen directions will continue to update.";
      }
      return;
    }
    voiceGuidanceEnabled = !voiceGuidanceEnabled;
    voiceButton.setAttribute("aria-pressed", String(voiceGuidanceEnabled));
    voiceButton.classList.toggle("is-active", voiceGuidanceEnabled);
    const label = voiceButton.querySelector("span");
    if (label) label.textContent = voiceGuidanceEnabled ? "Voice on" : "Voice off";
    if (voiceGuidanceEnabled) {
      lastAnnouncedInstructionIndex = activeInstructionIndex;
      speakInstruction(
        routeInstructionsData[activeInstructionIndex]?.instruction ||
          "Voice directions enabled. Follow the highlighted route.",
      );
    } else {
      window.speechSynthesis.cancel();
    }
  });

  window.addEventListener("beforeunload", () => {
    if (watchId !== null && navigator.geolocation) {
      navigator.geolocation.clearWatch(watchId);
    }
  });

  initializeMap();
  loadRoutePlan();
  startTracking();
})();
