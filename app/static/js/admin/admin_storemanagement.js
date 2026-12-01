function initializeStoreManagement() {
  const configEl = document.getElementById("smConfig");
  const csrfToken = configEl ? configEl.dataset.csrfToken : "";

  const filterForm = document.getElementById("smFilterForm");
  const tabInput = document.getElementById("smTabInput");
  const pageInput = document.getElementById("smPageInput");
  const searchInput = document.getElementById("smSearchInput");
  const locationSelect = document.getElementById("smLocationSelect");
  const dateSelect = document.getElementById("smDateSelect");

  const remarksInput = document.getElementById("smReviewRemarks");
  const approveTriggerBtn = document.getElementById("smApproveTriggerBtn");
  const rejectTriggerBtn = document.getElementById("smRejectTriggerBtn");

  const approveModal = document.getElementById("smApproveModal");
  const rejectModal = document.getElementById("smRejectModal");
  const rejectError = document.getElementById("smRejectError");

  const disableModal = document.getElementById("smDisableModal");
  const disableOwnerEl = document.getElementById("smDisableOwnerName");
  const disableErrorEl = document.getElementById("smDisableError");
  const cancelDisableBtn = document.getElementById("smCancelDisableBtn");
  const confirmDisableBtn = document.getElementById("smConfirmDisableBtn");

  const docModal = document.getElementById("smDocModal");
  const docModalTitle = document.getElementById("smDocModalTitle");
  const docModalSubtitle = document.getElementById("smDocModalSubtitle");
  const docModalBody = document.getElementById("smDocModalBody");

  const viewStoreModal = document.getElementById("smStoreViewModal");
  const viewStoreTitle = document.getElementById("smViewStoreTitle");
  const viewStoreDetails = document.getElementById("smViewStoreDetails");

  let activeAppId = approveTriggerBtn ? approveTriggerBtn.dataset.appId : null;
  let activeStoreName =
    document.getElementById("smReviewStoreName")?.textContent?.trim() || "this store";
  let requireRemarksForReject = true;

  function submitFilters(resetPage = true) {
    if (!filterForm) return;
    if (resetPage && pageInput) pageInput.value = "1";
    if (window.adminLiveRefreshPage) {
      const target = new URL(filterForm.action, window.location.href);
      target.search = new URLSearchParams(new FormData(filterForm)).toString();
      window.adminLiveRefreshPage(target.href, true).catch((error) => {
        console.error(error);
        filterForm.submit();
      });
      return;
    }
    filterForm.submit();
  }

  filterForm?.addEventListener("submit", (event) => {
    event.preventDefault();
    submitFilters(false);
  });

  document.querySelectorAll(".bc-sm-tab").forEach((tabBtn) => {
    tabBtn.addEventListener("click", () => {
      if (tabInput) tabInput.value = tabBtn.dataset.tab || "pending";
      submitFilters(true);
    });
  });

  [locationSelect, dateSelect].forEach((sel) => {
    sel?.addEventListener("change", () => submitFilters(true));
  });

  let searchTimer = null;
  searchInput?.addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => submitFilters(true), 300);
  });

  document.querySelectorAll(".js-sm-page-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (btn.disabled || !pageInput) return;
      pageInput.value = btn.dataset.page || "1";
      submitFilters(false);
    });
  });

  function selectRow(row) {
    if (!row || !document.getElementById("smReviewPanel")) return;
    document
      .querySelectorAll(".js-sm-row")
      .forEach((r) => r.classList.remove("is-selected"));
    row.classList.add("is-selected");

    activeAppId = row.dataset.appId;
    activeStoreName = row.dataset.storeName || "this store";

    if (approveTriggerBtn) approveTriggerBtn.dataset.appId = activeAppId;
    if (rejectTriggerBtn) rejectTriggerBtn.dataset.appId = activeAppId;

    document.getElementById("smReviewStoreName").textContent = row.dataset.storeName || "";
    document.getElementById("smReviewMeta").textContent =
      `${row.dataset.appCode || ""} · Applied ${row.dataset.applied || ""}`;
    document.getElementById("smReviewOwner").textContent = row.dataset.owner || "—";
    document.getElementById("smReviewPhone").textContent = row.dataset.phone || "—";
    document.getElementById("smReviewEmail").textContent = row.dataset.email || "—";
    document.getElementById("smReviewAddress").textContent = row.dataset.address || "—";
    if (remarksInput) remarksInput.value = row.dataset.remarks || "";

    const syncDocBtn = (btnId, metaId, url, available, meta) => {
      const btnEl = document.getElementById(btnId);
      const metaEl = document.getElementById(metaId);
      if (btnEl) {
        btnEl.dataset.docUrl = url || "";
        btnEl.dataset.docAvailable = available || "0";
        btnEl.dataset.docMeta = meta || "";
        btnEl.classList.toggle("is-missing", available !== "1");
      }
      if (metaEl) {
        metaEl.textContent = `${meta || (available === "1" ? "File" : "Not uploaded")} ↗`;
      }
    };

    syncDocBtn(
      "smDocPermit",
      "smDocPermitMeta",
      row.dataset.docPermitUrl,
      row.dataset.docPermitAvailable,
      row.dataset.docPermitMeta
    );
    syncDocBtn(
      "smDocDti",
      "smDocDtiMeta",
      row.dataset.docDtiUrl,
      row.dataset.docDtiAvailable,
      row.dataset.docDtiMeta
    );
    syncDocBtn(
      "smDocBir",
      "smDocBirMeta",
      row.dataset.docBirUrl,
      row.dataset.docBirAvailable,
      row.dataset.docBirMeta
    );
  }

  document.querySelectorAll(".js-sm-row").forEach((row) => {
    row.addEventListener("click", (e) => {
      if (e.target.closest("a, button, select")) return;
      selectRow(row);
    });
  });

  document.querySelectorAll(".js-review-btn").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const row = btn.closest(".js-sm-row");
      selectRow(row);
    });
  });

  // Document Preview Handler
  document.querySelectorAll(".js-doc-preview-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      if (!docModal || !docModalBody) return;
      const label = btn.dataset.docLabel || "Document";
      const url = (btn.dataset.docUrl || "").trim();
      const available = btn.dataset.docAvailable === "1";
      const meta = (btn.dataset.docMeta || "").toLowerCase();

      docModalTitle.textContent = label;
      docModalSubtitle.textContent = activeStoreName;

      if (!available || !url) {
        docModalBody.innerHTML =
          `<p class="bc-sm-confirm-desc">No ${label.toLowerCase()} uploaded yet in the database.</p>`;
        docModal.hidden = false;
        return;
      }

      const isPdf = /\.pdf($|\?)/i.test(url) || meta.includes("pdf");
      if (isPdf) {
        docModalBody.innerHTML =
          `<iframe src="${url}" class="bc-sm-doc-frame" title="${label}"></iframe>`;
        docModal.hidden = false;
        return;
      }

      docModalBody.innerHTML = `<p class="bc-sm-confirm-desc">Loading ${label.toLowerCase()}...</p>`;
      docModal.hidden = false;

      const img = document.createElement("img");
      img.alt = label;
      img.className = "bc-sm-doc-img";
      img.onload = () => {
        docModalBody.innerHTML = "";
        docModalBody.appendChild(img);
      };
      img.onerror = () => {
        docModalBody.innerHTML =
          `<p class="bc-sm-confirm-desc">Unable to load ${label.toLowerCase()}. Check if the uploaded file exists and the document route returns the image.</p>`;
      };
      img.src = url;
    });
  });

  document.getElementById("smCloseDocBtn")?.addEventListener("click", () => {
    if (docModal) docModal.hidden = true;
    if (docModalBody) docModalBody.innerHTML = "";
  });

  // View Store Modal
  document.querySelectorAll(".js-view-store-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const row = btn.closest(".js-sm-row");
      if (!row || !viewStoreModal) return;
      viewStoreTitle.textContent = row.dataset.storeName || "Store Details";
      viewStoreDetails.textContent =
        `Owner: ${row.dataset.owner || "—"} | Contact: ${row.dataset.phone || "—"} (${row.dataset.email || "—"}) | ` +
        `Address: ${row.dataset.address || row.dataset.location || "—"} | Applied: ${row.dataset.applied || "—"}`;
      viewStoreModal.hidden = false;
    });
  });

  document.getElementById("smCloseViewStoreBtn")?.addEventListener("click", () => {
    if (viewStoreModal) viewStoreModal.hidden = true;
  });

  // Disable Store Modal from Approved Tab
  document.querySelectorAll(".js-disable-store-btn").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.preventDefault();
      e.stopPropagation();

      const row = btn.closest(".js-sm-row");
      activeAppId = (btn.dataset.appId || row?.dataset.appId || "").trim();
      activeStoreName = (btn.dataset.storeName || row?.dataset.storeName || "this store").trim();
      const ownerName = (
        btn.dataset.ownerName ||
        row?.dataset.owner ||
        activeStoreName ||
        "this"
      ).trim();

      if (disableModal) {
        if (disableOwnerEl) disableOwnerEl.textContent = ownerName;
        if (disableErrorEl) {
          disableErrorEl.textContent = "";
          disableErrorEl.hidden = true;
        }
        if (confirmDisableBtn) confirmDisableBtn.disabled = false;
        disableModal.hidden = false;
        return;
      }

      if (!rejectModal) return;
      requireRemarksForReject = false;
      document.getElementById("smRejectTitle").textContent = "Disable Account?";
      document.getElementById("smRejectDesc").innerHTML =
        `Are you sure you want to reject <strong>${ownerName}</strong> account?<br>The store will not be able to access the BuildCompare platform until it is reactivated.`;
      document.getElementById("smRejectStoreName").textContent = activeStoreName;
      if (rejectError) rejectError.hidden = true;
      rejectModal.hidden = false;
    });
  });

  function closeDisableModal() {
    if (disableModal) disableModal.hidden = true;
    if (disableErrorEl) {
      disableErrorEl.textContent = "";
      disableErrorEl.hidden = true;
    }
    if (confirmDisableBtn) confirmDisableBtn.disabled = false;
  }

  cancelDisableBtn?.addEventListener("click", closeDisableModal);
  disableModal?.addEventListener("click", (e) => {
    if (e.target === disableModal) closeDisableModal();
  });

  confirmDisableBtn?.addEventListener("click", async () => {
    if (!activeAppId) return;
    if (confirmDisableBtn) confirmDisableBtn.disabled = true;

    const headers = { "Content-Type": "application/json" };
    if (csrfToken) headers["X-CSRFToken"] = csrfToken;

    try {
      const response = await fetch(
        `/admin/stores/${encodeURIComponent(activeAppId)}/reject`,
        {
          method: "POST",
          headers,
          credentials: "same-origin",
          body: JSON.stringify({ disable: true, remarks: "" }),
        }
      );

      const data = await response.json().catch(() => ({}));
      if (response.ok && data.ok) {
        if (window.adminLiveRefreshPage) {
          await window.adminLiveRefreshPage();
        } else {
          window.location.reload();
        }
      } else {
        if (disableErrorEl) {
          disableErrorEl.textContent =
            data.error || "Unable to disable account. Please verify your session and try again.";
          disableErrorEl.hidden = false;
        }
        if (confirmDisableBtn) confirmDisableBtn.disabled = false;
      }
    } catch (_) {
      if (disableErrorEl) {
        disableErrorEl.textContent = "Network error while disabling account.";
        disableErrorEl.hidden = false;
      }
      if (confirmDisableBtn) confirmDisableBtn.disabled = false;
    }
  });

  // Approve Modal
  approveTriggerBtn?.addEventListener("click", () => {
    if (!activeAppId || !approveModal) return;
    document.getElementById("smApproveStoreName").textContent = activeStoreName;
    approveModal.hidden = false;
  });

  document.getElementById("smCancelApproveBtn")?.addEventListener("click", () => {
    if (approveModal) approveModal.hidden = true;
  });

  // Reject Modal (Pending tab)
  rejectTriggerBtn?.addEventListener("click", () => {
    if (!activeAppId || !rejectModal) return;
    requireRemarksForReject = true;
    activeStoreName =
      document.getElementById("smReviewStoreName")?.textContent?.trim() || "this store";
    document.getElementById("smRejectTitle").textContent = "Reject Store Application?";
    document.getElementById("smRejectDesc").innerHTML =
      `You are about to reject <strong>${activeStoreName}</strong>'s application. Please provide clear remarks explaining the reason for rejection.`;
    if (rejectError) rejectError.hidden = true;
    rejectModal.hidden = false;
  });

  document.getElementById("smCancelRejectBtn")?.addEventListener("click", () => {
    if (rejectModal) rejectModal.hidden = true;
  });

  async function sendDecision(decision) {
    if (!activeAppId) return;
    const remarks = remarksInput ? remarksInput.value.trim() : "";

    if (decision === "reject" && requireRemarksForReject && !remarks) {
      if (rejectError) rejectError.hidden = false;
      return;
    }

    const headers = { "Content-Type": "application/json" };
    if (csrfToken) headers["X-CSRFToken"] = csrfToken;

    const response = await fetch(
      `/admin/stores/${encodeURIComponent(activeAppId)}/${decision}`,
      {
        method: "POST",
        headers,
        credentials: "same-origin",
        body: JSON.stringify({
          remarks,
          disable: decision === "reject" && !requireRemarksForReject,
        }),
      }
    );

    if (response.ok) {
      if (window.adminLiveRefreshPage) {
        await window.adminLiveRefreshPage();
      } else {
        window.location.reload();
      }
    } else {
      alert("Unable to process action. Please verify your session and try again.");
    }
  }

  document.getElementById("smConfirmApproveBtn")?.addEventListener("click", () => {
    sendDecision("approve");
  });

  document.getElementById("smConfirmRejectBtn")?.addEventListener("click", () => {
    sendDecision("reject");
  });
}

document.addEventListener("DOMContentLoaded", initializeStoreManagement);
document.addEventListener("admin:content-updated", initializeStoreManagement);