(() => {
  const searchTrigger = document.querySelector("[data-customer-search-open]");
  const searchOverlay = document.querySelector("[data-customer-search-overlay]");
  const searchForm = searchOverlay?.querySelector("[data-customer-search-form]");
  const searchInput = searchOverlay?.querySelector("[data-customer-search-input]");
  const searchSuggestions = searchOverlay?.querySelector(
    "[data-customer-search-suggestions]",
  );
  const searchPrompt = searchOverlay?.querySelector(
    "[data-customer-search-prompt]",
  );
  const noSearchMatches = searchOverlay?.querySelector(
    "[data-customer-search-no-matches]",
  );
  const searchError = searchOverlay?.querySelector(
    "[data-customer-search-error]",
  );
  const searchHistoryList = searchOverlay?.querySelector("[data-customer-search-history]");
  const searchHistoryEmpty = searchOverlay?.querySelector(
    "[data-customer-search-history-empty]",
  );
  const clearSearchHistoryButton = searchOverlay?.querySelector(
    "[data-customer-search-clear-history]",
  );
  const searchStatus = searchOverlay?.querySelector("[data-customer-search-status]");
  const searchHistoryKey = "buildcompare.customer.recent-searches";

  if (
    searchTrigger &&
    searchOverlay &&
    searchForm &&
    searchInput &&
    searchSuggestions &&
    searchPrompt &&
    noSearchMatches &&
    searchError &&
    searchHistoryList &&
    searchHistoryEmpty &&
    clearSearchHistoryButton &&
    searchStatus
  ) {
    let suggestionTimer;
    let suggestionRequest;

    function getRecentSearches() {
      let savedSearches;
      try {
        savedSearches = window.localStorage.getItem(searchHistoryKey);
      } catch (error) {
        if (error instanceof DOMException && error.name === "SecurityError") {
          searchStatus.textContent = "Recent searches are unavailable in this browser.";
          return [];
        }
        throw error;
      }

      if (!savedSearches) return [];

      let parsedSearches;
      try {
        parsedSearches = JSON.parse(savedSearches);
      } catch (error) {
        if (!(error instanceof SyntaxError)) throw error;
        searchStatus.textContent = "Saved search history could not be read.";
        return [];
      }

      if (!Array.isArray(parsedSearches)) return [];
      return parsedSearches
        .filter((term) => typeof term === "string")
        .map((term) => term.trim())
        .filter(Boolean)
        .slice(0, 8);
    }

    function renderRecentSearches() {
      const recentSearches = getRecentSearches();
      searchHistoryList.replaceChildren();
      clearSearchHistoryButton.hidden = recentSearches.length === 0;
      searchHistoryEmpty.hidden = recentSearches.length > 0;

      recentSearches.forEach((term) => {
        const chip = document.createElement("button");
        chip.type = "button";
        chip.className = "customer-search-history-item";
        chip.dataset.customerSearchHistoryItem = "";
        chip.textContent = term;
        searchHistoryList.append(chip);
      });
    }

    function renderSearchSuggestions(items) {
      searchSuggestions.replaceChildren();
      items.forEach((item) => {
        const card = document.createElement("button");
        card.type = "button";
        card.className = "customer-search-suggestion";
        card.dataset.customerSearchSuggestion = "";
        card.dataset.searchTerm = item.name;

        const imageFrame = document.createElement("span");
        imageFrame.className = "customer-search-suggestion-image";
        const image = document.createElement("img");
        image.src = item.image_url;
        image.alt = "";
        image.loading = "lazy";
        image.decoding = "async";
        image.onerror = () => {
          image.onerror = null;
          image.src = searchForm.dataset.placeholderImage;
        };
        imageFrame.append(image);

        const name = document.createElement("span");
        name.className = "customer-search-suggestion-name";
        name.textContent = item.name;

        const category = document.createElement("span");
        category.className = "customer-search-suggestion-category";
        category.textContent = item.category;

        const specification = document.createElement("span");
        specification.className = "customer-search-suggestion-specification";
        specification.textContent = [item.brand, item.specification]
          .filter(Boolean)
          .join(" · ");

        const price = document.createElement("span");
        price.className = "customer-search-suggestion-price";
        price.textContent = item.price;

        const store = document.createElement("span");
        store.className = "customer-search-suggestion-store";
        store.textContent = item.store;

        card.append(imageFrame, name, category, specification, price, store);
        searchSuggestions.append(card);
      });
    }

    function cancelSuggestionRequest() {
      window.clearTimeout(suggestionTimer);
      suggestionRequest?.abort();
      suggestionRequest = null;
    }

    async function fetchSearchSuggestions(query) {
      const requestController = new AbortController();
      suggestionRequest = requestController;
      const parameters = new URLSearchParams(new FormData(searchForm));
      parameters.set("q", query);
      const requestUrl = new URL(
        searchForm.dataset.suggestionsUrl,
        window.location.href,
      );
      requestUrl.search = parameters.toString();

      try {
        const response = await fetch(requestUrl, {
          headers: { Accept: "application/json" },
          signal: requestController.signal,
        });
        if (!response.ok) {
          throw new Error(`Suggestion request failed with ${response.status}.`);
        }

        const payload = await response.json();
        if (!Array.isArray(payload.suggestions)) {
          throw new Error("Suggestion response did not contain a result list.");
        }
        if (searchInput.value.trim() !== query) return;

        renderSearchSuggestions(payload.suggestions);
        noSearchMatches.hidden = payload.suggestions.length > 0;
        searchPrompt.hidden = true;
        searchError.hidden = true;
        searchSuggestions.setAttribute("aria-busy", "false");
        searchStatus.textContent = `${payload.suggestions.length} relevant material suggestions found.`;
      } catch (error) {
        if (error.name === "AbortError") return;
        console.error("Customer material suggestions failed.", error);
        searchPrompt.hidden = true;
        searchError.hidden = false;
        searchSuggestions.setAttribute("aria-busy", "false");
        searchStatus.textContent =
          "Suggestions could not be loaded. Press Search to continue.";
      } finally {
        if (suggestionRequest === requestController) {
          suggestionRequest = null;
        }
      }
    }

    function updateSearchSuggestions() {
      cancelSuggestionRequest();
      renderSearchSuggestions([]);
      noSearchMatches.hidden = true;
      searchError.hidden = true;
      const query = searchInput.value.trim();
      searchOverlay.classList.toggle("has-search-query", query.length > 0);
      if (query.length < 3) {
        searchPrompt.hidden = false;
        searchPrompt.textContent =
          "Type at least 3 characters to see relevant matches.";
        searchSuggestions.setAttribute("aria-busy", "false");
        searchStatus.textContent =
          "Type at least 3 characters to see relevant matches.";
        return;
      }

      searchPrompt.hidden = false;
      searchPrompt.textContent = "Finding relevant materials…";
      searchSuggestions.setAttribute("aria-busy", "true");
      searchStatus.textContent = "Searching relevant materials.";
      suggestionTimer = window.setTimeout(
        () => fetchSearchSuggestions(query),
        180,
      );
    }

    function showSearch() {
      searchOverlay.hidden = false;
      searchOverlay.setAttribute("aria-hidden", "false");
      document.body.classList.add("customer-search-open");
      renderRecentSearches();
      updateSearchSuggestions();
      searchInput.focus();
    }

    function openSearch() {
      if (!searchOverlay.hidden) return;
      const currentState =
        window.history.state && typeof window.history.state === "object"
          ? window.history.state
          : {};
      window.history.pushState(
        { ...currentState, customerSearchOverlay: true },
        "",
        window.location.href,
      );
      showSearch();
    }

    function hideSearch() {
      cancelSuggestionRequest();
      searchSuggestions.setAttribute("aria-busy", "false");
      searchOverlay.hidden = true;
      searchOverlay.setAttribute("aria-hidden", "true");
      document.body.classList.remove("customer-search-open");
      searchTrigger.focus();
    }

    function closeSearch() {
      const shouldReturnToPreviousState =
        window.history.state?.customerSearchOverlay === true;
      hideSearch();
      if (shouldReturnToPreviousState) window.history.back();
    }

    function submitSearch(term) {
      searchInput.value = term;
      searchForm.requestSubmit();
    }

    searchTrigger.addEventListener("click", openSearch);
    searchOverlay
      .querySelector("[data-customer-search-close]")
      ?.addEventListener("click", closeSearch);
    searchOverlay.addEventListener("click", (event) => {
      if (event.target === searchOverlay) closeSearch();
    });
    searchOverlay.addEventListener("keydown", (event) => {
      if (event.key === "Escape") {
        closeSearch();
        return;
      }

      if (event.key !== "Tab") return;
      const focusableElements = [
        ...searchOverlay.querySelectorAll(
          "button:not([disabled]):not([hidden]), input:not([disabled])",
        ),
      ];
      const firstElement = focusableElements[0];
      const lastElement = focusableElements[focusableElements.length - 1];
      if (
        event.shiftKey &&
        firstElement &&
        document.activeElement === firstElement
      ) {
        event.preventDefault();
        lastElement.focus();
      } else if (
        !event.shiftKey &&
        lastElement &&
        document.activeElement === lastElement
      ) {
        event.preventDefault();
        firstElement.focus();
      }
    });
    window.addEventListener("popstate", () => {
      if (window.history.state?.customerSearchOverlay === true) {
        showSearch();
      } else if (!searchOverlay.hidden) {
        hideSearch();
      }
    });

    searchInput.addEventListener("input", updateSearchSuggestions);
    searchForm.addEventListener("submit", (event) => {
      const term = searchInput.value.trim();
      if (!term) {
        event.preventDefault();
        searchInput.focus();
        return;
      }

      searchInput.value = term;
      const recentSearches = getRecentSearches().filter(
        (recentTerm) => recentTerm.toLocaleLowerCase() !== term.toLocaleLowerCase(),
      );
      recentSearches.unshift(term);
      cancelSuggestionRequest();

      try {
        window.localStorage.setItem(
          searchHistoryKey,
          JSON.stringify(recentSearches.slice(0, 8)),
        );
      } catch (error) {
        if (
          error instanceof DOMException &&
          ["QuotaExceededError", "SecurityError"].includes(error.name)
        ) {
          searchStatus.textContent =
            "Search will continue, but this recent search could not be saved.";
        } else {
          throw error;
        }
      }
    });

    searchHistoryList.addEventListener("click", (event) => {
      const chip = event.target.closest("[data-customer-search-history-item]");
      if (chip) submitSearch(chip.textContent);
    });

    searchSuggestions.addEventListener("click", (event) => {
      const suggestion = event.target.closest("[data-customer-search-suggestion]");
      if (suggestion) {
        submitSearch(suggestion.dataset.searchTerm || "");
      }
    });

    clearSearchHistoryButton.addEventListener("click", () => {
      try {
        window.localStorage.removeItem(searchHistoryKey);
        searchStatus.textContent = "Recent searches cleared.";
      } catch (error) {
        if (error instanceof DOMException && error.name === "SecurityError") {
          searchStatus.textContent = "Recent searches could not be cleared.";
        } else {
          throw error;
        }
      }
      renderRecentSearches();
    });
  }

  const sidebar = document.querySelector("#customerSidebar");
  const openButton = document.querySelector("[data-customer-sidebar-open]");
  const backdrop = document.querySelector(".customer-sidebar-backdrop");
  const closeButtons = document.querySelectorAll("[data-customer-sidebar-close]");

  if (!sidebar || !openButton || !backdrop) return;

  function setSidebarOpen(isOpen) {
    document.body.classList.toggle("customer-sidebar-open", isOpen);
    backdrop.classList.toggle("is-visible", isOpen);
    openButton.setAttribute("aria-expanded", String(isOpen));
    sidebar.setAttribute("aria-hidden", String(!isOpen && window.innerWidth <= 960));
  }

  openButton.addEventListener("click", () => setSidebarOpen(true));
  closeButtons.forEach((button) => {
    button.addEventListener("click", () => setSidebarOpen(false));
  });
  sidebar.querySelectorAll("a.customer-nav-item").forEach((link) => {
    link.addEventListener("click", () => setSidebarOpen(false));
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") setSidebarOpen(false);
  });
  window.addEventListener("resize", () => {
    if (window.innerWidth > 960) setSidebarOpen(false);
  });
})();
