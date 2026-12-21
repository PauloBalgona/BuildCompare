(() => {
  if (!window.L) return;

  window.buildCompareAddMapTiles = (map, element) => {
    const attribution = "&copy; OpenStreetMap contributors";
    const primary = window.L.tileLayer(
      "https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png",
      { maxZoom: 19, attribution },
    );
    let failedTiles = 0;
    let loadedTiles = 0;
    let fallbackAdded = false;

    const showTileStatus = (message) => {
      const picker = element?.closest("[data-delivery-location-picker]");
      const status = picker?.querySelector("[data-delivery-location-status]");
      if (status) status.textContent = message;
    };

    const addFallback = () => {
      if (fallbackAdded) return;
      fallbackAdded = true;
      map.removeLayer(primary);
      showTileStatus(
        "Switching map source because the first map server did not respond.",
      );
      window.L.tileLayer(
        "https://tile.openstreetmap.de/{z}/{x}/{y}.png",
        { maxZoom: 19, attribution },
      )
        .on("tileerror", () => {
          if (element) {
            element.dataset.mapTilesUnavailable = "true";
          }
          showTileStatus(
            "Map images are unavailable. Use my location to set the pin, then confirm it below.",
          );
        })
        .addTo(map);
    };

    primary.on("tileerror", () => {
      failedTiles += 1;
      if (failedTiles >= 2) addFallback();
    });
    primary.on("tileload", () => {
      loadedTiles += 1;
    });

    primary.addTo(map);
    window.setTimeout(() => {
      if (loadedTiles === 0) addFallback();
    }, 8000);
    return primary;
  };
})();
