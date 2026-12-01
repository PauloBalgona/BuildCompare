document.addEventListener("DOMContentLoaded", () => {
  const form = document.getElementById("umFilterForm");
  const tabInput = document.getElementById("umTabInput");
  const pageInput = document.getElementById("umPageInput");
  const searchInput = document.getElementById("umSearchInput");
  const roleSelect = document.getElementById("umRoleSelect");
  const statusSelect = document.getElementById("umStatusSelect");
  const sortSelect = document.getElementById("umSortSelect");
  const tabs = document.querySelectorAll(".bc-um-tab");
  const pageButtons = document.querySelectorAll(".js-page-btn");
  const roleSelects = document.querySelectorAll(".bc-um-role-select");
  const statusButtons = document.querySelectorAll(".js-toggle-status");
  const csrfToken = document.getElementById("umConfig")?.dataset.csrfToken || "";

  // Disable modal elements
  const disableModal = document.getElementById("umDisableModal");
  const disableUserNameEl = document.getElementById("umDisableUserName");
  const cancelDisableBtn = document.getElementById("umCancelDisableBtn");
  const confirmDisableBtn = document.getElementById("umConfirmDisableBtn");

  // Activate modal elements
  const activateModal = document.getElementById("umActivateModal");
  const activateUserNameEl = document.getElementById("umActivateUserName");
  const cancelActivateBtn = document.getElementById("umCancelActivateBtn");
  const confirmActivateBtn = document.getElementById("umConfirmActivateBtn");

  let pendingStatusChange = null;

  const authHeaders = {
    "Content-Type": "application/json",
    ...(csrfToken ? { "X-CSRFToken": csrfToken } : {}),
  };

  function submitFilters(resetPage = true) {
    if (!form) return;
    if (resetPage && pageInput) {
      pageInput.value = "1";
    }
    form.submit();
  }

  async function sendStatusUpdate(url, targetStatus) {
    const res = await fetch(url, {
      method: "POST",
      headers: authHeaders,
      body: JSON.stringify({ status: targetStatus }),
    });
    if (!res.ok) throw new Error("Failed to update status");
    window.location.reload();
  }

  function openStatusModal({ url, targetStatus, userName }) {
    const isDisable = targetStatus === "inactive";
    const modal = isDisable ? disableModal : activateModal;
    const nameEl = isDisable ? disableUserNameEl : activateUserNameEl;

    if (!modal) {
      sendStatusUpdate(url, targetStatus).catch(console.error);
      return;
    }

    pendingStatusChange = { url, targetStatus, isDisable };
    if (nameEl) {
      nameEl.textContent = userName || "this user";
    }
    modal.hidden = false;
  }

  function closeStatusModals() {
    if (disableModal) disableModal.hidden = true;
    if (activateModal) activateModal.hidden = true;
    pendingStatusChange = null;

    if (confirmDisableBtn) confirmDisableBtn.disabled = false;
    if (cancelDisableBtn) cancelDisableBtn.disabled = false;
    if (confirmActivateBtn) confirmActivateBtn.disabled = false;
    if (cancelActivateBtn) cancelActivateBtn.disabled = false;
  }

  cancelDisableBtn?.addEventListener("click", closeStatusModals);
  cancelActivateBtn?.addEventListener("click", closeStatusModals);

  disableModal?.addEventListener("click", (e) => {
    if (e.target === disableModal) closeStatusModals();
  });

  activateModal?.addEventListener("click", (e) => {
    if (e.target === activateModal) closeStatusModals();
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && pendingStatusChange) {
      closeStatusModals();
    }
  });

  async function handleConfirmStatus() {
    if (!pendingStatusChange) return;
    const { url, targetStatus, isDisable } = pendingStatusChange;

    if (isDisable) {
      if (confirmDisableBtn) confirmDisableBtn.disabled = true;
      if (cancelDisableBtn) cancelDisableBtn.disabled = true;
    } else {
      if (confirmActivateBtn) confirmActivateBtn.disabled = true;
      if (cancelActivateBtn) cancelActivateBtn.disabled = true;
    }

    try {
      await sendStatusUpdate(url, targetStatus);
    } catch (err) {
      console.error(err);
      if (isDisable) {
        if (confirmDisableBtn) confirmDisableBtn.disabled = false;
        if (cancelDisableBtn) cancelDisableBtn.disabled = false;
      } else {
        if (confirmActivateBtn) confirmActivateBtn.disabled = false;
        if (cancelActivateBtn) cancelActivateBtn.disabled = false;
      }
    }
  }

  confirmDisableBtn?.addEventListener("click", handleConfirmStatus);
  confirmActivateBtn?.addEventListener("click", handleConfirmStatus);

  tabs.forEach((tab) => {
    tab.addEventListener("click", () => {
      const selectedTab = tab.dataset.tab || "all";
      if (tabInput) tabInput.value = selectedTab;
      if (roleSelect) roleSelect.value = selectedTab;
      submitFilters(true);
    });
  });

  [roleSelect, statusSelect, sortSelect].forEach((el) => {
    if (el) {
      el.addEventListener("change", () => {
        if (el === roleSelect && tabInput) {
          tabInput.value = el.value;
        }
        submitFilters(true);
      });
    }
  });

  let searchTimer = null;
  if (searchInput) {
    searchInput.addEventListener("input", () => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => {
        submitFilters(true);
      }, 350);
    });
  }

  pageButtons.forEach((btn) => {
    btn.addEventListener("click", () => {
      if (btn.disabled) return;
      const targetPage = parseInt(btn.dataset.page || "1", 10);
      if (targetPage >= 1 && pageInput) {
        pageInput.value = String(targetPage);
        submitFilters(false);
      }
    });
  });

  roleSelects.forEach((select) => {
    select.addEventListener("change", async () => {
      const url = select.dataset.roleUrl;
      const newRole = select.value;
      if (!url) return;

      try {
        const res = await fetch(url, {
          method: "POST",
          headers: authHeaders,
          body: JSON.stringify({ role: newRole }),
        });
        if (!res.ok) throw new Error("Failed to update role");
        window.location.reload();
      } catch (err) {
        console.error(err);
      }
    });
  });

  statusButtons.forEach((btn) => {
    btn.addEventListener("click", () => {
      const url = btn.dataset.statusUrl;
      const targetStatus = btn.dataset.targetStatus;
      const userName = btn.dataset.userName || "this user";
      if (!url || !targetStatus) return;

      openStatusModal({ url, targetStatus, userName });
    });
  });
});