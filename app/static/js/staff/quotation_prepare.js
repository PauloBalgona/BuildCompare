  const initializeQuotationPrepare = () => {
    const form = document.getElementById("ownerQuotationPrepareForm");
    const materials = document.getElementById("ownerQuotationMaterials");
    const materialTemplate = document.getElementById("ownerQuotationMaterialTemplate");
    const currency = new Intl.NumberFormat("en-PH", { style: "currency", currency: "PHP" });
    const moneyValue = (selector) => Number(document.querySelector(selector).value || 0);
    const updateProductImage = (row) => {
      const image = row.querySelector("[data-material-image]");
      const option = row.querySelector("[data-material-product]").selectedOptions[0];
      image.src = option?.dataset.image || image.dataset.placeholderUrl;
    };

    const updateSummary = () => {
      let subtotal = 0;
      const rows = [...materials.querySelectorAll("[data-material-row]")];
      rows.forEach((row) => {
        const quantity = Number(row.querySelector("[data-material-quantity]").value || 0);
        const price = Number(row.querySelector("[data-material-price]").value || 0);
        const lineTotal = Math.max(0, quantity * price);
        subtotal += lineTotal;
        row.querySelector("[data-line-total]").textContent = currency.format(lineTotal);
      });
      const deliveryFee = moneyValue("#ownerQuotationDeliveryFee");
      const discount = moneyValue("#ownerQuotationDiscount");
      document.getElementById("ownerQuotationSubtotal").textContent = currency.format(subtotal);
      document.getElementById("ownerQuotationTotal").textContent = currency.format(Math.max(0, subtotal + deliveryFee - discount));
      document.querySelector("[data-material-count]").textContent = rows.length;
      document.querySelector("[data-summary-item-count]").textContent = rows.length;
    };

    const updateDeliveryCard = () => {
      const customerName = document.getElementById("ownerQuotationCustomerName").value.trim();
      const contact = document.getElementById("ownerQuotationContact").value.trim();
      const address = document.getElementById("ownerQuotationAddress").value.trim();
      const method = form.querySelector('input[name="fulfillment_method"]:checked')?.value || "delivery";
      document.querySelector("[data-delivery-customer]").textContent = customerName || "Customer name";
      document.querySelector("[data-delivery-contact]").textContent = contact || "Contact number";
      document.querySelector("[data-delivery-address]").textContent = address || (method === "pickup" ? "Customer pickup" : "Delivery address will appear here.");
      document.querySelector("[data-method-label]").textContent = method === "pickup" ? "Pickup" : "Delivery";
      document.querySelector("[data-delivery-address-field]").hidden = method === "pickup";
      document.getElementById("ownerQuotationAddress").required = method === "delivery";
    };

    materials.addEventListener("input", updateSummary);
    materials.addEventListener("change", (event) => {
      const productSelect = event.target.closest("[data-material-product]");
      if (productSelect) {
        const option = productSelect.selectedOptions[0];
        const row = productSelect.closest("[data-material-row]");
        updateProductImage(row);
        row.querySelector(".owner-quotation-specification").value = option.dataset.specification || "";
        const unitSelect = row.querySelector("[data-material-unit]");
        const unit = option.dataset.unit || "";
        if (unit && ![...unitSelect.options].some((unitOption) => unitOption.value === unit)) {
          unitSelect.add(new Option(unit, unit));
        }
        if (unit) unitSelect.value = unit;
        row.querySelector("[data-material-price]").value = option.dataset.price || "";
      }
      updateSummary();
    });
    materials.addEventListener("click", (event) => {
      const removeButton = event.target.closest("[data-remove-material]");
      if (removeButton) {
        removeButton.closest("[data-material-row]").remove();
        updateSummary();
      }
    });
    document.querySelector("[data-add-material]").addEventListener("click", () => {
      materials.append(materialTemplate.content.cloneNode(true));
      if (window.lucide) lucide.createIcons();
      updateSummary();
    });
    document.querySelector("[data-add-customer]").addEventListener("click", () => {
      document.getElementById("ownerQuotationCustomer").value = "";
      document.getElementById("ownerQuotationCustomerName").value = "";
      document.getElementById("ownerQuotationContact").value = "";
      document.getElementById("ownerQuotationEmail").value = "";
      document.getElementById("ownerQuotationAddress").value = "";
      updateDeliveryCard();
    });
    materials.querySelectorAll("[data-material-row]").forEach(updateProductImage);
    document.getElementById("ownerQuotationCustomer").addEventListener("change", (event) => {
      const option = event.target.selectedOptions[0];
      if (!option.value) {
        document.getElementById("ownerQuotationCustomerName").value = "";
        document.getElementById("ownerQuotationContact").value = "";
        document.getElementById("ownerQuotationEmail").value = "";
        document.getElementById("ownerQuotationAddress").value = "";
        updateDeliveryCard();
        return;
      }
      document.getElementById("ownerQuotationCustomerName").value = option.dataset.name || "";
      document.getElementById("ownerQuotationContact").value = option.dataset.phone || "";
      document.getElementById("ownerQuotationEmail").value = option.dataset.email || "";
      updateDeliveryCard();
    });
    form.addEventListener("input", (event) => {
      if (event.target.matches("#ownerQuotationDeliveryFee, #ownerQuotationDiscount")) updateSummary();
      if (event.target.matches("#ownerQuotationValidity")) {
        const validityDate = event.target.value ? new Date(`${event.target.value}T00:00:00`) : null;
        document.querySelector("[data-validity-label]").textContent = validityDate
          ? validityDate.toLocaleDateString("en-GB", { day: "2-digit", month: "short", year: "numeric" })
          : "Not set";
      }
      if (event.target.matches("#ownerQuotationCustomerName, #ownerQuotationContact, #ownerQuotationAddress")) updateDeliveryCard();
    });
    form.addEventListener("change", (event) => {
      if (event.target.name === "fulfillment_method") updateDeliveryCard();
    });
    updateSummary();
    updateDeliveryCard();
  };
  document.addEventListener("staff:content-updated", initializeQuotationPrepare);
  initializeQuotationPrepare();
