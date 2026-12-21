(() => {
  const picker = document.querySelector("[data-delivery-location-picker]");
  if (!picker) return;

  const mapElement = picker.querySelector("[data-delivery-location-map]");
  const statusElement = picker.querySelector("[data-delivery-location-status]");
  const latitudeInput = picker.querySelector(
    'input[name="delivery_latitude"]',
  );
  const longitudeInput = picker.querySelector(
    'input[name="delivery_longitude"]',
  );
  const confirmationInput = picker.querySelector(
    'input[name="delivery_pin_confirmed"]',
  );
  const currentLocationButton = picker.querySelector(
    "[data-use-current-location]",
  );
  const form = picker.closest("form");
  if (
    !mapElement ||
    !statusElement ||
    !latitudeInput ||
    !longitudeInput ||
    !confirmationInput ||
    !form
  ) {
    return;
  }

  const readCoordinate = (value) => {
    if (value === "") return null;
    const coordinate = Number(value);
    return Number.isFinite(coordinate) ? coordinate : null;
  };
  const validCoordinates = (latitude, longitude) =>
    latitude !== null &&
    longitude !== null &&
    latitude >= -90 &&
    latitude <= 90 &&
    longitude >= -180 &&
    longitude <= 180;
  const savedLatitude = readCoordinate(picker.dataset.pinLatitude);
  const savedLongitude = readCoordinate(picker.dataset.pinLongitude);
  const initialLatitude = readCoordinate(picker.dataset.centerLatitude);
  const initialLongitude = readCoordinate(picker.dataset.centerLongitude);
  const initialZoom = Number(picker.dataset.initialZoom) || 5;
  const hasSavedPin = validCoordinates(savedLatitude, savedLongitude);

  let map;
  let marker;
  let mapProvider;

  function showStatus(message) {
    statusElement.textContent = message;
  }

  function writePin(latitude, longitude, { fromCustomer = false, accuracy } = {}) {
    if (!validCoordinates(latitude, longitude)) {
      showStatus("Choose a valid point on the map.");
      return;
    }

    latitudeInput.value = latitude.toFixed(6);
    longitudeInput.value = longitude.toFixed(6);
    if (fromCustomer) confirmationInput.checked = false;

    if (mapProvider === "mapbox") {
      if (!marker) {
        marker = new window.mapboxgl.Marker({ draggable: true });
        marker.on("dragend", () => {
          const point = marker.getLngLat();
          writePin(point.lat, point.lng, { fromCustomer: true });
        });
        marker.addTo(map);
      }
      marker.setLngLat([longitude, latitude]);
      if (fromCustomer) {
        map.easeTo({
          center: [longitude, latitude],
          zoom: Math.max(map.getZoom(), 16),
        });
      }
    } else if (mapProvider === "leaflet") {
      if (!marker) {
        marker = window.L.marker([latitude, longitude], {
          draggable: true,
        }).addTo(map);
        marker.on("dragend", () => {
          const point = marker.getLatLng();
          writePin(point.lat, point.lng, { fromCustomer: true });
        });
      } else {
        marker.setLatLng([latitude, longitude]);
      }
      if (fromCustomer) map.setView([latitude, longitude], Math.max(map.getZoom(), 16));
    }

    if (!mapProvider) {
      showStatus(
        `Location captured: ${latitude.toFixed(6)}, ${longitude.toFixed(6)}. The map preview is unavailable; confirm the pin below.`,
      );
      return;
    }

    const gpsAccuracy = Number.isFinite(accuracy)
      ? ` GPS accuracy is about ±${Math.round(accuracy)} m.`
      : "";
    showStatus(
      `Pin selected: ${latitude.toFixed(6)}, ${longitude.toFixed(6)}.${gpsAccuracy} Confirm it below.`,
    );
  }

  function placeSavedPin() {
    if (!hasSavedPin) return;
    writePin(savedLatitude, savedLongitude);
    showStatus(
      `Saved pin: ${savedLatitude.toFixed(6)}, ${savedLongitude.toFixed(6)}. Review it and confirm below.`,
    );
  }

  currentLocationButton?.addEventListener("click", () => {
    if (!window.isSecureContext) {
      showStatus(
        "Your browser only allows location access over HTTPS or localhost. Open BuildCompare securely, or select the drop-off on the map.",
      );
      return;
    }
    if (!navigator.geolocation) {
      showStatus(
        "This browser does not support location access. Select the delivery point on the map instead.",
      );
      return;
    }

    currentLocationButton.disabled = true;
    showStatus("Finding your current location…");
    navigator.geolocation.getCurrentPosition(
      (position) => {
        writePin(position.coords.latitude, position.coords.longitude, {
          fromCustomer: true,
          accuracy: position.coords.accuracy,
        });
        currentLocationButton.disabled = false;
      },
      (error) => {
        showStatus(
          error.code === error.PERMISSION_DENIED
            ? "Location access was denied. Allow location access in your browser settings, or select the delivery point on the map."
            : error.code === error.POSITION_UNAVAILABLE
              ? "Your device could not determine a location. Select the delivery point on the map instead."
              : "Location request timed out. Try again or select the delivery point on the map.",
        );
        currentLocationButton.disabled = false;
      },
      { enableHighAccuracy: true, maximumAge: 0, timeout: 20000 },
    );
  });

  if (
    picker.dataset.mapboxToken &&
    window.mapboxgl
  ) {
    mapProvider = "mapbox";
    window.mapboxgl.accessToken = picker.dataset.mapboxToken;
    map = new window.mapboxgl.Map({
      container: mapElement,
      style: "mapbox://styles/mapbox/streets-v12",
      center: [initialLongitude, initialLatitude],
      zoom: initialZoom,
      attributionControl: true,
    });
    map.addControl(new window.mapboxgl.NavigationControl(), "top-right");
    map.on("click", (event) => {
      writePin(event.lngLat.lat, event.lngLat.lng, { fromCustomer: true });
    });
    map.on("load", placeSavedPin);
    map.on("error", () => {
      showStatus("The map is having trouble loading. Check your connection and try again.");
    });
  } else if (window.L) {
    mapProvider = "leaflet";
    map = window.L.map(mapElement).setView(
      [initialLatitude, initialLongitude],
      initialZoom,
    );
    window.L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
      maxZoom: 19,
      attribution: "&copy; OpenStreetMap contributors",
    }).addTo(map);
    map.on("click", (event) => {
      writePin(event.latlng.lat, event.latlng.lng, { fromCustomer: true });
    });
    placeSavedPin();
  } else {
    showStatus("The map could not load. Refresh the page before placing your order.");
  }

  form.addEventListener("submit", (event) => {
    const selectedFulfillment = form.querySelector(
      'input[name="fulfillment_method"]:checked',
    )?.value;
    if (
      selectedFulfillment === "delivery" &&
      (!validCoordinates(
        readCoordinate(latitudeInput.value),
        readCoordinate(longitudeInput.value),
      ) ||
        !confirmationInput.checked)
    ) {
      event.preventDefault();
      showStatus("Pin and confirm the exact delivery drop-off before continuing.");
      confirmationInput.focus();
    }
  });
})();
