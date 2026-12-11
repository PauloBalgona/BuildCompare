    const initializeProductForm = () => {
      const form = document.querySelector('.owner-product-form');
      const imageInput = document.getElementById('productImageInput');
      const imagePreview = document.getElementById('productImagePreview');
      const cardImage = document.getElementById('productCardImage');
      const removeImageInput = document.getElementById('removeProductImage');
      const imageChooseLabel = document.getElementById('productImageChooseLabel');
      const imageActionButton = document.getElementById('cancelProductImage');
      const imagePlaceholder = imagePreview.nextElementSibling;
      const cardPlaceholder = cardImage.nextElementSibling;
      const originalImage = imagePreview.getAttribute('src') || '';
      let originalImageRemoved = removeImageInput.value === '1';
      let temporaryImageUrl = '';

      function showProductImage(source) {
        imagePreview.src = source;
        imagePreview.hidden = false;
        imagePlaceholder.hidden = true;
        cardImage.src = source;
        cardImage.hidden = false;
        cardPlaceholder.hidden = true;
      }

      function hideProductImage() {
        imagePreview.hidden = true;
        imagePlaceholder.hidden = false;
        cardImage.hidden = true;
        cardPlaceholder.hidden = false;
      }

      function updateImageActions() {
        const hasOriginalImage = Boolean(originalImage);
        imageChooseLabel.textContent =
          hasOriginalImage && !originalImageRemoved ? 'Replace image' : 'Choose image';
        if (temporaryImageUrl) {
          imageActionButton.textContent = 'Cancel';
          imageActionButton.classList.remove('is-danger');
        } else if (hasOriginalImage) {
          imageActionButton.textContent = originalImageRemoved ? 'Undo remove' : 'Remove';
          imageActionButton.classList.toggle('is-danger', !originalImageRemoved);
        } else {
          imageActionButton.textContent = 'Cancel';
          imageActionButton.classList.remove('is-danger');
        }
      }

      function setAvailability() {
        const quantity = Math.max(0, Number(form.elements.stock_quantity.value) || 0);
        const thresholdValue = form.elements.low_stock_threshold.value;
        const threshold = thresholdValue === ''
          ? 10
          : Math.max(0, Number(thresholdValue) || 0);
        const label = quantity === 0
          ? 'Out of stock'
          : quantity <= threshold
            ? 'Low stock'
            : 'In stock';
        const state = label.toLowerCase().replace(/ /g, '-');
        const availability = document.getElementById('productPreviewAvailability');
        const availabilityField = document.getElementById('productAvailabilityField');
        availability.textContent = label;
        availability.className = `is-${state}`;
        availabilityField.classList.toggle('is-low-stock', state === 'low-stock');
        availabilityField.classList.toggle('is-out-of-stock', state === 'out-of-stock');
        document.getElementById('productAvailabilityText').textContent = label;
        document.getElementById('productPreviewQuantity').textContent =
          `${quantity} available`;
      }

      document.getElementById('productNameInput').addEventListener('input', (event) => {
        document.getElementById('productPreviewName').textContent =
          event.target.value || 'Product name';
      });
      document.getElementById('productSpecificationInput').addEventListener('input', (event) => {
        document.getElementById('productPreviewSpecification').textContent =
          event.target.value || 'Product specification';
      });
      document.getElementById('productPriceInput').addEventListener('input', (event) => {
        const amount = Number(event.target.value);
        document.getElementById('productPreviewPrice').textContent =
          `₱${Number.isFinite(amount) ? amount.toLocaleString('en-PH', {
            minimumFractionDigits: 2,
            maximumFractionDigits: 2
          }) : '0.00'}`;
      });
      document.getElementById('productUnitInput').addEventListener('change', (event) => {
        const abbreviation = event.target.selectedOptions[0].dataset.abbreviation || '';
        document.getElementById('productPreviewUnit').textContent =
          abbreviation ? `/ ${abbreviation}` : '';
      });
      document.getElementById('productStatusInput').addEventListener('change', (event) => {
        const status = event.target.value;
        const statusPill = document.querySelector('.owner-product-status-pill');
        statusPill.textContent = status.charAt(0).toUpperCase() + status.slice(1);
        statusPill.className = `owner-product-status-pill is-${status}`;
      });
      form.elements.stock_quantity.addEventListener('input', setAvailability);
      form.elements.low_stock_threshold.addEventListener('input', setAvailability);

      imageInput.addEventListener('change', () => {
        const imageFile = imageInput.files[0];
        if (!imageFile) return;
        if (temporaryImageUrl) URL.revokeObjectURL(temporaryImageUrl);
        temporaryImageUrl = URL.createObjectURL(imageFile);
        removeImageInput.value = '0';
        showProductImage(temporaryImageUrl);
        updateImageActions();
      });
      imageActionButton.addEventListener('click', () => {
        if (temporaryImageUrl) {
          imageInput.value = '';
          URL.revokeObjectURL(temporaryImageUrl);
          temporaryImageUrl = '';
        } else if (originalImage) {
          originalImageRemoved = !originalImageRemoved;
        }
        removeImageInput.value = originalImageRemoved ? '1' : '0';
        if (originalImage && !originalImageRemoved) {
          showProductImage(originalImage);
        } else {
          hideProductImage();
        }
        updateImageActions();
      });

      updateImageActions();
    };
    document.addEventListener("staff:content-updated", initializeProductForm);
    initializeProductForm();
