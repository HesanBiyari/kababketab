(() => {
  const bar = document.querySelector(".storefront-sticky");
  if (!bar) return;
  const mobile = matchMedia("(max-width: 760px)");
  const search = bar.querySelector("#header-search");
  const input = search.querySelector('[name="q"]');
  const toggle = bar.querySelector(".mobile-search");
  const menu = bar.querySelector("#catalog-panel");
  const phones = document.querySelector(".topbar-phones");
  const phoneHome = phones.parentElement;
  let last = 0, distance = 0, frame = 0;

  function setSearch(open) {
    bar.classList.toggle("search-open", open);
    toggle.setAttribute("aria-expanded", String(open));
    toggle.setAttribute("aria-label", open ? "بستن جست‌وجو" : "باز کردن جست‌وجو");
    if (open) input.focus({preventScroll: true});
  }
  function state(next) {
    if (bar.dataset.header === next) return;
    bar.dataset.header = next;
    distance = 0;
    if (next === "full") setSearch(false);
  }
  function position() {
    return Math.max(0, Math.min(scrollY, document.documentElement.scrollHeight - innerHeight));
  }
  function update() {
    frame = 0;
    if (!mobile.matches) return;
    const y = position();
    // Let the remaining header scroll out with the document near its start.
    if (y < 160 || last < 160) bar.style.setProperty("--travel", (-y) + "px");
    const delta = y - last;
    last = y;
    if (y === 0) return state("full");
    if (menu.open || bar.classList.contains("search-open") || search.contains(document.activeElement)
        || bar.matches(":has(:focus-visible)")) {
      distance = 0;
      return;
    }
    if (delta * distance < 0) distance = 0;
    distance += delta;
    if (distance >= 20) state("hidden");
    else if (distance <= -20 && bar.dataset.header !== "full") state("compact");
  }
  function layout() {
    setSearch(false);
    last = position();
    bar.style.setProperty("--travel", (-last) + "px");
    distance = 0;
    if (mobile.matches) {
      menu.querySelector(".catalog-content").prepend(phones);
    } else {
      phoneHome.prepend(phones);
    }
    state(mobile.matches && last > 0 ? "compact" : "full");
  }
  toggle.addEventListener("click", () => setSearch(!bar.classList.contains("search-open")));
  document.addEventListener("pointerdown", e => {
    if (!bar.contains(e.target)) setSearch(false);
  });
  bar.addEventListener("keydown", e => {
    if (e.key === "Escape" && bar.classList.contains("search-open")) {
      setSearch(false);
      toggle.focus({preventScroll: true});
    }
  });
  bar.addEventListener("focusin", () => {
    if (bar.dataset.header === "hidden") state("compact");
  });
  bar.addEventListener("focusout", e => {
    if (!bar.contains(e.relatedTarget) && !menu.open) setSearch(false);
  });
  menu.addEventListener("close", () => { last = position(); distance = 0; });
  mobile.addEventListener("change", layout);
  addEventListener("scroll", () => {
    if (mobile.matches && !frame) frame = requestAnimationFrame(update);
  }, {passive: true});
  layout();
  bar.classList.add("adaptive");
})();
