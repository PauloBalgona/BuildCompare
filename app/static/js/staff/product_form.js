    const searchableSelectConfig = {
      category_id: {
        label: 'categories',
        placeholder: 'Search categories...',
      },
      classification_id: {
        label: 'classifications',
        placeholder: 'Search classifications...',
      },
      measurement_unit_id: {
        label: 'measurement units',
        placeholder: 'Search measurement units...',
      },
    };

    const initializeSearchableSelect = (select) => {
      if (select.dataset.searchableEnhanced === 'true') return;

      const config = searchableSelectConfig[select.name];
      let field = select.parentElement;
      if (!field) return;

      let label;
      if (field.tagName === 'LABEL') {
        const legacyLabel = field;
        const fieldContainer = document.createElement('div');
        fieldContainer.className = 'owner-product-field';
        label = document.createElement('label');
        const labelContent = legacyLabel.querySelector('span');
        if (labelContent) {
          label.appendChild(labelContent.cloneNode(true));
        } else {
          label.textContent = config?.label || 'Options';
        }
        legacyLabel.parentNode.insertBefore(fieldContainer, legacyLabel);
        fieldContainer.appendChild(label);
        legacyLabel.remove();
        field = fieldContainer;
      } else {
        label = Array.from(field.querySelectorAll('label')).find(
          (candidate) => candidate.htmlFor === select.id
        );
      }

      if (!select.id) {
        select.id = `product${select.name
          .split('_')
          .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
          .join('')}Input`;
      }
      const options = Array.from(select.options).filter(
        (option) => option.value && !option.disabled
      );
      const wasRequired = select.required;
      const categorySelect = select.dataset.categoryFilterSelect
        ? document.getElementById(select.dataset.categoryFilterSelect)
        : null;
      const defaultPlaceholder =
        select.dataset.searchPlaceholder ||
        config?.placeholder ||
        'Search or choose an option';
      const wrapper = document.createElement('div');
      wrapper.className = 'owner-searchable-select is-enhanced';
      const control = document.createElement('div');
      control.className = 'owner-searchable-select-control';
      const input = document.createElement('input');
      const toggle = document.createElement('button');
      const listbox = document.createElement('div');
      const emptyState = document.createElement('p');
      const inputId =
        select.dataset.searchInputId || `${select.id}Search`;
      const listboxId = `${inputId}Options`;
      const fieldName =
        select.dataset.searchLabel || config?.label || 'options';
      const requiredIndicator = field.querySelector(
        '[data-required-indicator]'
      );
      const optionalIndicator = field.querySelector(
        '[data-optional-indicator]'
      );
      let activeIndex = -1;
      let suppressFocusOpen = false;

      input.type = 'search';
      input.id = inputId;
      input.className = 'owner-searchable-select-input';
      input.placeholder = defaultPlaceholder;
      input.autocomplete = 'off';
      input.required = wasRequired;
      input.setAttribute('role', 'combobox');
      input.setAttribute('aria-haspopup', 'listbox');
      input.setAttribute('aria-autocomplete', 'list');
      input.setAttribute('aria-expanded', 'false');
      input.setAttribute('aria-controls', listboxId);
      input.setAttribute('aria-label', fieldName);

      toggle.type = 'button';
      toggle.className = 'owner-searchable-select-toggle';
      toggle.setAttribute('aria-haspopup', 'listbox');
      toggle.setAttribute('aria-label', `Show ${fieldName} options`);
      toggle.setAttribute('aria-controls', listboxId);
      toggle.setAttribute('aria-expanded', 'false');
      toggle.innerHTML = '<span aria-hidden="true"></span>';

      listbox.id = listboxId;
      listbox.className = 'owner-searchable-select-options';
      listbox.setAttribute('role', 'listbox');
      listbox.setAttribute('aria-label', `${fieldName} options`);
      emptyState.className = 'owner-searchable-select-empty';
      emptyState.setAttribute('role', 'status');
      emptyState.textContent = 'No matching options.';
      emptyState.hidden = true;

      control.append(input, toggle);
      listbox.appendChild(emptyState);
      wrapper.append(control, listbox, select);
      field.appendChild(wrapper);
      select.classList.add('owner-searchable-select-native');
      select.required = false;
      select.tabIndex = -1;
      select.setAttribute('aria-hidden', 'true');
      select.dataset.searchableEnhanced = 'true';
      if (label) label.htmlFor = inputId;

      const optionButtons = options.map((option, index) => {
        const button = document.createElement('button');
        button.type = 'button';
        button.id = `${inputId}Option${index}`;
        button.className = 'owner-searchable-select-option';
        button.setAttribute('role', 'option');
        button.setAttribute('aria-selected', 'false');
        button.textContent = option.textContent.trim();
        button.addEventListener('click', () => {
          select.value = option.value;
          input.value = option.textContent.trim();
          input.setCustomValidity('');
          select.dispatchEvent(new Event('change', { bubbles: true }));
          closeOptions(false);
          suppressFocusOpen = true;
          input.focus({ preventScroll: true });
          suppressFocusOpen = false;
        });
        listbox.appendChild(button);
        return button;
      });

      const matchingOptions = () =>
        optionButtons.filter((button) => !button.hidden);

      const setActiveOption = (index) => {
        const visibleOptions = matchingOptions();
        if (!visibleOptions.length) {
          activeIndex = -1;
          input.removeAttribute('aria-activedescendant');
          return;
        }
        activeIndex = Math.max(0, Math.min(index, visibleOptions.length - 1));
        const activeOption = visibleOptions[activeIndex];
        optionButtons.forEach((button) => {
          button.classList.toggle('is-active', button === activeOption);
        });
        input.setAttribute('aria-activedescendant', activeOption.id);
        activeOption.scrollIntoView({ block: 'nearest' });
      };

      const filterOptions = (query) => {
        const normalizedQuery = query.trim().toLocaleLowerCase();
        let visibleCount = 0;
        options.forEach((option, index) => {
          const optionCategoryIds = (option.dataset.categoryIds || '')
            .split(',')
            .filter(Boolean);
          const categoryMatches =
            !categorySelect ||
            (categorySelect.value &&
              optionCategoryIds.includes(categorySelect.value));
          const matches =
            categoryMatches &&
            option.textContent
              .trim()
              .toLocaleLowerCase()
              .includes(normalizedQuery);
          optionButtons[index].hidden = !matches;
          optionButtons[index].setAttribute(
            'aria-selected',
            String(option.value === select.value)
          );
          visibleCount += Number(matches);
        });
        emptyState.hidden = visibleCount > 0;
        activeIndex = -1;
        input.removeAttribute('aria-activedescendant');
        optionButtons.forEach((button) => button.classList.remove('is-active'));
      };

      const updateCategoryOptions = () => {
        if (!categorySelect) return;
        const categoryId = categorySelect.value;
        const matchingCategoryOptions = options.filter((option) =>
          (option.dataset.categoryIds || '')
            .split(',')
            .includes(categoryId)
        );
        if (
          select.value &&
          !matchingCategoryOptions.some((option) => option.value === select.value)
        ) {
          select.value = '';
          input.value = '';
          input.setCustomValidity('');
          select.dispatchEvent(new Event('change', { bubbles: true }));
        }
        input.disabled = !categoryId || matchingCategoryOptions.length === 0;
        toggle.disabled = input.disabled;
        const isRequired = wasRequired && matchingCategoryOptions.length > 0;
        input.required = isRequired;
        if (requiredIndicator) requiredIndicator.hidden = !isRequired;
        if (optionalIndicator) optionalIndicator.hidden = isRequired;
        input.placeholder = !categoryId
          ? 'Choose a category first...'
          : matchingCategoryOptions.length === 0
            ? 'No options for this category'
            : defaultPlaceholder;
        filterOptions(input.value);
      };

      const closeOptions = (restoreSelection = true) => {
        wrapper.classList.remove('is-open');
        input.setAttribute('aria-expanded', 'false');
        toggle.setAttribute('aria-expanded', 'false');
        activeIndex = -1;
        input.removeAttribute('aria-activedescendant');
        optionButtons.forEach((button) => button.classList.remove('is-active'));
        if (restoreSelection) {
          const selectedOption = select.selectedOptions[0];
          input.value = select.value ? selectedOption.textContent.trim() : '';
          input.setCustomValidity('');
        }
      };

      const openOptions = () => {
        wrapper.classList.add('is-open');
        input.setAttribute('aria-expanded', 'true');
        toggle.setAttribute('aria-expanded', 'true');
        input.value = '';
        filterOptions('');
        input.focus({ preventScroll: true });
      };

      const syncSelection = () => {
        const selectedOption = select.selectedOptions[0];
        input.value = select.value ? selectedOption.textContent.trim() : '';
        input.setCustomValidity('');
        filterOptions('');
      };

      syncSelection();
      if (categorySelect) {
        updateCategoryOptions();
        categorySelect.addEventListener('change', updateCategoryOptions);
      } else {
        input.disabled = options.length === 0;
        toggle.disabled = options.length === 0;
      }

      input.addEventListener('focus', () => {
        if (
          !suppressFocusOpen &&
          !wrapper.classList.contains('is-open') &&
          !input.disabled
        ) {
          openOptions();
        }
      });
      input.addEventListener('click', () => {
        if (!wrapper.classList.contains('is-open') && !input.disabled) {
          openOptions();
        }
      });
      input.addEventListener('input', () => {
        input.setCustomValidity(
          input.value.trim() ? 'Choose an option from the list.' : ''
        );
        filterOptions(input.value);
      });
      input.addEventListener('keydown', (event) => {
        if (event.key === 'ArrowDown') {
          event.preventDefault();
          if (!wrapper.classList.contains('is-open')) openOptions();
          setActiveOption(activeIndex + 1);
        } else if (event.key === 'ArrowUp') {
          event.preventDefault();
          if (!wrapper.classList.contains('is-open')) openOptions();
          setActiveOption(activeIndex < 0 ? 0 : activeIndex - 1);
        } else if (
          event.key === 'Enter' &&
          wrapper.classList.contains('is-open')
        ) {
          const visibleOptions = matchingOptions();
          const selectedOption =
            visibleOptions[activeIndex] ||
            (visibleOptions.length === 1 ? visibleOptions[0] : null);
          if (selectedOption) {
            event.preventDefault();
            selectedOption.click();
          }
        } else if (
          event.key === 'Escape' &&
          wrapper.classList.contains('is-open')
        ) {
          event.preventDefault();
          closeOptions(Boolean(select.value));
        }
      });
      wrapper.addEventListener('focusout', (event) => {
        if (!wrapper.contains(event.relatedTarget)) {
          closeOptions(Boolean(select.value));
        }
      });
      toggle.addEventListener('click', () => {
        if (wrapper.classList.contains('is-open')) {
          closeOptions(Boolean(select.value));
        } else {
          openOptions();
        }
      });
      select.addEventListener('change', syncSelection);
      document.addEventListener('pointerdown', (event) => {
        if (
          wrapper.classList.contains('is-open') &&
          !wrapper.contains(event.target)
        ) {
          closeOptions(Boolean(select.value));
        }
      });
    };

    const initializeProductForm = () => {
      const form = document.getElementById('ownerProductForm');
      if (!form) return;
      form
        .querySelectorAll(
          '[data-searchable-select], select[name="category_id"], select[name="classification_id"], select[name="measurement_unit_id"]'
        )
        .forEach(initializeSearchableSelect);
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
