(() => {
  const imageSelector = 'img[loading="lazy"]';

  const markLoaded = (image) => {
    image.classList.remove("bc-lazy-image-pending", "bc-lazy-image-failed");
    image.classList.add("bc-lazy-image-loaded");
  };

  const markFailed = (image) => {
    image.classList.remove("bc-lazy-image-pending", "bc-lazy-image-loaded");
    image.classList.add("bc-lazy-image-failed");
  };

  const prepareImage = (image) => {
    if (image.dataset.bcImageLoader === "ready") return;
    image.dataset.bcImageLoader = "ready";
    image.classList.add("bc-lazy-image-pending");
    image.addEventListener("load", () => markLoaded(image), { once: true });
    image.addEventListener(
      "error",
      () => {
        window.requestAnimationFrame(() => {
          if (image.complete && image.naturalWidth === 0) markFailed(image);
        });
      },
      { once: true },
    );

    if (image.complete) {
      if (image.naturalWidth > 0) {
        markLoaded(image);
      } else {
        window.setTimeout(() => {
          if (image.complete && image.naturalWidth === 0) markFailed(image);
        }, 0);
      }
    }
  };

  const prepareImages = (root) => {
    if (root instanceof HTMLImageElement && root.matches(imageSelector)) {
      prepareImage(root);
    }
    root.querySelectorAll?.(imageSelector).forEach(prepareImage);
  };

  prepareImages(document);
  new MutationObserver((mutations) => {
    mutations.forEach((mutation) => {
      mutation.addedNodes.forEach((node) => {
        if (node instanceof Element) prepareImages(node);
      });
    });
  }).observe(document.documentElement, { childList: true, subtree: true });
})();
