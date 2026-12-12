document.addEventListener("DOMContentLoaded", () => {
  const storeImageInput = document.querySelector("#ownerStoreImageUpload");
  const selectedStoreImage = document.querySelector(
    "[data-store-image-selected]"
  );
  const storeImagePreview = document.querySelector(
    "[data-store-image-preview]"
  );
  const storeImageName = document.querySelector("[data-store-image-name]");
  let selectedImageUrl;

  if (storeImageInput && selectedStoreImage && storeImagePreview && storeImageName) {
    storeImageInput.addEventListener("change", () => {
      if (selectedImageUrl) {
        URL.revokeObjectURL(selectedImageUrl);
        selectedImageUrl = undefined;
      }

      const file =
        storeImageInput.files && storeImageInput.files.length
          ? storeImageInput.files[0]
          : null;
      if (!file) {
        selectedStoreImage.hidden = true;
        storeImagePreview.removeAttribute("src");
        storeImageName.textContent = "";
        return;
      }

      selectedImageUrl = URL.createObjectURL(file);
      storeImagePreview.src = selectedImageUrl;
      storeImageName.textContent = file.name;
      selectedStoreImage.hidden = false;
    });

    window.addEventListener("pagehide", () => {
      if (selectedImageUrl) {
        URL.revokeObjectURL(selectedImageUrl);
      }
    });
  }

  const locationButton = document.querySelector("[data-store-location-button]");
  const locationStatus = document.querySelector("[data-store-location-status]");
  const latitudeInput = document.querySelector('[name="latitude"]');
  const longitudeInput = document.querySelector('[name="longitude"]');
  if (!locationButton || !locationStatus || !latitudeInput || !longitudeInput) {
    return;
  }

  const showStatus = (message, isError = false) => {
    locationStatus.textContent = message;
    locationStatus.hidden = false;
    locationStatus.classList.toggle("is-error", isError);
  };

  locationButton.addEventListener("click", () => {
    if (!navigator.geolocation) {
      showStatus("Location access is not available in this browser.", true);
      return;
    }

    locationButton.disabled = true;
    showStatus("Requesting your location...");
    try {
      navigator.geolocation.getCurrentPosition(
        ({ coords }) => {
          latitudeInput.value = coords.latitude.toFixed(6);
          longitudeInput.value = coords.longitude.toFixed(6);
          locationButton.disabled = false;
          showStatus("Store coordinates filled in. Save changes to keep them.");
        },
        (error) => {
          locationButton.disabled = false;
          const message =
            error.code === error.PERMISSION_DENIED
              ? "Location permission was denied. Allow it in your browser or enter coordinates manually."
              : "Could not read your location. Try again or enter coordinates manually.";
          showStatus(message, true);
        },
        { enableHighAccuracy: true, timeout: 10000, maximumAge: 60000 }
      );
    } catch {
      locationButton.disabled = false;
      showStatus("Could not request your location. Enter coordinates manually.", true);
    }
  });
});
