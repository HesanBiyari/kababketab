(() => {
  let panel = document.querySelector("[data-featured-refresh]");
  if (!panel) return;

  function enhanceCarousel(section) {
    const list = section.querySelector(".featured-bestseller-books");
    const books = list ? Array.from(list.children) : [];
    if (books.length < 2) return;

    const links = books.map(book => book.querySelector("a"));
    const controls = document.createElement("div");
    controls.className = "featured-carousel-controls";
    controls.setAttribute("role", "group");
    controls.setAttribute("aria-label", "ورق‌زدن کتاب‌ها");
    const button = (label, className, action, text = "") => {
      const control = document.createElement("button");
      control.type = "button";
      control.className = className;
      control.setAttribute("aria-label", label);
      control.textContent = text;
      control.addEventListener("click", action);
      controls.append(control);
      return control;
    };
    let active = 0;
    const show = index => {
      const focusedLink = links.includes(document.activeElement);
      active = (index + books.length) % books.length;
      books.forEach((book, position) => {
        let slot = (position - active + books.length) % books.length;
        if (slot > Math.floor(books.length / 2)) slot -= books.length;
        book.dataset.slot = String(-slot);
        links[position].tabIndex = slot ? -1 : 0;
        dots[position].setAttribute("aria-current", slot ? "false" : "true");
      });
      if (focusedLink) links[active].focus({preventScroll: true});
    };

    button("کتاب قبلی", "featured-carousel-arrow", () => show(active - 1), "›");
    const dots = links.map((link, index) => {
      const title = link.querySelector("img")?.alt;
      return button(title || `کتاب ${index + 1}`, "featured-carousel-dot", () => show(index));
    });
    button("کتاب بعدی", "featured-carousel-arrow", () => show(active + 1), "‹");
    list.after(controls);
    section.dataset.carousel = "";
    show(active);

    section.addEventListener("keydown", event => {
      if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
      event.preventDefault();
      show(active + (event.key === "ArrowLeft" ? 1 : -1));
    });
    let start;
    let lastSwipe = -Infinity;
    list.addEventListener("pointerdown", event => {
      if (event.pointerType === "touch" && event.isPrimary) {
        start = {x: event.clientX, y: event.clientY};
      }
    });
    list.addEventListener("pointercancel", () => { start = undefined; });
    list.addEventListener("pointerup", event => {
      if (!start || !event.isPrimary) return;
      const dx = event.clientX - start.x;
      const dy = event.clientY - start.y;
      start = undefined;
      if (Math.abs(dx) >= 32 && Math.abs(dx) > Math.abs(dy)) {
        lastSwipe = performance.now();
        show(active + (dx > 0 ? 1 : -1));
      }
    });
    list.addEventListener("click", event => {
      if (performance.now() - lastSwipe < 350) event.preventDefault();
    });
  }

  enhanceCarousel(panel);

  const nextRefresh = () => {
    const delay = Number(panel.dataset.featuredRefresh);
    return delay ? Date.now() + delay : Infinity;
  };
  let expires = nextRefresh();
  let timer;
  let refreshing = false;
  const inUse = () => panel.contains(document.activeElement)
    || (matchMedia("(hover: hover)").matches && panel.matches(":hover"));
  const schedule = () => {
    clearTimeout(timer);
    if (!document.hidden && !refreshing && Number.isFinite(expires)) {
      timer = setTimeout(refresh, Math.max(1000, expires - Date.now()));
    }
  };
  const refresh = async () => {
    if (document.hidden) return;
    expires = Date.now() + 60_000;
    refreshing = true;
    try {
      if (inUse()) return;
      const response = await fetch(panel.dataset.featuredUrl, {cache: "no-store"});
      if (response.ok) {
        const fragment = new DOMParser().parseFromString(await response.text(), "text/html");
        const updated = fragment.querySelector("[data-featured-refresh]");
        if (updated && !document.hidden && !inUse()) {
          panel.replaceWith(updated);
          panel = updated;
          enhanceCarousel(panel);
          expires = nextRefresh();
        }
      }
    } catch {
      // Keep the current books and retry after a transient network failure.
    } finally {
      refreshing = false;
      schedule();
    }
  };
  document.addEventListener("visibilitychange", schedule);
  schedule();
})();
