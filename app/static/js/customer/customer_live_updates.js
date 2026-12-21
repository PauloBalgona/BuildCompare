(() => {
  const liveStatus = document.querySelector("[data-customer-live-status]");
  const content = document.querySelector(".customer-content");
  if (typeof window.io !== "function") {
    if (liveStatus) {
      liveStatus.textContent = "Live updates unavailable";
      liveStatus.dataset.state = "offline";
    }
    console.error("Customer live updates could not start: Socket.IO is unavailable.");
    return;
  }

  const transport = document.body.dataset.customerLiveTransport || "websocket";
  const socket = window.io("/customer", { transports: [transport] });
  window.customerLiveSocket = socket;
  let refreshTimer;
  let refreshing = false;
  let refreshPending = false;
  let needsResync = false;

  function setStatus(message, isOffline = false) {
    if (!liveStatus) return;
    liveStatus.textContent = message;
    liveStatus.dataset.state = isOffline ? "offline" : "connected";
  }

  function isEditingContent() {
    const activeElement = document.activeElement;
    return (
      content &&
      activeElement instanceof HTMLElement &&
      content.contains(activeElement) &&
      activeElement.matches("input, select, textarea, [contenteditable='true']")
    );
  }

  function scheduleContentRefresh() {
    if (!content || document.body.dataset.customerEndpoint === "main.customer_stores") {
      return;
    }

    if (isEditingContent()) {
      refreshPending = true;
      setStatus("New store updates waiting for you");
      return;
    }

    window.clearTimeout(refreshTimer);
    refreshTimer = window.setTimeout(refreshContent, 350);
  }

  function showOrderStatusNotice(payload) {
    if (!payload || !payload.order_id || !payload.status_label) return;
    let notice = document.querySelector("[data-customer-order-status-notice]");
    if (!notice) {
      notice = document.createElement("div");
      notice.className = "customer-flashes";
      notice.dataset.customerOrderStatusNotice = "";
      notice.setAttribute("role", "status");
      notice.setAttribute("aria-live", "polite");
      const main = document.querySelector(".customer-main");
      if (!main) return;
      main.insertBefore(notice, content);
    }

    const message = document.createElement("div");
    message.className = "customer-flash customer-flash-success";
    message.textContent = `Order ${payload.order_id} is now ${payload.status_label}.`;
    notice.replaceChildren(message);
    window.setTimeout(() => {
      if (message.parentElement === notice) notice.replaceChildren();
    }, 8000);
  }

  async function refreshContent() {
    if (refreshing) {
      refreshPending = true;
      return;
    }
    if (isEditingContent()) {
      refreshPending = true;
      setStatus("New store updates waiting for you");
      return;
    }

    refreshing = true;
    refreshPending = false;
    try {
      const response = await fetch(window.location.href, {
        cache: "no-store",
        credentials: "same-origin",
        headers: {
          Accept: "text/html",
          "X-Requested-With": "XMLHttpRequest",
        },
      });
      if (!response.ok) {
        throw new Error(`Customer content refresh failed with ${response.status}.`);
      }

      const page = new DOMParser().parseFromString(
        await response.text(),
        "text/html",
      );
      const nextContent = page.querySelector(".customer-content");
      if (!nextContent) {
        throw new Error("Updated page did not contain customer content.");
      }

      const existingDeliveries = content.querySelector("#customer-deliveries");
      const nextDeliveries = nextContent.querySelector("#customer-deliveries");
      if (existingDeliveries && nextDeliveries) {
        nextDeliveries.replaceWith(existingDeliveries);
      }

      content.replaceChildren(...Array.from(nextContent.childNodes));
      document.dispatchEvent(new Event("customer:content-updated"));
      setStatus(`Live updates active · ${new Date().toLocaleTimeString([], {
        hour: "2-digit",
        minute: "2-digit",
      })}`);
    } catch (error) {
      console.error("Customer live content refresh failed.", error);
      setStatus("Live update failed; reload to retry");
    } finally {
      refreshing = false;
      if (refreshPending && !isEditingContent()) scheduleContentRefresh();
    }
  }

  if (content) {
    content.addEventListener("focusout", () => {
      if (refreshPending) {
        window.setTimeout(scheduleContentRefresh, 0);
      }
    });
  }

  socket.on("connect", () => {
    setStatus("Live updates active");
    if (!needsResync) return;
    needsResync = false;
    document.dispatchEvent(new Event("customer:marketplace-changed"));
    scheduleContentRefresh();
  });
  socket.on("disconnect", () => {
    needsResync = true;
    setStatus("Reconnecting live updates", true);
  });
  socket.on("connect_error", (error) => {
    needsResync = true;
    console.error("Customer live updates connection failed.", error);
    setStatus("Live updates unavailable", true);
  });
  socket.on("marketplace_changed", (payload) => {
    if (!payload || payload.refresh !== true) return;
    document.dispatchEvent(new Event("customer:marketplace-changed"));
    scheduleContentRefresh();
  });
  socket.on("customer_data_changed", (payload) => {
    if (payload && payload.refresh === true) scheduleContentRefresh();
  });
  socket.on("customer_order_status_changed", (payload) => {
    showOrderStatusNotice(payload);
    scheduleContentRefresh();
  });
})();
