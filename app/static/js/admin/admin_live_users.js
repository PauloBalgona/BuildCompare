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
  let navigationInProgress = false;
  const loadedPageScripts = new Set(
    Array.from(document.querySelectorAll("script[src]"), (script) => script.src)
  );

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

  function pageStyles(documentToRead, baseUrl) {
    return Array.from(
      documentToRead.querySelectorAll('link[rel="stylesheet"][href]'),
      (link) => new URL(link.getAttribute("href"), baseUrl)
    ).filter(
      (url) =>
        url.origin === window.location.origin &&
        url.pathname.startsWith("/static/css/") &&
        !url.pathname.endsWith("/adminbase.css")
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
        !url.pathname.endsWith("/adminbase.css")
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
    const sharedScripts = new Set(["admin_live_users.js"]);
    return Array.from(
      documentToRead.querySelectorAll("script[src]"),
      (script) => new URL(script.getAttribute("src"), baseUrl)
    ).filter(
      (url) =>
        (url.origin === window.location.origin &&
          url.pathname.startsWith("/static/js/") &&
          !sharedScripts.has(url.pathname.split("/").pop())) ||
        (url.origin === "https://cdn.jsdelivr.net" &&
          url.pathname === "/npm/chart.js@4.4.3/dist/chart.umd.min.js")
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

  function syncAdminShell(nextDocument) {
    const nextLinks = Array.from(nextDocument.querySelectorAll(".admin-nav-item[href]"));
    document.querySelectorAll(".admin-sidebar .admin-nav-item[href]").forEach((link) => {
      const nextLink = nextLinks.find(
        (candidate) => candidate.getAttribute("href") === link.getAttribute("href")
      );
      const isActive = Boolean(nextLink?.classList.contains("is-active"));
      link.classList.toggle("is-active", isActive);

      const nextBadge = nextLink?.querySelector(".admin-nav-badge");
      const currentBadge = link.querySelector(".admin-nav-badge");
      if (nextBadge && currentBadge) currentBadge.textContent = nextBadge.textContent;
      else if (nextBadge) link.append(nextBadge.cloneNode(true));
      else currentBadge?.remove();
    });

    const nextSearch = nextDocument.querySelector(".admin-search-form");
    const currentSearch = document.querySelector(".admin-search-form");
    if (nextSearch && currentSearch) {
      currentSearch.action = nextSearch.action;
      const nextInput = nextSearch.querySelector("input");
      const currentInput = currentSearch.querySelector("input");
      if (nextInput && currentInput) {
        currentInput.name = nextInput.name;
        currentInput.value = nextInput.value;
        currentInput.placeholder = nextInput.placeholder;
      }
    }
  }

  async function loadAdminPage(targetUrl, { updateHistory = true } = {}) {
    if (refreshInProgress || navigationInProgress) {
      window.location.assign(targetUrl);
      return;
    }

    navigationInProgress = true;
    const currentMain = mainContent();
    currentMain?.setAttribute("aria-busy", "true");
    try {
      const url = new URL(targetUrl, window.location.href);
      if (url.origin !== window.location.origin) {
        throw new Error("Admin navigation must stay on the current site.");
      }

      const response = await fetch(url.href, {
        cache: "no-store",
        headers: { "X-Requested-With": "XMLHttpRequest" },
      });
      if (response.redirected) {
        window.location.assign(response.url);
        return;
      }
      if (!response.ok) throw new Error("Could not load the selected admin page.");

      const responseUrl = response.url || url.href;
      const nextDocument = new DOMParser().parseFromString(
        await response.text(),
        "text/html"
      );
      const nextMain = nextDocument.querySelector(".admin-content");
      if (!currentMain || !nextMain) {
        throw new Error("The selected admin page is incomplete.");
      }

      const removeStaleStyles = await syncPageStyles(nextDocument, responseUrl);
      document.dispatchEvent(new Event("admin:before-content-update"));
      currentMain.replaceWith(nextMain);
      removeStaleStyles();
      nextMain.scrollTop = 0;
      document.title = nextDocument.title;
      syncAdminShell(nextDocument);
      if (updateHistory) window.history.pushState({}, "", url.href);
      latestUpdatedAt = nextMain.dataset.userVersion || "";
      latestUserId = Number(nextMain.dataset.userId || 0);
      await loadPageScripts(nextDocument, responseUrl);
      if (window.lucide) window.lucide.createIcons();
      document.dispatchEvent(new Event("admin:content-updated"));
    } finally {
      mainContent()?.removeAttribute("aria-busy");
      navigationInProgress = false;
      if (pendingRefresh) window.setTimeout(checkForUpdates, 0);
    }
  }

  async function refreshPage(targetUrl = window.location.href, pushHistory = false) {
    const currentMain = mainContent();
    if (
      refreshInProgress ||
      navigationInProgress ||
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
      syncAdminShell(nextDocument);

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
      if (window.lucide) window.lucide.createIcons();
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
    const link = target.closest(".admin-sidebar a[href], .admin-dropdown-menu a[href]");
    if (
      !link ||
      link.target ||
      link.hasAttribute("download") ||
      link.getAttribute("href") === "#" ||
      new URL(link.href).origin !== window.location.origin
    ) {
      return;
    }
    event.preventDefault();
    if (link.href === window.location.href) return;
    document.getElementById("adminSidebar")?.classList.remove("is-open");
    document.getElementById("sidebarBackdrop")?.classList.add("is-hidden");
    loadAdminPage(link.href).catch((error) => {
      console.error(error);
      window.location.assign(link.href);
    });
  });

  window.addEventListener("popstate", () => {
    loadAdminPage(window.location.href, { updateHistory: false }).catch((error) => {
      console.error(error);
      window.location.reload();
    });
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
