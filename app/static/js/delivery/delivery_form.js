  const initializeDeliveryOrderSummary = () => {
    const deliveryOrderSelect = document.getElementById("deliveryOrder");
    const deliveryCustomerInput = document.getElementById("deliveryCustomerName");
    const deliveryOrderAmount = document.getElementById("deliveryOrderAmount");
    if (!deliveryOrderSelect || !deliveryCustomerInput || !deliveryOrderAmount) return;
    const updateOrderSummary = (replaceCustomer) => {
      const option = deliveryOrderSelect.selectedOptions[0];
      if (!option || !option.value) {
        deliveryOrderAmount.textContent = "Choose an order";
        return;
      }
      if (replaceCustomer || !deliveryCustomerInput.value) {
        deliveryCustomerInput.value = option.dataset.customer || "";
      }
      const amount = Number(option.dataset.amount || 0);
      deliveryOrderAmount.textContent = `₱${amount.toLocaleString("en-PH", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
    };
    deliveryOrderSelect.addEventListener("change", () => updateOrderSummary(true));
    updateOrderSummary(false);
  };
  document.addEventListener("staff:content-updated", initializeDeliveryOrderSummary);
  initializeDeliveryOrderSummary();
