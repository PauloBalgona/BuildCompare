    if (window.lucide) lucide.createIcons();

    (() => {
      const placeholders = {
        first_name: "e.g. Juan",
        last_name: "e.g. Dela Cruz",
        email: "e.g. owner@example.com",
        phone_number: "e.g. +63 912 345 6789",
        address: "Building number, street, and barangay",
        search: "Search...",
        sku: "Auto-generated when saved",
        product_name: "e.g. Portland Cement",
        brand: "e.g. Republic",
        specification: "e.g. 40 kg bag",
        description: "Enter useful product or item details",
        retail_price: "0.00",
        stock_quantity: "e.g. 100",
        low_stock_threshold: "e.g. 10",
        quantity: "e.g. 50",
        "quantity[]": "Enter quantity",
        reason: "e.g. Supplier delivery",
        reference_notes: "Delivery receipt or purchase reference",
        customer_name: "Customer full name",
        customer_phone: "e.g. +63 912 345 6789",
        category_name: "e.g. Cement",
        unit_name: "e.g. Bag",
        abbreviation: "e.g. bag",
        classification_name: "e.g. Construction",
        operating_days: "e.g. Monday-Saturday",
        notes: "Add any relevant notes",
      };

      const initializeOwnerFields = () => {
        document.querySelectorAll(".owner-shell input, .owner-shell textarea").forEach((field) => {
          if (field.placeholder || field.type === "hidden" || field.type === "file") return;
          const key = field.name || field.id || "";
          const placeholder = placeholders[key];
          if (placeholder) field.placeholder = placeholder;
        });

        document.querySelectorAll('input[name="stock_quantity"], input[name="low_stock_threshold"]').forEach((field) => {
          field.setAttribute("max", "2147483647");
        });
      };

      initializeOwnerFields();
      document.addEventListener("staff:content-updated", initializeOwnerFields);
    })();

    function toggleOwnerSidebar(forceOpen) {
      const sidebar = document.getElementById('ownerSidebar');
      const backdrop = document.getElementById('ownerSidebarBackdrop');
      const shouldOpen = forceOpen === undefined ? !sidebar.classList.contains('is-open') : forceOpen;
      sidebar.classList.toggle('is-open', shouldOpen);
      backdrop.classList.toggle('is-hidden', !shouldOpen);
    }

    document.querySelector('[data-owner-sidebar-open]')?.addEventListener('click', () => {
      toggleOwnerSidebar(true);
    });
    document.querySelector('[data-owner-sidebar-close]')?.addEventListener('click', () => {
      toggleOwnerSidebar(false);
    });
