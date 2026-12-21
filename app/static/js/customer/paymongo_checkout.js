(() => {
  const checkout = document.querySelector("[data-paymongo-checkout]");
  const form = checkout?.querySelector("[data-paymongo-form]");
  if (!checkout) return;

  const message = checkout.querySelector("[data-paymongo-message]");
  const submitButton = checkout.querySelector("[data-paymongo-submit]");
  const submitLabel = checkout.querySelector("[data-paymongo-submit-label]");
  const submitSpinner = checkout.querySelector("[data-paymongo-submit-spinner]");
  const cardFields = checkout.querySelector("[data-paymongo-card-fields]");
  const qrPanel = checkout.querySelector("[data-paymongo-live-qr]");
  const qrImage = checkout.querySelector("[data-paymongo-qr-image]");
  const methodInputs = checkout.querySelectorAll(
    'input[name="paymongo_method"]',
  );
  const cardNumber = checkout.querySelector("[data-card-number]");
  const cardExpiry = checkout.querySelector("[data-card-expiry]");
  const cardCvc = checkout.querySelector("[data-card-cvc]");
  const cardFieldErrors = [
    {
      input: cardNumber,
      error: checkout.querySelector("[data-card-number-error]"),
    },
    {
      input: cardExpiry,
      error: checkout.querySelector("[data-card-expiry-error]"),
    },
    {
      input: cardCvc,
      error: checkout.querySelector("[data-card-cvc-error]"),
    },
  ];
  const csrfToken = checkout.querySelector("[data-paymongo-csrf]")?.value || "";
  const apiBase = "https://api.paymongo.com/v1";

  const setMessage = (text, isError = false) => {
    if (!message) return;
    message.textContent = text;
    message.classList.toggle("is-error", Boolean(text) && isError);
    message.hidden = !text;
  };

  const clearFieldError = ({ input, error }) => {
    if (!input || !error) return;
    input.removeAttribute("aria-invalid");
    input.removeAttribute("aria-describedby");
    error.textContent = "";
    error.hidden = true;
  };

  const clearCardErrors = () => {
    cardFieldErrors.forEach(clearFieldError);
  };

  const showFieldError = (field, text) => {
    const { input, error } = field;
    if (!input || !error) return;
    input.setAttribute("aria-invalid", "true");
    input.setAttribute("aria-describedby", error.id);
    error.textContent = text;
    error.hidden = false;
    input.focus();
  };

  const isValidCardNumber = (value) => {
    if (!/^\d{12,19}$/.test(value)) return false;
    let sum = 0;
    let doubleDigit = false;
    for (let index = value.length - 1; index >= 0; index -= 1) {
      let digit = Number(value[index]);
      if (doubleDigit) {
        digit *= 2;
        if (digit > 9) digit -= 9;
      }
      sum += digit;
      doubleDigit = !doubleDigit;
    }
    return sum % 10 === 0;
  };

  const validateCardDetails = () => {
    clearCardErrors();
    const cardValue = cardNumber?.value.replace(/\D/g, "") || "";
    if (!isValidCardNumber(cardValue)) {
      showFieldError(
        cardFieldErrors[0],
        "Enter a valid card number (12-19 digits).",
      );
      setMessage("Please correct the highlighted card detail.", true);
      return false;
    }

    const expiry = cardExpiry?.value || "";
    const expiryMatch = /^(\d{4})-(\d{2})$/.exec(expiry);
    if (!expiryMatch) {
      showFieldError(cardFieldErrors[1], "Select the expiry month and year.");
      setMessage("Please correct the highlighted card detail.", true);
      return false;
    }
    const year = Number(expiryMatch[1]);
    const month = Number(expiryMatch[2]);
    const now = new Date();
    if (
      month < 1 ||
      month > 12 ||
      year < now.getFullYear() ||
      (year === now.getFullYear() && month < now.getMonth() + 1)
    ) {
      showFieldError(
        cardFieldErrors[1],
        "This card has expired. Enter a valid expiry date.",
      );
      setMessage("Please correct the highlighted card detail.", true);
      return false;
    }

    if (!/^\d{3,4}$/.test(cardCvc?.value || "")) {
      showFieldError(
        cardFieldErrors[2],
        "Enter the 3- or 4-digit security code.",
      );
      setMessage("Please correct the highlighted card detail.", true);
      return false;
    }
    setMessage("");
    return true;
  };

  const selectedMethod = () =>
    checkout.querySelector('input[name="paymongo_method"]:checked')?.value ||
    "";

  const updateMethodSelection = () => {
    methodInputs.forEach((input) => {
      input.closest(".paymongo-method-option")?.classList.toggle(
        "is-selected",
        input.checked,
      );
    });
    const cardSelected = selectedMethod() === "card";
    if (cardFields) cardFields.hidden = !cardSelected;
    if (!cardSelected) clearCardErrors();
    if (submitLabel) {
      submitLabel.textContent =
        selectedMethod() === "card"
          ? "Pay securely by card"
          : "Continue to payment";
    }
  };

  const basicAuth = (key) => `Basic ${window.btoa(`${key}:`)}`;

  const paymongoRequest = async (path, key, body) => {
    const response = await window.fetch(`${apiBase}${path}`, {
      method: "POST",
      headers: {
        Authorization: basicAuth(key),
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: JSON.stringify(body),
    });
    let result;
    try {
      result = await response.json();
    } catch {
      throw new Error("PayMongo returned an unreadable response.");
    }
    if (!response.ok || result.errors) {
      throw new Error("PayMongo could not process this payment method.");
    }
    return result.data;
  };

  const createPaymentMethod = async (method) => {
    const attributes = { type: method };
    if (method === "card") {
      const cardValue = cardNumber?.value.replace(/\D/g, "") || "";
      const expiry = cardExpiry?.value || "";
      const cvcValue = cardCvc?.value || "";
      const [yearText, monthText] = expiry.split("-");
      const month = Number(monthText);
      const year = Number(yearText);
      attributes.details = {
        card_number: cardValue,
        exp_month: month,
        exp_year: year,
        cvc: cvcValue,
      };
      attributes.billing = {
        name: checkout.dataset.customerName,
        email: checkout.dataset.customerEmail,
        phone: checkout.dataset.customerPhone,
      };
    } else if (method === "gcash" || method === "paymaya") {
      attributes.billing = {
        name: checkout.dataset.customerName,
        email: checkout.dataset.customerEmail,
        phone: checkout.dataset.customerPhone,
      };
    }
    return paymongoRequest(
      "/payment_methods",
      checkout.dataset.publicKey,
      { data: { attributes } },
    );
  };

  const showQrPayment = (imageUrl) => {
    const validDataImage =
      /^data:image\/(?:png|jpeg);base64,/i.test(imageUrl || "");
    let validHttpsImage = false;
    try {
      validHttpsImage = new URL(imageUrl).protocol === "https:";
    } catch {
      validHttpsImage = false;
    }
    if (!validDataImage && !validHttpsImage) {
      throw new Error("PayMongo returned an invalid QR code.");
    }
    if (qrImage && qrPanel) {
      qrImage.src = imageUrl;
      qrPanel.hidden = false;
      if (form) form.hidden = true;
      setMessage("");
    }
  };

  const followRedirect = (redirectUrl) => {
    let parsed;
    try {
      parsed = new URL(redirectUrl);
    } catch {
      throw new Error("PayMongo returned an invalid payment redirect.");
    }
    if (parsed.protocol !== "https:") {
      throw new Error("PayMongo returned an invalid payment redirect.");
    }
    window.location.assign(parsed.href);
  };

  const checkPaymentStatus = async () => {
    const response = await window.fetch(checkout.dataset.statusUrl, {
      headers: { Accept: "application/json" },
      credentials: "same-origin",
    });
    if (!response.ok) {
      throw new Error("We’re still waiting for secure payment confirmation.");
    }
    const result = await response.json();
    if (result.status === "paid") {
      window.location.assign(checkout.dataset.orderUrl);
      return true;
    }
    return false;
  };

  const recordSelectedMethod = async (method) => {
    const body = new URLSearchParams({
      csrf_token: csrfToken,
      payment_method_type: method,
    });
    const response = await window.fetch(checkout.dataset.methodUrl, {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      credentials: "same-origin",
      body,
    });
    if (!response.ok) {
      throw new Error("Unable to start this payment. Please refresh and try again.");
    }
  };

  const monitorPayment = () => {
    let attempts = 0;
    const poll = async () => {
      attempts += 1;
      try {
        if (await checkPaymentStatus()) {
          return;
        }
      } catch {
        setMessage("We’re still waiting for payment confirmation. Keep this page open.");
      }
      window.setTimeout(poll, attempts < 60 ? 5000 : 30000);
    };
    window.setTimeout(poll, 5000);
  };

  methodInputs.forEach((input) => {
    input.addEventListener("change", () => {
      clearCardErrors();
      setMessage("");
      updateMethodSelection();
    });
  });
  cardNumber?.addEventListener("input", () => {
    const digits = cardNumber.value.replace(/\D/g, "").slice(0, 19);
    cardNumber.value = (digits.match(/.{1,4}/g) || []).join(" ");
    clearFieldError(cardFieldErrors[0]);
    setMessage("");
  });
  cardExpiry?.addEventListener("input", () => {
    clearFieldError(cardFieldErrors[1]);
    setMessage("");
  });
  cardCvc?.addEventListener("input", () => {
    cardCvc.value = cardCvc.value.replace(/\D/g, "").slice(0, 4);
    clearFieldError(cardFieldErrors[2]);
    setMessage("");
  });
  updateMethodSelection();

  if (
    checkout.dataset.paymentStatus === "processing" ||
    checkout.dataset.paymentStatus === "succeeded" ||
    (checkout.dataset.paymentStatus === "awaiting_next_action" &&
      checkout.dataset.paymentHasQr === "true")
  ) {
    monitorPayment();
  }

  if (!form) return;
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const method = selectedMethod();
    if (!method || !submitButton) return;
    if (method === "card" && !validateCardDetails()) return;

    submitButton.disabled = true;
    submitButton.setAttribute("aria-busy", "true");
    if (submitSpinner) submitSpinner.hidden = false;
    if (submitLabel) submitLabel.textContent = "Connecting securely...";
    setMessage("");
    try {
      const paymentMethod = await createPaymentMethod(method);
      const paymentMethodId = paymentMethod?.id;
      if (!paymentMethodId) {
        throw new Error("PayMongo did not create a payment method.");
      }
      await recordSelectedMethod(method);
      const intent = await paymongoRequest(
        `/payment_intents/${encodeURIComponent(checkout.dataset.paymentIntentId)}/attach`,
        checkout.dataset.publicKey,
        {
          data: {
            attributes: {
              payment_method: paymentMethodId,
              client_key: checkout.dataset.clientKey,
              return_url: checkout.dataset.returnUrl,
            },
          },
        },
      );
      const attributes = intent?.attributes || {};
      if (attributes.status === "succeeded" || attributes.status === "processing") {
        form.hidden = true;
        setMessage("Payment submitted. Waiting for secure confirmation…");
        monitorPayment();
      } else if (attributes.status === "awaiting_next_action") {
        const nextAction = attributes.next_action || {};
        if (method === "qrph" && nextAction.code?.image_url) {
          showQrPayment(nextAction.code.image_url);
          monitorPayment();
        } else if (nextAction.redirect?.url) {
          followRedirect(nextAction.redirect.url);
        } else {
          throw new Error("PayMongo did not return the next payment step.");
        }
      } else {
        throw new Error("Payment could not be started. Please try again.");
      }
    } catch (error) {
      const errorText =
        error instanceof Error
          ? error.message
          : "Payment could not be started. Please try again.";
      setMessage(
        method === "card"
          ? `${errorText} Your card details were cleared; re-enter them to retry.`
          : errorText,
        true,
      );
      submitButton.disabled = false;
      submitButton.removeAttribute("aria-busy");
      if (submitSpinner) submitSpinner.hidden = true;
      updateMethodSelection();
    } finally {
      if (method === "card") {
        if (cardNumber) cardNumber.value = "";
        if (cardExpiry) cardExpiry.value = "";
        if (cardCvc) cardCvc.value = "";
      }
    }
  });
})();
