  const initializeOrderActions = () => {
    document.querySelectorAll("[data-cancel-order-form]").forEach((form) => {
      form.addEventListener("submit", (event) => {
        if (!window.confirm("Cancel this order? This action cannot be undone.")) {
          event.preventDefault();
        }
      });
    });
  };
  document.addEventListener("staff:content-updated", initializeOrderActions);
  initializeOrderActions();
