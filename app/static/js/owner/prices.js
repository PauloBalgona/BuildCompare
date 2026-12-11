    (() => {
      const initializePriceDialog = () => {
        const dialog = document.getElementById("ownerPriceDialog");
        if (!dialog) return;
        if (dialog.dataset.autoOpen === "true") dialog.showModal();
        const productSelect = document.getElementById("ownerPriceProduct");
        const currentPrice = document.getElementById("ownerPriceCurrentPrice");
        const openPriceButton = document.querySelector("[data-open-price-dialog]");
        if (!productSelect || !currentPrice || !openPriceButton) return;
        const updateCurrentPrice = () => {
          const option = productSelect.selectedOptions[0];
          const rawPrice = option?.dataset.currentPrice;
          if (!rawPrice) {
            currentPrice.textContent = "Select a product to see its current price.";
            return;
          }
          const amount = Number(rawPrice).toLocaleString("en-PH", {
            minimumFractionDigits: 2,
            maximumFractionDigits: 2,
          });
          const unit = option.dataset.measurementUnit;
          currentPrice.textContent = `₱${amount}${unit ? ` / ${unit}` : ""}`;
        };
        productSelect.addEventListener("change", updateCurrentPrice);
        openPriceButton.addEventListener("click", (event) => {
          event.preventDefault();
          dialog.showModal();
        });
        dialog.addEventListener("click", (event) => {
          if (event.target === dialog) window.location.assign(dialog.dataset.returnUrl);
        });
      };

      document.addEventListener("staff:content-updated", initializePriceDialog);
      initializePriceDialog();
    })();
