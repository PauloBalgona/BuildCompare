    if (window.lucide) lucide.createIcons();
    function toggleStaffSidebar(open) {
      const sidebar = document.getElementById("staffSidebar");
      const backdrop = document.getElementById("staffSidebarBackdrop");
      const shouldOpen = open === undefined ? !sidebar.classList.contains("is-open") : open;
      sidebar.classList.toggle("is-open", shouldOpen);
      backdrop.classList.toggle("is-open", shouldOpen);
    }

    document.querySelector("[data-staff-sidebar-open]")?.addEventListener("click", () => {
      toggleStaffSidebar(true);
    });
    document.querySelector("[data-staff-sidebar-close]")?.addEventListener("click", () => {
      toggleStaffSidebar(false);
    });
