document.addEventListener("DOMContentLoaded", () => {
  const liveConfig = () => document.querySelector("[data-admin-live-users]");
  const mainContent = () => document.querySelector(".admin-content");
  let latestUpdatedAt = mainContent()?.dataset.userVersion || "";
  let latestUserId = Number(mainContent()?.dataset.userId || 0);
  let refreshInProgress = false;
  let stateCheckInProgress = false;
  let socketConnected = false;
  let pendingRefresh = false;
  let updateNoticeTimer;

  function setLiveStatus(message, hasError = false) {
    const status = document.querySelector("[data-admin-live-status]");
    if (!status) return;
    status.classList.toggle("is-error", hasError);
    status.querySelector("span").textContent = message;
  }

  function hasUnsavedFormChanges(main) {
    return Array.from(main.querySelectorAll("input, textarea, select")).some(
      (field) => {
        if (field.hasAttribute("data-live-preserve")) return false;
          if (field.type === "file") return Boolean(field.files && field.files.length);
        if (field.type === "checkbox" || field.type === "radio") {
          return field.checked !== field.defaultChecked;
        }
        if (field instanceof HTMLSelectElement) {
          return Array.from(field.options).some(
            (option) => option.selected !== option.defaultSelected
          );
        }
        return field.value !== field.defaultValue;
      }
    );
  }

  function showWorkspaceUpdatedNotice() {
    const notice = document.querySelector("[data-admin-update-notice]");
    if (!notice) return;
    notice.hidden = false;
    window.clearTimeout(updateNoticeTimer);
    updateNoticeTimer = window.setTimeout(() => {
      notice.hidden = true;
    }, 5000);
  }

  async function refreshPage(targetUrl = window.location.href, pushHistory = false) {
    const currentMain = mainContent();
    if (
      refreshInProgress ||
      !currentMain ||
      hasUnsavedFormChanges(currentMain) ||
      Array.from(currentMain.querySelectorAll('[role="dialog"]')).some(
        (dialog) => dialog.getClientRects().length > 0
      )
    ) {
      pendingRefresh = true;
      return false;
    }

    const url = new URL(targetUrl, window.location.href);
    if (url.origin !== window.location.origin) {
      throw new Error("Live updates must stay on the current site.");
    }

    refreshInProgress = true;
    if (currentMain) currentMain.setAttribute("aria-busy", "true");

    try {
      pendingRefresh = false;
      const response = await fetch(url.href, {
        cache: "no-store",
        headers: { "X-Requested-With": "XMLHttpRequest" },
      });
      if (response.redirected) {
        window.location.assign(response.url);
        return false;
      }
      if (!response.ok) throw new Error("Failed to refresh the current page.");

      const nextDocument = new DOMParser().parseFromString(
        await response.text(),
        "text/html"
      );
      const nextMain = nextDocument.querySelector(".admin-content");
      if (!currentMain || !nextMain) {
        throw new Error("The refreshed page is missing its content area.");
      }

      const scrollTop = currentMain.scrollTop;
      const preservedFields = Array.from(
        currentMain.querySelectorAll("input, textarea, select")
      )
        .filter(
          (field) =>
            field === document.activeElement ||
            field.hasAttribute("data-live-preserve")
        )
        .map((field) => ({
          id: field.id,
          name: field.name,
          value: field.value,
          wasFocused: field === document.activeElement,
          selectionStart:
            typeof field.selectionStart === "number" ? field.selectionStart : null,
          selectionEnd:
            typeof field.selectionEnd === "number" ? field.selectionEnd : null,
        }));

      document.dispatchEvent(new Event("admin:before-content-update"));
      currentMain.replaceWith(nextMain);
      nextMain.scrollTop = scrollTop;
      document.title = nextDocument.title;

      preservedFields.forEach((field) => {
        const selector = field.id
          ? `#${CSS.escape(field.id)}`
          : `[name="${CSS.escape(field.name)}"]`;
        const replacement = nextMain.querySelector(selector);
        if (!replacement) return;
        replacement.value = field.value;
        if (field.selectionStart !== null && replacement.setSelectionRange) {
          replacement.setSelectionRange(field.selectionStart, field.selectionEnd);
        }
        if (field.wasFocused) replacement.focus({ preventScroll: true });
      });

      if (pushHistory) {
        window.history.pushState({}, "", url.href);
      }

      latestUpdatedAt = nextMain.dataset.userVersion || "";
      latestUserId = Number(nextMain.dataset.userId || 0);
      document.dispatchEvent(new Event("admin:content-updated"));
      showWorkspaceUpdatedNotice();
      return true;
    } finally {
      mainContent()?.removeAttribute("aria-busy");
      refreshInProgress = false;
      if (pendingRefresh) window.setTimeout(checkForUpdates, 0);
    }
  }

  window.adminLiveRefreshPage = refreshPage;
  window.addEventListener("popstate", () => {
    refreshPage(window.location.href).catch(console.error);
  });

  async function checkForUpdates() {
    const config = liveConfig();
    if (
      !config ||
      document.visibilityState !== "visible" ||
      stateCheckInProgress
    ) {
      return;
    }

    const main = mainContent();
    if (
      !main ||
      hasUnsavedFormChanges(main) ||
      Array.from(main.querySelectorAll('[role="dialog"]')).some(
        (dialog) => dialog.getClientRects().length > 0
      )
    ) {
      return;
    }

    if (pendingRefresh) {
      await refreshPage();
      return;
    }

    if (socketConnected) return;

    stateCheckInProgress = true;
    try {
      const response = await fetch(config.dataset.latestIdUrl, {
        cache: "no-store",
        headers: { Accept: "application/json" },
      });
      if (response.redirected) {
        window.location.assign(response.url);
        return;
      }
      if (!response.ok) throw new Error("Failed to check for updated data.");

      const state = await response.json();
      if (
        (state.updated_at && state.updated_at !== latestUpdatedAt) ||
        Number(state.latest_user_id || 0) !== latestUserId
      ) {
        await refreshPage(window.location.href);
      }
    } catch (error) {
      console.error(error);
    } finally {
      stateCheckInProgress = false;
    }
  }

  if (window.io) {
    const transport = liveConfig()?.dataset.liveTransport || "websocket";
    const socket = window.io("/admin", { transports: [transport] });
    socket.on("connect", () => {
      setLiveStatus("Live updates on");
      checkForUpdates();
      socketConnected = true;
    });
    socket.on("disconnect", () => {
      socketConnected = false;
      setLiveStatus("WebSocket disconnected; backup polling active", true);
    });
    socket.on("admin_data_changed", () => {
      refreshPage().catch((error) => {
        console.error(error);
        setLiveStatus("Live update failed; retrying", true);
      });
    });
    socket.on("connect_error", (error) => {
      console.error(error);
      socketConnected = false;
      setLiveStatus("WebSocket unavailable; backup polling active", true);
    });
  } else {
    setLiveStatus("WebSocket unavailable; backup polling active", true);
  }

  window.setInterval(checkForUpdates, 30000);
});
