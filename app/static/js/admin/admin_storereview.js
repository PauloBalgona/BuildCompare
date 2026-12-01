function initializeStoreReview() {
  const root = document.getElementById("bcStoreReviewRoot");
  if (!root || root.dataset.initialized) return;
  root.dataset.initialized = "true";

  const approveUrl = root.dataset.approveUrl || "";
  const rejectUrl = root.dataset.rejectUrl || "";
  const csrfToken = root.dataset.csrfToken || "";
  const backUrl = root.dataset.backUrl || "/admin/stores?tab=pending";

  const remarksInput = document.getElementById("sdRemarksInput");
  const errorMsg = document.getElementById("sdErrorMsg");

  const docModal = document.getElementById("sdDocModal");
  const docModalTitle = document.getElementById("sdDocModalTitle");
  const docModalBody = document.getElementById("sdDocModalBody");
  const closeDocModal = document.getElementById("sdCloseDocModal");
  const viewAllDocsBtn = document.getElementById("sdViewAllDocsBtn");

  const rejectBtn = document.getElementById("sdRejectBtn");
  const rejectModal = document.getElementById("sdRejectModal");
  const cancelReject = document.getElementById("sdCancelReject");
  const confirmReject = document.getElementById("sdConfirmReject");

  const approveBtn = document.getElementById("sdApproveBtn");
  const approveModal = document.getElementById("sdApproveModal");
  const cancelApprove = document.getElementById("sdCancelApprove");
  const confirmApprove = document.getElementById("sdConfirmApprove");

  function showError(msg) {
    if (!errorMsg) return;
    if (!msg) {
      errorMsg.textContent = "";
      errorMsg.hidden = true;
      return;
    }
    errorMsg.textContent = msg;
    errorMsg.hidden = false;
  }

  function openModal(el) {
    if (el) el.hidden = false;
  }

  function closeModal(el) {
    if (el) el.hidden = true;
  }

  function openDocumentPreview(url, title, isPdf) {
    if (!url || !docModal || !docModalBody) return;
    if (docModalTitle) docModalTitle.textContent = title || "Document Preview";
    if (isPdf) {
      docModalBody.innerHTML = `<iframe src="${url}" title="${title}"></iframe>`;
    } else {
      docModalBody.innerHTML = `<img src="${url}" alt="${title}" />`;
    }
    openModal(docModal);
  }

  document.querySelectorAll(".js-doc-item").forEach((item) => {
    item.addEventListener("click", () => {
      openDocumentPreview(
        item.dataset.docUrl || "",
        item.dataset.docTitle || "Business Permit Preview",
        item.dataset.docIsPdf === "1"
      );
    });
  });

  if (viewAllDocsBtn) {
    viewAllDocsBtn.addEventListener("click", () => {
      openDocumentPreview(
        viewAllDocsBtn.dataset.docUrl || "",
        viewAllDocsBtn.dataset.docTitle || "Business Permit Preview",
        viewAllDocsBtn.dataset.docIsPdf === "1"
      );
    });
  }

  if (closeDocModal) {
    closeDocModal.addEventListener("click", () => {
      if (docModalBody) docModalBody.innerHTML = "";
      closeModal(docModal);
    });
  }

  if (rejectBtn) {
    rejectBtn.addEventListener("click", () => {
      const remarks = (remarksInput ? remarksInput.value : "").trim();
      if (!remarks) {
        showError("Pakilagyan muna ng review remarks bago i-reject ang application.");
        if (remarksInput) remarksInput.focus();
        return;
      }
      showError("");
      openModal(rejectModal);
    });
  }

  if (cancelReject) {
    cancelReject.addEventListener("click", () => closeModal(rejectModal));
  }

  if (approveBtn) {
    approveBtn.addEventListener("click", () => {
      showError("");
      openModal(approveModal);
    });
  }

  if (cancelApprove) {
    cancelApprove.addEventListener("click", () => closeModal(approveModal));
  }

  async function postDecision(url, remarks, btn) {
    if (!url) return;
    if (btn) btn.disabled = true;
    showError("");

    const headers = { "Content-Type": "application/json" };
    if (csrfToken) headers["X-CSRFToken"] = csrfToken;

    try {
      const res = await fetch(url, {
        method: "POST",
        headers,
        body: JSON.stringify({ remarks }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.ok) {
        showError(data.error || "Hindi na-save ang desisyon. Subukan ulit.");
        if (btn) btn.disabled = false;
        return;
      }
      if (window.adminLiveRefreshPage) {
        try {
          const refreshed = await window.adminLiveRefreshPage(backUrl, true);
          if (refreshed) return;
        } catch (error) {
          console.error("Could not refresh the store review page.", error);
        }
      }
      window.location.assign(backUrl);
    } catch (_) {
      showError("Network error habang sine-save ang desisyon.");
      if (btn) btn.disabled = false;
    }
  }

  if (confirmReject) {
    confirmReject.addEventListener("click", () => {
      const remarks = (remarksInput ? remarksInput.value : "").trim();
      closeModal(rejectModal);
      postDecision(rejectUrl, remarks, confirmReject);
    });
  }

  if (confirmApprove) {
    confirmApprove.addEventListener("click", () => {
      const remarks = (remarksInput ? remarksInput.value : "").trim();
      closeModal(approveModal);
      postDecision(approveUrl, remarks, confirmApprove);
    });
  }
}

document.addEventListener("DOMContentLoaded", initializeStoreReview);
document.addEventListener("admin:content-updated", initializeStoreReview);