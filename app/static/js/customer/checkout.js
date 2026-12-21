(() => {
  const form = document.querySelector("form.checkout-stage-layout");
  const deliveryFields = document.querySelector("[data-checkout-delivery-fields]");
  if (form && deliveryFields) {
    const deliveryInputs = deliveryFields.querySelectorAll(
      "[data-delivery-required]",
    );
    const deliveryLocationInputs = deliveryFields.querySelectorAll(
      "[data-delivery-location-input]",
    );
    const fulfillmentInputs = form.querySelectorAll(
      'input[name="fulfillment_method"]',
    );
    const fulfillmentCards = form.querySelectorAll(".checkout-fulfillment-card");
    const pickupInformation = form.querySelector(
      "[data-checkout-pickup-information]",
    );
    const fulfillmentLabel = form.querySelector(
      "[data-checkout-fulfillment-label]",
    );
    const deliveryDate = form.querySelector("[data-checkout-delivery-date]");
    const pickupAddress = form.querySelector("[data-checkout-pickup-address]");
    const deliveryFee = form.querySelector("[data-checkout-delivery-fee]");
    const estimatedTotal = form.querySelector(
      "[data-checkout-estimated-total]",
    );
    const formatAmount = (value) =>
      `₱${Number(value).toLocaleString("en-PH", {
        minimumFractionDigits: 2,
        maximumFractionDigits: 2,
      })}`;

    const updateDeliveryFields = () => {
      const selectedInput = form.querySelector(
        'input[name="fulfillment_method"]:checked',
      );
      const deliverySelected = selectedInput?.value === "delivery";
      deliveryFields.hidden = !deliverySelected;
      if (pickupInformation) pickupInformation.hidden = deliverySelected;
      if (pickupAddress) pickupAddress.hidden = deliverySelected;
      if (deliveryDate) deliveryDate.hidden = !deliverySelected;
      if (fulfillmentLabel) {
        fulfillmentLabel.textContent = deliverySelected
          ? "Store delivery"
          : "In-store pickup";
      }
      fulfillmentCards.forEach((card) => {
        const radio = card.querySelector('input[name="fulfillment_method"]');
        card.classList.toggle("is-selected", radio?.checked === true);
      });
      deliveryInputs.forEach((input) => {
        input.required = deliverySelected;
        input.disabled = !deliverySelected;
      });
      deliveryLocationInputs.forEach((input) => {
        input.disabled = !deliverySelected;
      });
      if (selectedInput && deliveryFee && estimatedTotal) {
        const fee = deliverySelected
          ? deliveryFee.dataset.deliveryFee
          : deliveryFee.dataset.pickupFee;
        const total = deliverySelected
          ? estimatedTotal.dataset.deliveryTotal
          : estimatedTotal.dataset.pickupTotal;
        deliveryFee.textContent = formatAmount(fee);
        estimatedTotal.textContent = formatAmount(total);
      }
      if (deliveryDate && deliverySelected) {
        const dateInput = form.querySelector('input[name="delivery_date"]');
        const timeSlot = form.querySelector('select[name="time_slot"]');
        const dateValue = dateInput?.value;
        if (dateValue) {
          const [year, month, day] = dateValue.split("-").map(Number);
          const dateLabel = new Intl.DateTimeFormat("en-PH", {
            day: "2-digit",
            month: "short",
            year: "numeric",
          }).format(new Date(year, month - 1, day));
          deliveryDate.textContent = `${dateLabel}${
            timeSlot?.value ? ` · ${timeSlot.value}` : ""
          }`;
        }
      }
    };

    fulfillmentInputs.forEach((input) => {
      input.addEventListener("change", updateDeliveryFields);
    });
    deliveryFields
      .querySelectorAll('input[name="delivery_date"], select[name="time_slot"]')
      .forEach((input) => {
        input.addEventListener("change", updateDeliveryFields);
      });
    updateDeliveryFields();
  }

  const paymentForm = document.querySelector("form.checkout-stage-layout");
  if (!paymentForm) return;

  const paymentInputs = paymentForm.querySelectorAll(
    'input[name="payment_method"]',
  );
  const paymentSubmitLabel = paymentForm.querySelector(
    "[data-checkout-submit-label]",
  );
  const updatePaymentSelection = () => {
    let selectedPaymentMethod = "";
    paymentInputs.forEach((input) => {
      const label = input.closest(".checkout-payment-option");
      if (label) label.classList.toggle("is-selected", input.checked);
      if (input.checked) selectedPaymentMethod = input.value;
    });
    if (paymentSubmitLabel) {
      paymentSubmitLabel.textContent =
        selectedPaymentMethod === "paymongo"
          ? "Continue to secure payment"
          : "Place order";
    }
  };
  paymentInputs.forEach((input) => {
    input.addEventListener("change", updatePaymentSelection);
  });
  updatePaymentSelection();
})();
