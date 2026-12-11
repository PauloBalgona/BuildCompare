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
  document.querySelectorAll("[data-auto-carousel]").forEach((carousel) => {
    const track = carousel.querySelector("[data-carousel-track]");
    if (!track) return;

    let userPaused = prefersReducedMotion;
    let pointerIsOver = false;
    let focusIsWithin = false;
    let interactionPauseUntil = 0;
    let hasOverflow = false;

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
  });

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
      entries.forEach((entry) => {
        entry.target.classList.toggle("is-visible", entry.isIntersecting);
      });
    },
    { threshold: 0.14, rootMargin: "0px 0px -24px 0px" }
  );

  revealTargets.forEach((element, index) => {
    element.classList.add("bc-reveal");
    element.style.setProperty("--bc-reveal-delay", `${(index % 6) * 55}ms`);
    revealObserver.observe(element);
  });
});