(() => {
  const sidebar = document.getElementById("deliverySidebar");
  const backdrop = document.querySelector("[data-delivery-sidebar-close]");

  function toggleSidebar(open) {
    if (!sidebar || !backdrop) return;
    const shouldOpen =
      open === undefined ? !sidebar.classList.contains("is-open") : open;
    sidebar.classList.toggle("is-open", shouldOpen);
    backdrop.classList.toggle("is-open", shouldOpen);
    document.body.style.overflow = shouldOpen ? "hidden" : "";
  }

  document
    .querySelector("[data-delivery-sidebar-open]")
    ?.addEventListener("click", () => toggleSidebar(true));
  backdrop?.addEventListener("click", () => toggleSidebar(false));

  window.addEventListener("resize", () => {
    if (window.innerWidth >= 992) toggleSidebar(false);
  });

  if (window.lucide) window.lucide.createIcons();
})();
