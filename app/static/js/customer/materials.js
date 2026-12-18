const initializeCustomerMaterialInteractions = () => {
  document.querySelectorAll("[data-material-filter-jump]").forEach((button) => {
    button.addEventListener("click", () => {
      const filterPanel = document.getElementById(
        button.getAttribute("aria-controls"),
      );
      const filterForm = filterPanel?.querySelector("[data-material-filter-form]");
      if (!filterPanel || !filterForm) return;

      const searchTerm = button.closest("form")?.querySelector('[name="q"]')?.value;
      const filterSearch = filterForm.querySelector('input[name="q"]');
      if (filterSearch && typeof searchTerm === "string") {
        filterSearch.value = searchTerm;
      }

      filterPanel.scrollIntoView({
        behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches
          ? "auto"
          : "smooth",
        block: "center",
      });
      filterForm
        .querySelector('input:not([type="hidden"]):not(:disabled), select:not(:disabled)')
        ?.focus({ preventScroll: true });
    });
  });

  const filterForms = document.querySelectorAll("[data-material-filter-form]");

  filterForms.forEach((form) => {
    const minSlider = form.querySelector('[data-price-slider="min"]');
    const maxSlider = form.querySelector('[data-price-slider="max"]');
    const priceTrack = form.querySelector(".customer-price-slider");

    function updatePriceTrack(changedSlider) {
      if (!minSlider || !maxSlider || !priceTrack) return;

      if (Number(minSlider.value) > Number(maxSlider.value)) {
        const adjustedSlider = changedSlider === minSlider ? maxSlider : minSlider;
        adjustedSlider.value =
          changedSlider === minSlider ? minSlider.value : maxSlider.value;
        const adjustedInput = form.querySelector(
          `[name="${adjustedSlider.dataset.priceSlider}_price"]`,
        );
        if (adjustedInput) adjustedInput.value = adjustedSlider.value;
      }

      const minimum = Number(minSlider.min);
      const range = Number(minSlider.max) - minimum;
      const minInput = form.querySelector('[name="min_price"]');
      const maxInput = form.querySelector('[name="max_price"]');
      const hasMinimum = Boolean(minInput?.value);
      const hasMaximum = Boolean(maxInput?.value);
      const start = hasMinimum
        ? ((Number(minSlider.value) - minimum) / range) * 100
        : 0;
      let end = 0;
      if (hasMaximum) {
        end = ((Number(maxSlider.value) - minimum) / range) * 100;
      } else if (hasMinimum) {
        end = 100;
      }
      priceTrack.style.setProperty("--price-range-start", `${start}%`);
      priceTrack.style.setProperty("--price-range-end", `${end}%`);
    }

    form.addEventListener("input", (event) => {
      const slider = event.target.closest("[data-price-slider]");
      if (slider) {
        const priceInput = form.querySelector(`[name="${slider.dataset.priceSlider}_price"]`);
        if (priceInput) priceInput.value = slider.value;
        updatePriceTrack(slider);
        return;
      }

      if (!["min_price", "max_price"].includes(event.target.name)) return;
      const priceSlider = form.querySelector(
        `[data-price-slider="${event.target.name.replace("_price", "")}"]`,
      );
      if (priceSlider) {
        priceSlider.value =
          event.target.value || (event.target.name === "min_price" ? priceSlider.min : priceSlider.max);
        updatePriceTrack(priceSlider);
      }
    });

    updatePriceTrack();
  });

  document.querySelectorAll(".customer-quantity-control").forEach((control) => {
    const card = control.closest(".customer-material-card");
    const value = control.querySelector("[data-quantity-value]");
    const decrement = control.querySelector('[data-quantity-step="-1"]');
    const increment = control.querySelector('[data-quantity-step="1"]');
    const stockQuantity = Number(card?.dataset.stockQuantity);

    if (!card || !value || !decrement || !increment || !Number.isFinite(stockQuantity)) return;

    function updateQuantity(quantity) {
      const nextQuantity = Math.min(stockQuantity, Math.max(1, quantity));
      value.textContent = String(nextQuantity);
      decrement.disabled = nextQuantity <= 1;
      increment.disabled = nextQuantity >= stockQuantity;
    }

    control.addEventListener("click", (event) => {
      const button = event.target.closest("[data-quantity-step]");
      if (!button || button.disabled) return;
      updateQuantity(Number(value.textContent) + Number(button.dataset.quantityStep));
    });

    updateQuantity(Number(value.textContent) || 1);
  });

  const detailPanel = document.querySelector("[data-material-detail]");
  if (!detailPanel) return;

  const detailImage = detailPanel.querySelector("[data-material-detail-image]");
  const detailCanvassLink = detailPanel.querySelector(
    "[data-material-detail-canvass]",
  );
  const detailFields = {
    name: detailPanel.querySelector("[data-material-detail-name]"),
    spec: detailPanel.querySelector("[data-material-detail-spec]"),
    category: detailPanel.querySelector("[data-material-detail-category]"),
    description: detailPanel.querySelector("[data-material-detail-description]"),
    stores: detailPanel.querySelector("[data-material-detail-stores]"),
    price: detailPanel.querySelector("[data-material-detail-price]"),
  };
  const materialGrids = document.querySelectorAll(".customer-material-grid");

  function selectMaterial(card) {
    const materialImage = card.querySelector(".customer-material-image img");
    const values = {
      name: card.dataset.materialName,
      spec: card.dataset.materialSpec,
      category: card.dataset.materialCategory,
      description: card.dataset.materialDescription,
      stores: card.dataset.materialStores,
      price: card.dataset.materialPrice,
      productId: card.dataset.marketplaceProduct,
    };

    Object.entries(detailFields).forEach(([key, field]) => {
      if (field) field.textContent = values[key];
    });

    if (detailImage && materialImage) {
      detailImage.src = materialImage.currentSrc || materialImage.src;
      detailImage.alt = values.name;
    }

    if (detailCanvassLink && values.productId) {
      const canvassUrl = new URL(
        detailCanvassLink.href,
        window.location.href,
      );
      canvassUrl.searchParams.set("add_product_id", values.productId);
      detailCanvassLink.href = canvassUrl.toString();
    }

    materialGrids.forEach((grid) => {
      grid.querySelectorAll(".customer-material-card").forEach((item) => {
        const isSelected = item === card;
        item.classList.toggle("is-selected", isSelected);
        item.querySelectorAll("[data-material-select]").forEach((control) => {
          control.setAttribute("aria-pressed", String(isSelected));
        });
      });
    });
  }

  materialGrids.forEach((grid) => {
    grid.addEventListener("click", (event) => {
      const card = event.target.closest(".customer-material-card");
      if (!card || !grid.contains(card)) return;

      const selectionControl = event.target.closest("[data-material-select]");
      if (!selectionControl && event.target.closest("a, button")) return;
      selectMaterial(card);
    });
  });
};

initializeCustomerMaterialInteractions();
document.addEventListener(
  "customer:content-updated",
  initializeCustomerMaterialInteractions,
);
