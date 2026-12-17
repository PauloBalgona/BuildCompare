document.addEventListener("DOMContentLoaded", () => {
  const liveShell = () => document.querySelector("[data-staff-live]");
  const staffContent = () => document.querySelector(".staff-content");
  let latestVersion = liveShell()?.dataset.liveVersion || "";
  let stateCheckInProgress = false;
  let refreshInProgress = false;
  let navigationInProgress = false;
  let socketConnected = false;
  let hasConnected = false;
  let updateNoticeTimer;
  const loadedPageScripts = new Set(
    Array.from(document.querySelectorAll("script[src]"), (script) => script.src)
  );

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

  function pageStyles(documentToRead, baseUrl) {
    return Array.from(
      documentToRead.querySelectorAll('link[rel="stylesheet"][href]'),
      (link) => new URL(link.getAttribute("href"), baseUrl)
    ).filter(
      (url) =>
        url.origin === window.location.origin &&
        url.pathname.startsWith("/static/css/") &&
        !url.pathname.endsWith("/staffbase.css") &&
        !url.pathname.endsWith("/ownerbase.css")
    );
  }

  async function syncPageStyles(nextDocument, baseUrl) {
    const desiredStyles = pageStyles(nextDocument, baseUrl);
    const desiredUrls = new Set(desiredStyles.map((url) => url.href));
    const currentStyles = Array.from(
      document.querySelectorAll('link[rel="stylesheet"][href]')
    ).filter((link) => {
      const url = new URL(link.href);
      return (
        url.origin === window.location.origin &&
        url.pathname.startsWith("/static/css/") &&
        !url.pathname.endsWith("/staffbase.css") &&
        !url.pathname.endsWith("/ownerbase.css")
      );
    });

    const addedStyles = [];
    try {
      for (const styleUrl of desiredStyles) {
        if (currentStyles.some((link) => link.href === styleUrl.href)) continue;
        await new Promise((resolve, reject) => {
          const link = document.createElement("link");
          link.rel = "stylesheet";
          link.href = styleUrl.href;
          link.onload = resolve;
          link.onerror = () => {
            link.remove();
            reject(new Error(`Could not load page stylesheet: ${styleUrl.pathname}`));
          };
          document.head.append(link);
          addedStyles.push(link);
        });
      }
    } catch (error) {
      addedStyles.forEach((link) => link.remove());
      throw error;
    }

    return () =>
      currentStyles.forEach((link) => {
        if (!desiredUrls.has(link.href)) link.remove();
      });
  }

  function pageScripts(documentToRead, baseUrl) {
    const sharedScripts = new Set(["staffbase.js", "team_live_updates.js"]);
    return Array.from(
      documentToRead.querySelectorAll("script[src]"),
      (script) => new URL(script.getAttribute("src"), baseUrl)
    ).filter(
      (url) =>
        url.origin === window.location.origin &&
        url.pathname.startsWith("/static/js/") &&
        !sharedScripts.has(url.pathname.split("/").pop())
    );
  }

  async function loadPageScripts(nextDocument, baseUrl) {
    for (const scriptUrl of pageScripts(nextDocument, baseUrl)) {
      if (loadedPageScripts.has(scriptUrl.href)) continue;
      await new Promise((resolve, reject) => {
        const script = document.createElement("script");
        script.src = scriptUrl.href;
        script.async = false;
        script.onload = () => {
          loadedPageScripts.add(scriptUrl.href);
          resolve();
        };
        script.onerror = () => {
          script.remove();
          reject(new Error(`Could not load page script: ${scriptUrl.pathname}`));
        };
        document.body.append(script);
      });
    }
  }

  function syncStaffShell(nextDocument) {
    const nextLinks = Array.from(
      nextDocument.querySelectorAll(".staff-nav-item, .staff-account-link")
    );
    document.querySelectorAll(".staff-nav-item, .staff-account-link").forEach((link) => {
      const nextLink = nextLinks.find(
        (candidate) => candidate.getAttribute("href") === link.getAttribute("href")
      );
      const isActive = Boolean(nextLink?.classList.contains("is-active"));
      link.classList.toggle("is-active", isActive);
      if (isActive) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    });

    const nextSearch = nextDocument.querySelector(".staff-search");
    const currentSearch = document.querySelector(".staff-search");
    if (!nextSearch || !currentSearch) return;
    currentSearch.action = nextSearch.action;
    const nextInput = nextSearch.querySelector("input");
    const currentInput = currentSearch.querySelector("input");
    if (!nextInput || !currentInput) return;
    currentInput.name = nextInput.name;
    currentInput.value = nextInput.value;
    currentInput.placeholder = nextInput.placeholder;
    currentInput.setAttribute("aria-label", nextInput.getAttribute("aria-label") || "");
  }

  async function loadStaffPage(url, { updateHistory = true } = {}) {
    if (refreshInProgress || navigationInProgress) {
      window.location.assign(url);
      return;
    }

    navigationInProgress = true;
    const content = staffContent();
    content?.setAttribute("aria-busy", "true");
    try {
      const response = await fetch(url, {
        cache: "no-store",
        headers: { "X-Requested-With": "XMLHttpRequest" },
      });
      if (response.redirected) {
        window.location.assign(response.url);
        return;
      }
      if (!response.ok) {
        throw new Error("Could not load the selected staff workspace.");
      }

      const responseUrl = response.url || url;
      const nextDocument = new DOMParser().parseFromString(
        await response.text(),
        "text/html"
      );
      const nextShell = nextDocument.querySelector("[data-staff-live]");
      const nextContent = nextDocument.querySelector(".staff-content");
      if (!nextShell || !nextContent) {
        throw new Error("The selected staff workspace is incomplete.");
      }

      const removeStaleStyles = await syncPageStyles(nextDocument, responseUrl);
      const scrollPosition = window.scrollY;
      document.dispatchEvent(new Event("staff:before-content-update"));
      content.replaceWith(nextContent);
      removeStaleStyles();
      document.title = nextDocument.title;
      syncStaffShell(nextDocument);
      const currentShell = liveShell();
      latestVersion = nextShell.dataset.liveVersion || "";
      if (currentShell) currentShell.dataset.liveVersion = latestVersion;
      if (updateHistory) window.history.pushState({}, "", url);
      if (window.lucide) window.lucide.createIcons();
      document.dispatchEvent(new Event("staff:content-updated"));
      await loadPageScripts(nextDocument, responseUrl);
      const anchor = new URL(url, window.location.href).hash.slice(1);
      if (anchor) {
        document.getElementById(decodeURIComponent(anchor))?.scrollIntoView();
      } else {
        window.scrollTo(0, updateHistory ? 0 : scrollPosition);
      }
    } finally {
      staffContent()?.removeAttribute("aria-busy");
      navigationInProgress = false;
    }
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
      const nextContent = nextDocument.querySelector(".staff-content");
      if (!nextShell || !nextContent) {
        throw new Error("The updated staff workspace is incomplete.");
      }

      const scrollPosition = window.scrollY;
      document.dispatchEvent(new Event("staff:before-content-update"));
      currentContent.replaceWith(nextContent);
      latestVersion = nextShell.dataset.liveVersion || "";
      currentShell.dataset.liveVersion = latestVersion;
      document.title = nextDocument.title;
      syncStaffShell(nextDocument);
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

  document.addEventListener("click", (event) => {
    if (
      event.defaultPrevented ||
      event.button !== 0 ||
      event.metaKey ||
      event.ctrlKey ||
      event.shiftKey ||
      event.altKey
    ) {
      return;
    }
    const target = event.target;
    if (!(target instanceof Element)) return;
    const link = target.closest(
      ".staff-sidebar a[href], .staff-profile[href]"
    );
    if (
      !link ||
      link.target ||
      link.hasAttribute("download") ||
      new URL(link.href).origin !== window.location.origin
    ) {
      return;
    }
    event.preventDefault();
    if (link.href === window.location.href) return;
    document.querySelector(".staff-sidebar")?.classList.remove("is-open");
    document.getElementById("staffSidebarBackdrop")?.classList.remove("is-open");
    loadStaffPage(link.href).catch((error) => {
      console.error(error);
      window.location.assign(link.href);
    });
  });

  window.addEventListener("popstate", () => {
    loadStaffPage(window.location.href, { updateHistory: false }).catch((error) => {
      console.error(error);
      window.location.reload();
    });
  });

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
    socket.on("delivery_location", (payload) => {
      document.dispatchEvent(
        new CustomEvent("buildcompare:delivery-location", { detail: payload }),
      );
    });
  } else {
    setLiveStatus("WebSocket unavailable; backup polling active", true);
  }

  window.setInterval(checkForUpdates, 30000);
});
