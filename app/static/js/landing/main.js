document.addEventListener("DOMContentLoaded", function () {
  const navLinks = document.querySelectorAll(".bc-navbar .nav-link");
  const navCollapse = document.querySelector("#mainNav");
  const mobileMenuIsOpen = () =>
    window.matchMedia("(max-width: 991.98px)").matches &&
    navCollapse?.classList.contains("show");
  const closeMenuAndNavigate = (event) => {
    const targetSelector = event.currentTarget.getAttribute("href");
    const target = targetSelector?.startsWith("#")
      ? document.querySelector(targetSelector)
      : null;
    if (!target || !mobileMenuIsOpen()) return;

    event.preventDefault();
    const navigateToTarget = () => {
      if (window.location.hash !== targetSelector) {
        window.history.pushState(null, "", targetSelector);
      }
      target.scrollIntoView({
        behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches
          ? "auto"
          : "smooth",
        block: "start",
      });
    };

    if (window.bootstrap?.Collapse) {
      navCollapse.addEventListener("hidden.bs.collapse", navigateToTarget, {
        once: true,
      });
      window.bootstrap.Collapse.getOrCreateInstance(navCollapse).hide();
      return;
    }

    navCollapse.classList.remove("show");
    document
      .querySelector('[data-bs-target="#mainNav"]')
      ?.setAttribute("aria-expanded", "false");
    navigateToTarget();
  };

  navLinks.forEach((link) => {
    link.addEventListener("click", function () {
      // Alisin ang active class (at orange underline) sa lahat ng links
      navLinks.forEach((item) => item.classList.remove("active"));
      // Ilagay ang active class sa link na pinindot
      this.classList.add("active");
    });
    link.addEventListener("click", closeMenuAndNavigate);
  });
  document
    .querySelector(".bc-navbar .navbar-brand")
    ?.addEventListener("click", closeMenuAndNavigate);

  const prefersReducedMotion = window.matchMedia(
    "(prefers-reduced-motion: reduce)"
  ).matches;
  const updateCarouselViewAllLinks = (scope = document) => {
    scope.querySelectorAll("[data-carousel-view-all]").forEach((link) => {
      const carousel = link
        .closest("section")
        ?.querySelector(
          "[data-auto-carousel][data-carousel-name], [data-manual-carousel][data-carousel-name]"
        );
      const track = carousel?.querySelector("[data-carousel-track]");
      link.hidden = !track || track.scrollWidth <= track.clientWidth + 2;
    });
  };
  updateCarouselViewAllLinks();
  window.addEventListener("resize", () => updateCarouselViewAllLinks(), {
    passive: true,
  });

  document
    .querySelectorAll("[data-auto-carousel], [data-manual-carousel]")
    .forEach((carousel) => {
    const track = carousel.querySelector("[data-carousel-track]");
    if (!track) return;

    let userPaused = prefersReducedMotion;
    let pointerIsOver = false;
    let focusIsWithin = false;
    let interactionPauseUntil = 0;
    let hasOverflow = false;
    let dragStartX = 0;
    let dragStartScrollLeft = 0;
    let dragPointerId = null;
    let hasDragPointerCapture = false;
    let isDragging = false;
    let dragged = false;
    let suppressClick = false;

    const updateOverflow = () => {
      hasOverflow = track.scrollWidth > track.clientWidth + 2;
      if (!hasOverflow) track.scrollLeft = 0;
    };

    const scrollDistance = () => {
      const slide = track.querySelector(".bc-carousel-slide");
      const gap = Number.parseFloat(window.getComputedStyle(track).columnGap) || 0;
      return slide
        ? slide.getBoundingClientRect().width + gap
        : track.clientWidth * 0.8;
    };

    const carouselIsVisible = () => {
      const bounds = carousel.getBoundingClientRect();
      return bounds.bottom > 0 && bounds.top < window.innerHeight;
    };

    const scrollOneSlide = (direction) => {
      updateOverflow();
      if (!hasOverflow) return;

      const maxScroll = track.scrollWidth - track.clientWidth;
      if (direction > 0 && track.scrollLeft >= maxScroll - 4) {
        track.scrollLeft = 0;
        return;
      }
      if (direction < 0 && track.scrollLeft <= 4) {
        track.scrollLeft = maxScroll;
        return;
      }
      track.scrollBy({
        left: scrollDistance() * direction,
        behavior: prefersReducedMotion ? "auto" : "smooth",
      });
    };

    carousel.addEventListener("pointerenter", () => {
      pointerIsOver = true;
    });
    carousel.addEventListener("pointerleave", () => {
      pointerIsOver = false;
    });
    carousel.addEventListener("focusin", () => {
      focusIsWithin = true;
    });
    carousel.addEventListener("focusout", (event) => {
      if (!carousel.contains(event.relatedTarget)) focusIsWithin = false;
    });
    track.addEventListener("pointerdown", () => {
      interactionPauseUntil = Date.now() + 6000;
    });
    track.addEventListener("pointerdown", (event) => {
      if (event.pointerType !== "mouse" || event.button !== 0) return;
      isDragging = true;
      dragged = false;
      dragStartX = event.clientX;
      dragStartScrollLeft = track.scrollLeft;
      dragPointerId = event.pointerId;
      hasDragPointerCapture = false;
      interactionPauseUntil = Date.now() + 6000;
    });
    window.addEventListener("pointermove", (event) => {
      if (!isDragging || event.pointerId !== dragPointerId) return;
      const distance = event.clientX - dragStartX;
      if (Math.abs(distance) > 5) {
        dragged = true;
        track.classList.add("is-dragging");
        if (!hasDragPointerCapture) {
          track.setPointerCapture(dragPointerId);
          hasDragPointerCapture = true;
        }
        event.preventDefault();
      }
      if (dragged) track.scrollLeft = dragStartScrollLeft - distance;
    });
    const finishDragging = () => {
      if (!isDragging) return;
      isDragging = false;
      track.classList.remove("is-dragging");
      if (
        hasDragPointerCapture &&
        track.hasPointerCapture(dragPointerId)
      ) {
        track.releasePointerCapture(dragPointerId);
      }
      dragPointerId = null;
      hasDragPointerCapture = false;
      if (dragged) {
        suppressClick = true;
        window.setTimeout(() => {
          suppressClick = false;
        }, 150);
      }
    };
    window.addEventListener("pointerup", finishDragging);
    window.addEventListener("pointercancel", finishDragging);
    document.addEventListener(
      "click",
      (event) => {
        if (!suppressClick || !carousel.contains(event.target)) return;
        event.preventDefault();
        event.stopImmediatePropagation();
        suppressClick = false;
      },
      true
    );
    track.addEventListener(
      "wheel",
      () => {
        interactionPauseUntil = Date.now() + 6000;
      },
      { passive: true }
    );
    track.addEventListener(
      "touchstart",
      () => {
        interactionPauseUntil = Date.now() + 6000;
      },
      { passive: true }
    );
    track.addEventListener("keydown", (event) => {
      if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
      event.preventDefault();
      scrollOneSlide(event.key === "ArrowRight" ? 1 : -1);
    });

    updateOverflow();
    if (window.ResizeObserver) {
      const carouselResizeObserver = new ResizeObserver(updateOverflow);
      carouselResizeObserver.observe(track);
    } else {
      window.addEventListener("resize", updateOverflow, { passive: true });
    }
    if (!carousel.hasAttribute("data-manual-carousel")) {
      window.setInterval(() => {
        if (
          userPaused ||
          pointerIsOver ||
          focusIsWithin ||
          document.hidden ||
          Date.now() < interactionPauseUntil ||
          !hasOverflow ||
          !carouselIsVisible()
        ) {
          return;
        }
        scrollOneSlide(1);
      }, 4500);
    }
  });

  const marketplaceSearchForm = document.querySelector(
    "[data-marketplace-search]"
  );
  if (marketplaceSearchForm) {
    const searchStatus = marketplaceSearchForm.querySelector(
      "[data-marketplace-search-status]"
    );
    const searchInput = marketplaceSearchForm.querySelector('[name="q"]');
    const categorySelect =
      marketplaceSearchForm.querySelector('[name="category"]');
    const storeInput = marketplaceSearchForm.querySelector('[name="store"]');
    let requestVersion = 0;

    const updateMarketplaceResults = async (targetUrl, pushHistory = true) => {
      const version = ++requestVersion;
      marketplaceSearchForm.setAttribute("aria-busy", "true");
      searchStatus.textContent = "Updating marketplace results.";
      try {
        const response = await fetch(targetUrl.href, {
          cache: "no-store",
          headers: { Accept: "text/html" },
        });
        if (!response.ok) {
          throw new Error("Marketplace search request failed.");
        }
        const page = new DOMParser().parseFromString(
          await response.text(),
          "text/html"
        );
        const currentResults = document.getElementById("popular-materials");
        const updatedResults = page.getElementById("popular-materials");
        if (!currentResults || !updatedResults) {
          throw new Error("Marketplace results were missing from the response.");
        }
        if (version !== requestVersion) return;

        currentResults.replaceWith(updatedResults);
        updateCarouselViewAllLinks(updatedResults);
        if (pushHistory) {
          window.history.pushState(
            { marketplaceSearch: true },
            "",
            `${targetUrl.pathname}${targetUrl.search}${targetUrl.hash}`
          );
        }
        searchStatus.textContent = "Marketplace results updated.";
        updatedResults.scrollIntoView({
          behavior: prefersReducedMotion ? "auto" : "smooth",
          block: "start",
        });
      } catch {
        if (version !== requestVersion) return;
        searchStatus.textContent =
          "Live search is unavailable. Loading results normally.";
        window.location.assign(targetUrl.href);
      } finally {
        if (version === requestVersion) {
          marketplaceSearchForm.removeAttribute("aria-busy");
        }
      }
    };

    const updateFormFromUrl = (targetUrl) => {
      searchInput.value = targetUrl.searchParams.get("q") || "";
      categorySelect.value = targetUrl.searchParams.get("category") || "";
      storeInput.value = targetUrl.searchParams.get("store") || "";
    };

    marketplaceSearchForm.addEventListener("submit", (event) => {
      event.preventDefault();
      const targetUrl = new URL(marketplaceSearchForm.action);
      const parameters = new URLSearchParams(
        new FormData(marketplaceSearchForm)
      );
      for (const [key, value] of Array.from(parameters.entries())) {
        if (!value) parameters.delete(key);
      }
      targetUrl.search = parameters.toString();
      targetUrl.hash = "popular-materials";
      updateMarketplaceResults(targetUrl);
    });

    document.addEventListener("click", (event) => {
      const categoryLink = event.target.closest(
        "[data-marketplace-category-card]"
      );
      if (
        !categoryLink ||
        event.button !== 0 ||
        event.metaKey ||
        event.ctrlKey ||
        event.shiftKey ||
        event.altKey
      ) {
        return;
      }
      event.preventDefault();
      const targetUrl = new URL(categoryLink.href);
      updateFormFromUrl(targetUrl);
      updateMarketplaceResults(targetUrl);
    });

    window.addEventListener("popstate", () => {
      const targetUrl = new URL(window.location.href);
      updateFormFromUrl(targetUrl);
      updateMarketplaceResults(targetUrl, false);
    });
  }

  if (prefersReducedMotion || !("IntersectionObserver" in window)) {
    return;
  }

  const revealTargets = document.querySelectorAll(
    ".bc-hero .col-lg-6, " +
      "#browse-categories .container > .d-flex, #browse-categories .bc-hover-card, " +
      "#popular-materials .container > .d-flex, #popular-materials .bc-hover-card, " +
      ".bc-warm-section .container > h5, .bc-warm-section .col-6, " +
      "#why-choose .container > h5, #why-choose .card, " +
      "#featured-stores .container > .d-flex, #featured-stores .bc-hover-card, " +
      ".bc-dark-banner, .bc-orange-banner"
  );
  const revealObserver = new IntersectionObserver(
    (entries) => {
      const visibleCategoryCards = entries
        .filter(
          (entry) =>
            entry.isIntersecting &&
            entry.target.matches("#browse-categories .bc-hover-card")
        )
        .sort((first, second) =>
          first.target.compareDocumentPosition(second.target) &
          Node.DOCUMENT_POSITION_FOLLOWING
            ? -1
            : 1
        );
      visibleCategoryCards.forEach((entry, index) => {
        entry.target.style.setProperty(
          "--bc-reveal-delay",
          `${index * 110}ms`
        );
      });
      entries.forEach((entry) => {
        entry.target.classList.toggle("is-visible", entry.isIntersecting);
      });
    },
    { threshold: 0.14, rootMargin: "0px 0px -24px 0px" }
  );

  revealTargets.forEach((element, index) => {
    element.classList.add("bc-reveal");
    if (element.matches("#browse-categories .bc-hover-card")) {
      element.classList.add("bc-reveal--category");
    } else {
      element.style.setProperty("--bc-reveal-delay", `${(index % 6) * 55}ms`);
    }
    revealObserver.observe(element);
  });
});