  (() => {
    const initializeCatalogDialogs = () => {
      const dialogs = Array.from(document.querySelectorAll('[data-catalog-dialog]'));
      if (!dialogs.length) return;

      document.querySelectorAll('[data-open-catalog-dialog]').forEach((trigger) => {
        trigger.addEventListener('click', (event) => {
          const dialogId = `${trigger.dataset.openCatalogDialog}Dialog`;
          const dialog = document.getElementById(dialogId);
          if (!dialog) return;
          if (!dialog.open) dialog.showModal();
        });
      });

      dialogs.forEach((dialog) => {
        const cancelLink = dialog.querySelector('[data-close-category-dialog]');
        if (cancelLink) {
          cancelLink.addEventListener('click', (event) => {
            event.preventDefault();
            dialog.close();
          });
        }

        dialog.addEventListener('click', (event) => {
          if (event.target === dialog) dialog.close();
        });

        dialog.addEventListener('close', () => {
          window.history.replaceState({}, '', dialog.dataset.returnUrl);
        });

        if (dialog.dataset.autoOpen === 'true') dialog.showModal();
      });
    };

    document.addEventListener("staff:content-updated", initializeCatalogDialogs);
    initializeCatalogDialogs();
  })();
