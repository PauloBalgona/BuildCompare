document.addEventListener("DOMContentLoaded", () => {
  const form = document.querySelector("[data-nearby-location-form]");
  const locationInput = document.querySelector("[data-nearby-location-input]");
  const latitudeInput = document.querySelector("[data-nearby-latitude]");
  const longitudeInput = document.querySelector("[data-nearby-longitude]");
  const locationButton = document.querySelector("[data-nearby-use-location]");
  const locationStatus = document.querySelector("[data-nearby-location-status]");
  const initialResults = document.querySelector(".nearby-results");
  const submitButton = form?.querySelector(".nearby-submit");
  if (
    !form ||
    !locationInput ||
    !latitudeInput ||
    !longitudeInput ||
    !locationButton ||
    !locationStatus ||
    !initialResults ||
    !submitButton
  ) {
    return;
  }

  let lastSearchParams = null;
  let searchRequest = null;
  let waitingForBlur = false;

  const showStatus = (message, isError = false) => {
    locationStatus.textContent = message;
    locationStatus.classList.toggle("nearby-location-error", isError);
  };

  const clearCoordinates = () => {
    latitudeInput.value = "";
    longitudeInput.value = "";
  };

  async function searchStores(parameters, { silent = false } = {}) {
    searchRequest?.abort();
    const requestController = new AbortController();
    searchRequest = requestController;
    submitButton.disabled = true;
    const currentResults = document.querySelector(".nearby-results");
    currentResults?.setAttribute("aria-busy", "true");
    if (!silent) showStatus("Searching nearby stores...");

    try {
      const response = await fetch(form.action, {
        method: "POST",
        cache: "no-store",
        credentials: "same-origin",
        headers: {
          Accept: "text/html",
          "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
          "X-Requested-With": "XMLHttpRequest",
        },
        body: new URLSearchParams(parameters),
        signal: requestController.signal,
      });
      if (!response.ok && response.status !== 400) {
        throw new Error(`Nearby store search failed with ${response.status}.`);
      }

      const page = new DOMParser().parseFromString(
        await response.text(),
        "text/html",
      );
      const updatedResults = page.querySelector(".nearby-results");
      if (!updatedResults) {
        throw new Error("Nearby store search response did not contain results.");
      }

      if (!currentResults) {
        throw new Error("Nearby store results are not available on the current page.");
      }
      currentResults.replaceWith(updatedResults);
      const currentError = form.querySelector(
        '[role="alert"].nearby-location-error',
      );
      const nextError = page.querySelector(".nearby-location-form .nearby-location-error");
      currentError?.remove();
      if (nextError) locationStatus.insertAdjacentElement("afterend", nextError);
      showStatus(
        response.status === 400
          ? "Please correct the location details and try again."
          : silent
            ? "Nearby stores updated."
            : "Nearby store search complete.",
        response.status === 400,
      );
    } catch (error) {
      if (error.name === "AbortError") return;
      console.error("Nearby store results could not be updated.", error);
      showStatus("Nearby stores could not be updated. Try searching again.", true);
    } finally {
      if (searchRequest === requestController) {
        searchRequest = null;
        submitButton.disabled = false;
        document.querySelector(".nearby-results")?.removeAttribute("aria-busy");
      }
    }
  }

  locationInput.addEventListener("input", () => {
    if (latitudeInput.value || longitudeInput.value) {
      clearCoordinates();
      showStatus("Searching the location you entered.");
    }
  });

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (locationInput.value.trim()) clearCoordinates();
    lastSearchParams = new URLSearchParams(new FormData(form));
    searchStores(lastSearchParams);
  });

  form.addEventListener("focusout", () => {
    if (!waitingForBlur) return;
    waitingForBlur = false;
    if (lastSearchParams) searchStores(lastSearchParams, { silent: true });
  });

  document.addEventListener("customer:marketplace-changed", () => {
    if (!lastSearchParams) return;
    if (form.contains(document.activeElement)) {
      waitingForBlur = true;
      showStatus("Store updates will appear when you finish editing.");
      return;
    }
    searchStores(lastSearchParams, { silent: true });
  });

  locationButton.addEventListener("click", () => {
    if (!navigator.geolocation) {
      showStatus("Location access is not available in this browser.", true);
      return;
    }

    locationButton.disabled = true;
    showStatus("Waiting for your permission and location...");
    try {
      navigator.geolocation.getCurrentPosition(
        ({ coords }) => {
          latitudeInput.value = coords.latitude.toFixed(6);
          longitudeInput.value = coords.longitude.toFixed(6);
          locationInput.value = "";
          locationButton.disabled = false;
          showStatus("Location ready for this search and live refreshes while this page is open.");
        },
        (error) => {
          locationButton.disabled = false;
          const message =
            error.code === error.PERMISSION_DENIED
              ? "Location permission was denied. Enter a city or barangay instead."
              : error.code === error.TIMEOUT
                ? "Location took too long to load. Try again or enter a city."
                : "Could not read your location. Try again or enter a city.";
          showStatus(message, true);
        },
        { enableHighAccuracy: true, timeout: 15000, maximumAge: 0 }
      );
    } catch {
      locationButton.disabled = false;
      showStatus("Could not request your location. Enter a city or barangay instead.", true);
    }
  });

});
