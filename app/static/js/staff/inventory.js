    const initializeInventoryControls = () => {
      const dialog = document.getElementById("ownerInventoryDialog");
      if (!dialog) return;
      if (dialog.dataset.autoOpen === "true") dialog.showModal();
      const productSelect = document.getElementById("ownerInventoryProduct");
      const currentQuantity = document.getElementById("ownerInventoryCurrentQuantity");
      const reorderThreshold = document.getElementById("ownerInventoryReorderThreshold");
      const addStockButton = document.querySelector("[data-open-inventory-dialog]");
      const updateStockValues = () => {
        const option = productSelect.selectedOptions[0];
        const quantity = option?.dataset.currentQuantity;
        const threshold = option?.dataset.reorderThreshold;
        if (!quantity || threshold === undefined) {
          currentQuantity.textContent = "Select a product";
          reorderThreshold.textContent = "Select a product";
          return;
        }
        const unit = option.dataset.measurementUnit;
        currentQuantity.textContent = `${quantity}${unit ? ` ${unit}` : ""}`;
        reorderThreshold.textContent = `${threshold}${unit ? ` ${unit}` : ""}`;
      };
      productSelect.addEventListener("change", updateStockValues);
      addStockButton.addEventListener("click", (event) => {
        event.preventDefault();
        dialog.showModal();
      });
      dialog.addEventListener("click", (event) => {
        if (event.target === dialog) window.location.assign(dialog.dataset.returnUrl);
      });
    };
    document.addEventListener("staff:content-updated", initializeInventoryControls);
    initializeInventoryControls();
