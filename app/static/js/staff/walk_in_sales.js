  let walkInMutationInProgress = false;

  const showWalkInRequestError = (message) => {
    const status = document.querySelector("[data-walk-in-ajax-error]");
    if (!status) return;
    status.textContent = message;
    status.hidden = false;
  };

  const submitWalkInMutation = async (event) => {
    const form = event.target instanceof HTMLFormElement ? event.target : null;
    if (!form || !form.matches("[data-walk-in-ajax-form]")) return;

    event.preventDefault();
    if (walkInMutationInProgress) return;
    walkInMutationInProgress = true;

    const currentShell = document.querySelector("[data-owner-live], [data-staff-live]");
    const currentContent = currentShell?.querySelector(".owner-content, .staff-content");
    const submitButton = form.querySelector("button[type='submit']");
    if (!currentShell || !currentContent) {
      walkInMutationInProgress = false;
      const error = new Error("The current workspace could not be found.");
      console.error(error);
      showWalkInRequestError(
        "The transaction could not be updated. Refresh the page before trying again."
      );
      return;
    }

    currentContent.setAttribute("aria-busy", "true");
    if (submitButton) submitButton.disabled = true;

    try {
      const requestUrl = form.getAttribute("action") || window.location.href;
      const response = await fetch(requestUrl, {
        method: form.getAttribute("method") || "POST",
        body: new FormData(form),
        cache: "no-store",
        headers: { "X-Requested-With": "XMLHttpRequest" },
      });
      const responseUrl = new URL(response.url, window.location.href);
      if (responseUrl.pathname === "/auth/login") {
        window.location.assign(responseUrl.href);
        return;
      }
      if (!response.ok) {
        throw new Error(`Could not update the walk-in transaction (${response.status}).`);
      }

      const nextDocument = new DOMParser().parseFromString(
        await response.text(),
        "text/html"
      );
      const nextShell = nextDocument.querySelector(
        "[data-owner-live], [data-staff-live]"
      );
      const nextContent = nextDocument.querySelector(".owner-content, .staff-content");
      if (!nextShell || !nextContent) {
        throw new Error("The updated walk-in transaction could not be loaded.");
      }

      const liveShell = document.querySelector("[data-owner-live], [data-staff-live]");
      const liveContent = liveShell?.querySelector(".owner-content, .staff-content");
      if (!liveShell || !liveContent) {
        throw new Error("The current walk-in transaction could not be found.");
      }

      const scrollPosition = window.scrollY;
      const nextFlash = nextDocument.querySelector(
        ".owner-flash-container, .staff-flash-container"
      );
      const currentFlash = liveShell.querySelector(
        ".owner-flash-container, .staff-flash-container"
      );
      liveContent.replaceWith(nextContent);
      if (nextFlash) {
        if (currentFlash) currentFlash.replaceWith(nextFlash);
        else nextContent.before(nextFlash);
      } else {
        currentFlash?.remove();
      }
      liveShell.dataset.liveVersion =
        nextShell.dataset.liveVersion || liveShell.dataset.liveVersion;
      window.history.replaceState(null, "", responseUrl.href);
      document.title = nextDocument.title;
      if (window.lucide) window.lucide.createIcons();
      window.scrollTo(0, scrollPosition);
      document.dispatchEvent(new Event("staff:content-updated"));
    } catch (error) {
      console.error(error);
      showWalkInRequestError(
        "Couldn't confirm the transaction update. Check the current sale before trying again."
      );
    } finally {
      document.querySelector(".owner-content, .staff-content")?.removeAttribute("aria-busy");
      if (form.isConnected && submitButton) submitButton.disabled = false;
      walkInMutationInProgress = false;
    }
  };

  document.addEventListener("submit", submitWalkInMutation);

  const initializeWalkInSales = () => {
    const paymentMethod = document.querySelector("[data-payment-method]");
    const cashAmount = document.querySelector("[data-cash-amount]");
    if (paymentMethod && cashAmount) {
      const toggleCashAmount = () => {
        const isCash = paymentMethod.value === "cash";
        cashAmount.hidden = !isCash;
        cashAmount.querySelector("input").required = isCash;
      };
      if (!paymentMethod.dataset.cashToggleBound) {
        paymentMethod.addEventListener("change", toggleCashAmount);
        paymentMethod.dataset.cashToggleBound = "true";
      }
      toggleCashAmount();
    }

    const quantityInputs = [...document.querySelectorAll(".owner-walk-in-quantity-form [name='quantity']")];
    const transactionTotal = document.querySelector("[data-walk-in-total]");
    const completeButton = document.querySelector("[data-walk-in-complete-button]");
    const quantityHint = document.querySelector("[data-walk-in-quantity-hint]");
    const checkoutForm = document.querySelector("[data-walk-in-checkout-form]");
    if (quantityInputs.length && transactionTotal) {
      const formatCurrency = (amount) =>
        `₱${amount.toLocaleString("en-PH", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
      const updateTotals = () => {
        let total = 0;
        quantityInputs.forEach((input) => {
          const quantity = Math.max(0, Math.floor(Number(input.value) || 0));
          const unitPrice = Number(input.dataset.unitPrice) || 0;
          const lineTotal = unitPrice * quantity;
          total += lineTotal;
          const lineTotalCell = input.closest("tr")?.querySelector("[data-walk-in-line-total]");
          if (lineTotalCell) lineTotalCell.textContent = formatCurrency(lineTotal);
        });
        transactionTotal.textContent = formatCurrency(total);

        const hasInvalidQuantity = quantityInputs.some((input) => !input.validity.valid);
        if (completeButton) completeButton.disabled = hasInvalidQuantity;
        if (quantityHint) {
          quantityHint.textContent = hasInvalidQuantity
            ? "Enter a whole-number quantity from 1 up to the available stock for each product."
            : "The quantities shown will be used when you complete the sale. Save is optional.";
        }
        const cashInput = cashAmount?.querySelector("input");
        if (cashInput) cashInput.min = total.toFixed(2);
      };

      quantityInputs.forEach((input) => {
        if (input.dataset.totalPreviewBound) return;
        input.addEventListener("input", updateTotals);
        input.addEventListener("change", updateTotals);
        input.dataset.totalPreviewBound = "true";
      });
      updateTotals();
    }

    if (checkoutForm && !checkoutForm.dataset.quantitiesBound) {
      checkoutForm.addEventListener("submit", (event) => {
        const quantityContainer = checkoutForm.querySelector(
          "[data-walk-in-checkout-quantities]"
        );
        if (!quantityContainer) return;

        quantityContainer.replaceChildren();
        quantityInputs.forEach((input) => {
          if (!input.validity.valid) {
            event.preventDefault();
            input.reportValidity();
            return;
          }
          const itemId = input.dataset.itemId;
          if (!itemId) {
            event.preventDefault();
            console.error("A walk-in cart item is missing its identifier.");
            return;
          }
          for (const [name, value] of [
            ["cart_item_id", itemId],
            ["cart_quantity", input.value],
          ]) {
            const hiddenInput = document.createElement("input");
            hiddenInput.type = "hidden";
            hiddenInput.name = name;
            hiddenInput.value = value;
            quantityContainer.append(hiddenInput);
          }
        });
      });
      checkoutForm.dataset.quantitiesBound = "true";
    }

    document.querySelectorAll("[data-cancel-walk-in-form]").forEach((form) => {
      if (form.dataset.confirmationBound) return;
      form.addEventListener("submit", (event) => {
        if (!window.confirm("Cancel this draft transaction? No stock will be deducted.")) {
          event.preventDefault();
        }
      });
      form.dataset.confirmationBound = "true";
    });
    const printButton = document.querySelector("[data-print-receipt]");
    if (printButton && !printButton.dataset.printBound) {
      printButton.addEventListener("click", () => window.print());
      printButton.dataset.printBound = "true";
    }
  };
  document.addEventListener("staff:content-updated", initializeWalkInSales);
  initializeWalkInSales();
