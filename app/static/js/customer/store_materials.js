const initializeStoreMaterialQuantities = () => {
  document.querySelectorAll(".store-material-quantity").forEach((control) => {
    if (control.dataset.quantityInitialized === "true") return;

    const card = control.closest(".store-material-card");
    const value = control.querySelector("[data-store-quantity-value]");
    const decrement = control.querySelector('[data-store-quantity-step="-1"]');
    const increment = control.querySelector('[data-store-quantity-step="1"]');
    const stockQuantity = Number(card?.dataset.stockQuantity);

    if (!card || !value || !decrement || !increment) return;
    if (!Number.isSafeInteger(stockQuantity) || stockQuantity < 1) return;

    function updateQuantity(quantity) {
      const nextQuantity = Math.min(stockQuantity, Math.max(1, quantity));
      value.textContent = String(nextQuantity);
      decrement.disabled = nextQuantity <= 1;
      increment.disabled = nextQuantity >= stockQuantity;
    }

    control.addEventListener("click", (event) => {
      if (!(event.target instanceof Element)) return;

      const button = event.target.closest("[data-store-quantity-step]");
      if (!button || button.disabled) return;

      const step = Number(button.dataset.storeQuantityStep);
      if (step !== -1 && step !== 1) return;

      updateQuantity(Number(value.textContent) + step);
    });

    control.dataset.quantityInitialized = "true";
    updateQuantity(1);
  });
};

initializeStoreMaterialQuantities();
document.addEventListener("customer:content-updated", initializeStoreMaterialQuantities);
