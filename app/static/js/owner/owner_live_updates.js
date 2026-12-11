document.addEventListener("DOMContentLoaded", () => {
  const ownerShell = () => document.querySelector("[data-owner-live]");
  const ownerContent = () => document.querySelector(".owner-content");
  let latestVersion = ownerShell()?.dataset.liveVersion || "";
  let stateCheckInProgress = false;
  let refreshInProgress = false;
  let pendingRefresh = false;
  let hasConnected = false;
  let socketConnected = false;
  let updateNoticeTimer;

  function hasUnsavedChanges(root) {
    if (
      root.contains(document.activeElement) &&
      document.activeElement.matches("input, textarea, select")
    ) {
      return true;
    }

    return Array.from(root.querySelectorAll("input, textarea, select")).some(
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

  function hasOpenDialog(content) {
    return Array.from(content.querySelectorAll("dialog, [role='dialog']")).some(
      (dialog) => dialog.open || dialog.getClientRects().length > 0
    );
  }

  function setLiveStatus(message, hasError = false) {
    const status = document.querySelector("[data-owner-live-status]");
    if (!status) return;
    status.classList.toggle("is-error", hasError);
    status.querySelector("span").textContent = message;
  }

  function showWorkspaceUpdatedNotice() {
    const notice = document.querySelector("[data-owner-update-notice]");
    if (!notice) return;
    notice.hidden = false;
    window.clearTimeout(updateNoticeTimer);
    updateNoticeTimer = window.setTimeout(() => {
      notice.hidden = true;
    }, 5000);
  }

  function canRefresh() {
    const shell = ownerShell();
    const content = ownerContent();
    return Boolean(
      shell &&
        content &&
        !content.hasAttribute("aria-busy") &&
        !hasUnsavedChanges(shell) &&
        !hasOpenDialog(content) &&
        !document.querySelector(".owner-sidebar.is-open")
    );
  }

  document.addEventListener("staff:content-updated", () => {
    const shell = ownerShell();
    if (shell?.dataset.liveVersion) latestVersion = shell.dataset.liveVersion;
    pendingRefresh = false;
  });

  async function refreshPage() {
    if (refreshInProgress || !canRefresh()) {
      pendingRefresh = true;
      return;
    }

    const shell = ownerShell();
    const content = ownerContent();
    if (!shell || !content) return;

    pendingRefresh = false;
    refreshInProgress = true;
    content.setAttribute("aria-busy", "true");
    try {
      const response = await fetch(window.location.href, {
        cache: "no-store",
        headers: { "X-Requested-With": "XMLHttpRequest" },
      });
      if (response.redirected) {
        window.location.assign(response.url);
        return;
      }
      if (!response.ok) throw new Error("Could not refresh the owner workspace.");

      const nextDocument = new DOMParser().parseFromString(
        await response.text(),
        "text/html"
      );
      const nextShell = nextDocument.querySelector("[data-owner-live]");
      if (!nextShell || !nextDocument.querySelector(".owner-content")) {
        throw new Error("The updated owner workspace is incomplete.");
      }

      const stateResponse = await fetch(shell.dataset.liveStateUrl, {
        cache: "no-store",
        headers: { Accept: "application/json" },
      });
      if (stateResponse.redirected) {
        window.location.assign(stateResponse.url);
        return;
      }
      if (!stateResponse.ok) {
        throw new Error("Could not synchronize the owner workspace version.");
      }
      latestVersion = (await stateResponse.json()).version;
      nextShell.dataset.liveVersion = latestVersion;

      const scrollPosition = window.scrollY;
      document.dispatchEvent(new Event("staff:before-content-update"));
      shell.replaceWith(nextShell);
      document.title = nextDocument.title;
      if (window.lucide) window.lucide.createIcons();
      window.scrollTo(0, scrollPosition);
      document.dispatchEvent(new Event("staff:content-updated"));
      showWorkspaceUpdatedNotice();
      setLiveStatus("Live updates on");
    } finally {
      ownerContent()?.removeAttribute("aria-busy");
      refreshInProgress = false;
      if (pendingRefresh && canRefresh()) {
        window.setTimeout(() => refreshPage().catch(console.error), 0);
      }
    }
  }

  async function checkForUpdates() {
    const shell = ownerShell();
    if (
      !shell ||
      document.visibilityState !== "visible" ||
      stateCheckInProgress ||
      socketConnected ||
      !canRefresh()
    ) {
      return;
    }

    if (pendingRefresh) {
      await refreshPage();
      return;
    }

    stateCheckInProgress = true;
    try {
      const response = await fetch(shell.dataset.liveStateUrl, {
        cache: "no-store",
        headers: { Accept: "application/json" },
      });
      if (response.redirected) {
        window.location.assign(response.url);
        return;
      }
      if (response.status === 401 || response.status === 403) {
        window.location.assign("/auth/login");
        return;
      }
      if (!response.ok) throw new Error("Could not check for owner workspace updates.");

      const state = await response.json();
      if (!latestVersion) {
        latestVersion = state.version;
      } else if (state.version !== latestVersion) {
        await refreshPage();
      }
      setLiveStatus("Live updates on");
    } catch (error) {
      console.error(error);
      setLiveStatus("Reconnecting…", true);
    } finally {
      stateCheckInProgress = false;
    }
  }

  if (window.io) {
    const transport = ownerShell()?.dataset.liveTransport || "websocket";
    const socket = window.io("/owner", { transports: [transport] });
    socket.on("connect", () => {
      if (hasConnected) refreshPage().catch(console.error);
      socketConnected = true;
      setLiveStatus("Live updates on");
      hasConnected = true;
    });
    socket.on("disconnect", () => {
      socketConnected = false;
      setLiveStatus("WebSocket disconnected; backup polling active", true);
    });
    socket.on("connect_error", (error) => {
      console.error(error);
      socketConnected = false;
      setLiveStatus("WebSocket unavailable; backup polling active", true);
    });
    socket.on("workspace_changed", () => refreshPage().catch(console.error));
  } else {
    setLiveStatus("WebSocket unavailable; backup polling active", true);
  }

  window.setInterval(checkForUpdates, 30000);
});
