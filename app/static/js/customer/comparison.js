const initializeComparisonListInteractions = () => {
  const quoteDialog = document.querySelector("[data-quote-dialog]");
  const openQuoteButton = document.querySelector("[data-open-quote]");
  if (quoteDialog && openQuoteButton && quoteDialog.dataset.quoteInitialized !== "true") {
    const quoteForm = quoteDialog.querySelector("[data-quote-form]");
    const quoteSubmitButton = quoteForm
      ? quoteForm.querySelector('button[type="submit"]')
      : null;

    openQuoteButton.addEventListener("click", () => {
      if (typeof quoteDialog.showModal === "function") {
        quoteDialog.showModal();
      } else {
        quoteDialog.setAttribute("open", "");
      }
    });

    quoteDialog.querySelectorAll("[data-close-quote]").forEach((button) => {
      button.addEventListener("click", () => {
        if (typeof quoteDialog.close === "function") {
          quoteDialog.close();
        } else {
          quoteDialog.removeAttribute("open");
        }
      });
    });

    quoteDialog.addEventListener("click", (event) => {
      if (event.target !== quoteDialog) return;
      if (typeof quoteDialog.close === "function") {
        quoteDialog.close();
      } else {
        quoteDialog.removeAttribute("open");
      }
    });

    if (quoteForm && quoteSubmitButton) {
      quoteForm.addEventListener("submit", (event) => {
        if (quoteForm.dataset.submitting === "true") {
          event.preventDefault();
          return;
        }
        quoteForm.dataset.submitting = "true";
        quoteSubmitButton.disabled = true;
        quoteSubmitButton.textContent = "Sending request...";
      });
    }

    quoteDialog.dataset.quoteInitialized = "true";
    if (
      new URLSearchParams(window.location.search).get("open_quote") === "1"
      && !openQuoteButton.disabled
    ) {
      openQuoteButton.click();
    }
  }

  document.querySelectorAll("[data-comparison-quantity]").forEach((control) => {
    if (control.dataset.quantityInitialized === "true") return;

    const input = control.querySelector('input[type="number"]');
    const decrement = control.querySelector('[data-quantity-step="-1"]');
    const increment = control.querySelector('[data-quantity-step="1"]');
    if (!input || !decrement || !increment) return;

    const minimum = Number(input.min) || 1;
    const maximum = Number(input.max);
    if (!Number.isSafeInteger(maximum) || maximum < minimum) return;

    function updateButtons() {
      const quantity = Number(input.value);
      decrement.disabled = !Number.isSafeInteger(quantity) || quantity <= minimum;
      increment.disabled = !Number.isSafeInteger(quantity) || quantity >= maximum;
    }

    function updateQuantity(quantity) {
      const nextQuantity = Math.min(maximum, Math.max(minimum, quantity));
      input.value = String(nextQuantity);
      updateButtons();
    }

    control.addEventListener("click", (event) => {
      if (!(event.target instanceof Element)) return;
      const button = event.target.closest("[data-quantity-step]");
      if (!button || button.disabled) return;
      updateQuantity(Number(input.value) + Number(button.dataset.quantityStep));
    });

    input.addEventListener("change", () => {
      const quantity = Number(input.value);
      updateQuantity(Number.isSafeInteger(quantity) ? quantity : minimum);
    });

    control.dataset.quantityInitialized = "true";
    updateQuantity(Number(input.value) || minimum);
  });

  document.querySelectorAll("[data-delete-dialog]").forEach((dialog) => {
    if (dialog.dataset.deleteInitialized === "true") return;

    const form = dialog.querySelector("[data-delete-form]");
    const name = dialog.querySelector("[data-delete-name]");
    const title = dialog.querySelector("[data-delete-title]");
    const description = dialog.querySelector("[data-delete-description]");
    const meta = dialog.querySelector("[data-delete-meta]");
    const image = dialog.querySelector("[data-delete-image]");
    const imageFallback = dialog.querySelector("[data-delete-image-fallback]");
    if (!form || !name || !title || !description || !meta || !image || !imageFallback) {
      return;
    }

    document.querySelectorAll("[data-delete-item]").forEach((button) => {
      button.addEventListener("click", () => {
        const itemName = button.dataset.itemName || "This material";
        const descriptionParts = [
          button.dataset.itemBrand,
          button.dataset.itemSpecification,
        ].filter(Boolean);
        const metaParts = [
          button.dataset.itemCategory,
          `${button.dataset.itemQuantity || "1"} ${button.dataset.itemUnit || "unit"}`,
        ].filter(Boolean);

        form.action = button.dataset.deleteUrl;
        title.textContent = `Delete ${itemName}?`;
        name.textContent = itemName;
        description.textContent = descriptionParts.join(" · ") || "Material details";
        meta.textContent = metaParts.join(" · ");
        image.src = button.dataset.itemImage || image.src;
        image.hidden = false;
        imageFallback.hidden = true;
        if (typeof dialog.showModal === "function") {
          dialog.showModal();
        } else {
          dialog.setAttribute("open", "");
        }
      });
    });

    dialog.querySelectorAll("[data-close-delete]").forEach((button) => {
      button.addEventListener("click", () => {
        if (typeof dialog.close === "function") {
          dialog.close();
        } else {
          dialog.removeAttribute("open");
        }
      });
    });

    dialog.addEventListener("click", (event) => {
      if (event.target !== dialog) return;
      if (typeof dialog.close === "function") {
        dialog.close();
      } else {
        dialog.removeAttribute("open");
      }
    });

    dialog.dataset.deleteInitialized = "true";
  });
};

initializeComparisonListInteractions();
document.addEventListener(
  "customer:content-updated",
  initializeComparisonListInteractions,
);
