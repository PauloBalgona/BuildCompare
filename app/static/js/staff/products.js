    const initializeProductDeleteControls = () => {
      const dialog = document.getElementById('ownerProductDeleteDialog');
      const deleteForm = document.getElementById('ownerProductDeleteForm');
      const productImage = document.getElementById('deleteProductImage');
      const imagePlaceholder = document.getElementById('deleteProductImagePlaceholder');

      document.querySelectorAll('.owner-product-delete-form').forEach((form) => {
        form.addEventListener('submit', (event) => {
          if (typeof dialog.showModal !== 'function') return;
          event.preventDefault();
          const trigger = form.querySelector('.owner-product-delete-trigger');
          const product = trigger.dataset;
          deleteForm.action = product.deleteUrl;
          document.getElementById('deleteProductName').textContent = product.productName;
          document.getElementById('deleteProductSpecification').textContent =
            product.specification;
          document.getElementById('deleteProductSummaryName').textContent =
            product.productName;
          document.getElementById('deleteProductSummaryDetails').textContent =
            [product.brand, product.specification].filter(Boolean).join(' · ');
          document.getElementById('deleteProductSku').textContent = product.sku;
          document.getElementById('deleteProductPrice').textContent = `₱${product.price}`;
          document.getElementById('deleteProductUnit').textContent =
            product.unit ? `/ ${product.unit}` : '';

          if (product.image) {
            productImage.src = product.image;
            productImage.hidden = false;
            imagePlaceholder.hidden = true;
          } else {
            productImage.removeAttribute('src');
            productImage.hidden = true;
            imagePlaceholder.hidden = false;
          }

          dialog.showModal();
        });
      });

      document.querySelectorAll('[data-close-product-delete]').forEach((button) => {
        button.addEventListener('click', () => dialog.close());
      });
    };
    document.addEventListener("staff:content-updated", initializeProductDeleteControls);
    initializeProductDeleteControls();
