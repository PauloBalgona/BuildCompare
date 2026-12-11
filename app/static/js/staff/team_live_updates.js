document.addEventListener("DOMContentLoaded", () => {
  const liveShell = () => document.querySelector("[data-staff-live]");
  const staffContent = () => document.querySelector(".staff-content");
  let latestVersion = liveShell()?.dataset.liveVersion || "";
  let stateCheckInProgress = false;
  let refreshInProgress = false;
  let socketConnected = false;
  let hasConnected = false;
  let updateNoticeTimer;

  function hasUnsavedChanges(root) {
    if (root.contains(document.activeElement)) {
      const activeElement = document.activeElement;
      if (
        activeElement instanceof HTMLInputElement ||
        activeElement instanceof HTMLTextAreaElement ||
        activeElement instanceof HTMLSelectElement
      ) {
        return true;
      }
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

  function setLiveStatus(message, isError = false) {
    const status = document.querySelector("[data-staff-live-status]");
    if (!status) return;
    status.classList.toggle("is-error", isError);
    status.querySelector("span").textContent = message;
  }

  function showWorkspaceUpdatedNotice() {
    const notice = document.querySelector("[data-staff-update-notice]");
    if (!notice) return;
    notice.hidden = false;
    window.clearTimeout(updateNoticeTimer);
    updateNoticeTimer = window.setTimeout(() => {
      notice.hidden = true;
    }, 5000);
  }

  async function refreshPage() {
    if (refreshInProgress) return;
    const currentShell = liveShell();
    if (!currentShell) return;
    const currentContent = staffContent();
    if (
      !currentContent ||
      currentContent.hasAttribute("aria-busy") ||
      hasUnsavedChanges(currentShell) ||
      hasOpenDialog(currentContent) ||
      document.querySelector(".staff-sidebar.is-open")
    ) {
      return;
    }

    refreshInProgress = true;
    currentContent.setAttribute("aria-busy", "true");
    try {
      const response = await fetch(window.location.href, {
        cache: "no-store",
        headers: { "X-Requested-With": "XMLHttpRequest" },
      });
      if (response.redirected) {
        window.location.assign(response.url);
        return;
      }
      if (response.status === 403) {
        window.location.assign("/owner/team/workspace");
        return;
      }
      if (!response.ok) throw new Error("Could not refresh the staff workspace.");

      const nextDocument = new DOMParser().parseFromString(
        await response.text(),
        "text/html"
      );
      const nextShell = nextDocument.querySelector("[data-staff-live]");
      if (!nextShell || !nextDocument.querySelector(".staff-content")) {
        throw new Error("The updated staff workspace is incomplete.");
      }

      const scrollPosition = window.scrollY;
      document.dispatchEvent(new Event("staff:before-content-update"));
      currentShell.replaceWith(nextShell);
      latestVersion = nextShell.dataset.liveVersion || "";
      document.title = nextDocument.title;
      if (window.lucide) window.lucide.createIcons();
      window.scrollTo(0, scrollPosition);
      document.dispatchEvent(new Event("staff:content-updated"));
      showWorkspaceUpdatedNotice();
      setLiveStatus("Live updates on");
    } finally {
      staffContent()?.removeAttribute("aria-busy");
      refreshInProgress = false;
    }
  }

  async function checkForUpdates() {
    const shell = liveShell();
    const content = staffContent();
    if (
      !shell ||
      !content ||
      document.visibilityState !== "visible" ||
      stateCheckInProgress ||
      socketConnected ||
      content.hasAttribute("aria-busy") ||
      hasUnsavedChanges(shell) ||
      hasOpenDialog(content) ||
      document.querySelector(".staff-sidebar.is-open")
    ) {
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
      if (!response.ok) throw new Error("Could not check for staff workspace updates.");

      const state = await response.json();
      if (state.version !== latestVersion) {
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

  document.addEventListener("staff:content-updated", () => {
    const shell = liveShell();
    if (shell?.dataset.liveVersion) latestVersion = shell.dataset.liveVersion;
  });

  if (window.io) {
    const transport = liveShell()?.dataset.liveTransport || "websocket";
    const socket = window.io("/staff", { transports: [transport] });
    socket.on("connect", () => {
      if (hasConnected) {
        refreshPage().catch((error) => {
          console.error(error);
          setLiveStatus("Live update failed; retrying", true);
        });
      }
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
    socket.on("workspace_changed", () => {
      refreshPage().catch((error) => {
        console.error(error);
        setLiveStatus("Reconnecting…", true);
      });
    });
  } else {
    setLiveStatus("WebSocket unavailable; backup polling active", true);
  }

  window.setInterval(checkForUpdates, 30000);
});
