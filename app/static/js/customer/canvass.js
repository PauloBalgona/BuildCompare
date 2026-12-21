const initializeCanvassInteractions = () => {
  const dialogs = [...document.querySelectorAll("dialog.canvass-dialog")];

  function showDialog(dialog) {
    if (!dialog) return;
    dialogs.forEach((openDialog) => {
      if (openDialog !== dialog && openDialog.open) {
        openDialog.close();
      }
    });
    if (dialog.open) {
      dialog.close();
    }
    if (typeof dialog.showModal === "function") {
      dialog.showModal();
    } else {
      dialog.setAttribute("open", "");
    }
  }

  document.querySelectorAll("[data-open-dialog]").forEach((button) => {
    if (button.dataset.canvassDialogInitialized === "true") return;
    button.addEventListener("click", () => {
      showDialog(document.getElementById(button.dataset.openDialog));
    });
    button.dataset.canvassDialogInitialized = "true";
  });

  dialogs.forEach((dialog) => {
    if (dialog.dataset.canvassDialogInitialized !== "true") {
      dialog.querySelectorAll("[data-close-dialog]").forEach((button) => {
        button.addEventListener("click", () => dialog.close());
      });
      dialog.addEventListener("click", (event) => {
        if (event.target === dialog) dialog.close();
      });
      dialog.dataset.canvassDialogInitialized = "true";
    }
    if (dialog.hasAttribute("open")) {
      showDialog(dialog);
    }
  });

  document.querySelectorAll("[data-canvass-quantity]").forEach((control) => {
    if (control.dataset.quantityInitialized === "true") return;
    const input = control.querySelector('input[type="number"]');
    const decrement = control.querySelector('[data-quantity-step="-1"]');
    const increment = control.querySelector('[data-quantity-step="1"]');
    if (!input || !decrement || !increment) return;

    const minimum = Number(input.min) || 1;
    const maximum = Number(input.max) || 1000000;
    const catalogRow = control.closest("[data-canvass-catalog-row]");
    const checkbox = catalogRow
      ? catalogRow.querySelector("[data-material-checkbox]")
      : null;

    function updateButtons() {
      const quantity = Number(input.value);
      decrement.disabled = !Number.isSafeInteger(quantity) || quantity <= minimum;
      increment.disabled = !Number.isSafeInteger(quantity) || quantity >= maximum;
    }

    function updateQuantity(quantity) {
      const nextQuantity = Math.min(maximum, Math.max(minimum, quantity));
      input.value = String(nextQuantity);
      updateButtons();
      updateSelectionSummary();
    }

    function updateSelectionSummary() {
      const selectedRows = [
        ...document.querySelectorAll("[data-canvass-catalog-row]"),
      ].filter((row) => {
        const rowCheckbox = row.querySelector("[data-material-checkbox]");
        return rowCheckbox && rowCheckbox.checked;
      });
      const totalQuantity = selectedRows.reduce((total, row) => {
        const quantityInput = row.querySelector('input[type="number"]');
        return total + (quantityInput ? Number(quantityInput.value) || 0 : 0);
      }, 0);
      const selectedCount = document.querySelector("[data-selected-count]");
      const quantityCount = document.querySelector("[data-selected-quantity]");
      if (selectedCount) selectedCount.textContent = String(selectedRows.length);
      if (quantityCount) quantityCount.textContent = String(totalQuantity);
    }

    control.addEventListener("click", (event) => {
      if (!(event.target instanceof Element)) return;
      const button = event.target.closest("[data-quantity-step]");
      if (!button || button.disabled) return;
      updateQuantity(Number(input.value) + Number(button.dataset.quantityStep));
    });
    input.addEventListener("change", () => {
      const quantity = Number(input.value);
      updateQuantity(Number.isSafeInteger(quantity) ? quantity : minimum);
    });
    checkbox?.addEventListener("change", updateSelectionSummary);
    control.dataset.quantityInitialized = "true";
    updateQuantity(Number(input.value) || minimum);
  });

  const importForm = document.querySelector("[data-canvass-import-form]");
  const fileInput = importForm?.querySelector("#canvassImportFile");
  const uploadZone = importForm?.querySelector(".canvass-upload-zone");
  const fileStatus = document.querySelector("#canvassImportFileStatus");
  if (importForm && importForm.dataset.canvassImportInitialized !== "true") {
    const uploadFilename = uploadZone?.querySelector("[data-upload-filename]");
    const uploadAction = uploadZone?.querySelector("[data-upload-action]");
    const uploadHint = uploadZone?.querySelector("[data-upload-hint]");
    const defaultUploadPrompt = uploadFilename?.textContent || "Drop your file here or";
    const defaultUploadHint = uploadHint?.textContent || "";

    fileInput?.addEventListener("change", () => {
      const selectedFile = fileInput.files?.[0];
      uploadZone?.classList.toggle("is-selected", Boolean(selectedFile));
      if (uploadFilename) {
        uploadFilename.textContent = selectedFile
          ? selectedFile.name
          : defaultUploadPrompt;
      }
      if (uploadAction) uploadAction.hidden = Boolean(selectedFile);
      if (uploadHint) {
        uploadHint.textContent = selectedFile
          ? "File selected and ready for review"
          : defaultUploadHint;
      }
      if (fileStatus) {
        fileStatus.classList.toggle("is-selected", Boolean(selectedFile));
        fileStatus.textContent = selectedFile
          ? "File ready to review. Nothing is added until you confirm the import."
          : "No file selected. Materials will be previewed before importing.";
      }
    });
    importForm.addEventListener("submit", () => {
      importForm.setAttribute("aria-busy", "true");
      if (fileStatus) {
        fileStatus.textContent =
          importForm.dataset.processingMessage || "Processing your materials...";
      }
      const submitButton = importForm.querySelector(
        "[data-canvass-import-submit]",
      );
      if (submitButton instanceof HTMLButtonElement) {
        submitButton.disabled = true;
        submitButton.textContent =
          submitButton.dataset.processingLabel || "Processing...";
      }
    });
    importForm.dataset.canvassImportInitialized = "true";
  }

  if (fileInput && uploadZone && uploadZone.dataset.dropInitialized !== "true") {
    uploadZone.addEventListener("dragenter", (event) => {
      event.preventDefault();
      uploadZone.classList.add("is-dragging");
    });
    uploadZone.addEventListener("dragover", (event) => {
      event.preventDefault();
      if (event.dataTransfer) event.dataTransfer.dropEffect = "copy";
      uploadZone.classList.add("is-dragging");
    });
    uploadZone.addEventListener("dragleave", (event) => {
      if (
        event.relatedTarget instanceof Node &&
        uploadZone.contains(event.relatedTarget)
      ) {
        return;
      }
      uploadZone.classList.remove("is-dragging");
    });
    uploadZone.addEventListener("drop", (event) => {
      event.preventDefault();
      uploadZone.classList.remove("is-dragging");
      const droppedFile = event.dataTransfer?.files?.[0];
      if (!droppedFile) return;

      const transfer = new DataTransfer();
      transfer.items.add(droppedFile);
      fileInput.files = transfer.files;
      fileInput.dispatchEvent(new Event("change", { bubbles: true }));
    });
    uploadZone.dataset.dropInitialized = "true";
  }
};

initializeCanvassInteractions();
document.addEventListener("customer:content-updated", initializeCanvassInteractions);
