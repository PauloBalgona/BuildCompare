(() => {
    const initializeCategoryCompactForm = () => {
      const imageInput = document.getElementById('categoryImageInput');
      const imagePreview = document.getElementById('categoryImagePreview');
      const imagePlaceholder = document.getElementById('categoryImagePlaceholder');
      const removeImageInput = document.getElementById('removeCategoryImage');
      const removalButton = document.getElementById('toggleCategoryImageRemoval');
      const statusValue = document.getElementById('categoryStatusValue');
      const statusToggle = document.getElementById('categoryStatusToggle');
      const statusLabel = document.getElementById('categoryStatusLabel');
      if (
        !imageInput ||
        !imagePreview ||
        !imagePlaceholder ||
        !removeImageInput ||
        !statusValue ||
        !statusToggle ||
        !statusLabel
      ) {
        return;
      }
      let temporaryImageUrl = '';

      imageInput.addEventListener('change', () => {
        const imageFile = imageInput.files[0];
        if (!imageFile) return;
        if (temporaryImageUrl) URL.revokeObjectURL(temporaryImageUrl);
        temporaryImageUrl = URL.createObjectURL(imageFile);
        imagePreview.src = temporaryImageUrl;
        imagePreview.hidden = false;
        imagePlaceholder.hidden = true;
        removeImageInput.value = '0';
        if (removalButton) removalButton.textContent = 'Remove image';
      });

      statusToggle.addEventListener('change', () => {
        statusValue.value = statusToggle.checked ? 'active' : 'inactive';
        statusLabel.textContent = statusToggle.checked ? 'Active' : 'Inactive';
      });

      if (removalButton) {
        removalButton.addEventListener('click', () => {
          const removing = removeImageInput.value !== '1';
          removeImageInput.value = removing ? '1' : '0';
          removalButton.textContent = removing ? 'Undo remove' : 'Remove image';
          if (temporaryImageUrl) {
            imageInput.value = '';
            URL.revokeObjectURL(temporaryImageUrl);
            temporaryImageUrl = '';
          }
          if (removing) {
            imagePreview.hidden = true;
            imagePlaceholder.hidden = false;
          } else {
            const originalImage = imagePreview.getAttribute('data-original-src');
            if (originalImage) {
              imagePreview.src = originalImage;
              imagePreview.hidden = false;
              imagePlaceholder.hidden = true;
            }
          }
        });
      }
    };

    document.addEventListener("staff:content-updated", initializeCategoryCompactForm);
    initializeCategoryCompactForm();
  })();

(() => {
    const initializeCatalogCompactForm = () => {
      document
        .querySelectorAll('.owner-managed-catalog-form')
        .forEach((form) => {
          if (form.dataset.catalogFormEnhanced === 'true') return;
          const catalogType = form.dataset.catalogType;
          if (!catalogType) return;
          const statusValue = document.getElementById(
            `${catalogType}StatusValue`
          );
          const statusToggle = document.getElementById(
            `${catalogType}StatusToggle`
          );
          const statusLabel = document.getElementById(
            `${catalogType}StatusLabel`
          );
          if (!statusValue || !statusToggle || !statusLabel) return;

          statusToggle.addEventListener('change', () => {
            statusValue.value = statusToggle.checked ? 'active' : 'inactive';
            statusLabel.textContent = statusToggle.checked
              ? 'Active'
              : 'Inactive';
          });

          if (catalogType === 'unit' || catalogType === 'classification') {
            const selectionLabel = form.querySelector(
              `#${catalogType}CategorySelectionLabel`
            );
            const categoryPicker = form.querySelector(
              '.owner-category-picker'
            );
            const categoryOptions = form.querySelectorAll(
              'input[name="category_ids"]'
            );
            if (!selectionLabel) return;
            const updateCategorySelection = () => {
              const selectedNames = Array.from(categoryOptions)
                .filter((option) => option.checked)
                .map((option) =>
                  option.parentElement
                    .querySelector('span')
                    .textContent.trim()
                );
              selectionLabel.textContent =
                selectedNames.join(', ') || 'Select categories';
            };

            categoryOptions.forEach((option) => {
              option.addEventListener('change', () => {
                updateCategorySelection();
                if (categoryPicker) categoryPicker.open = false;
              });
            });
          }
          form.dataset.catalogFormEnhanced = 'true';
        });
    };

    document.addEventListener("staff:content-updated", initializeCatalogCompactForm);
    initializeCatalogCompactForm();
  })();

