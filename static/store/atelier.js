(() => {
  const doc = document.documentElement;
  const reduced = window.matchMedia("(prefers-reduced-motion: reduce)");
  const finePointer = window.matchMedia("(hover: hover) and (pointer: fine)");

  /* نوار پیشرفت مطالعه */
  const progress = document.querySelector(".scroll-progress");
  const sticky = document.querySelector(".storefront-sticky");
  let ticking = false;
  const updateScroll = () => {
    ticking = false;
    const max = doc.scrollHeight - window.innerHeight;
    const ratio = max > 0 ? Math.min(1, Math.max(0, window.scrollY / max)) : 0;
    if (progress) progress.style.setProperty("--scroll-progress", ratio.toFixed(4));
    if (sticky) sticky.classList.toggle("is-scrolled", window.scrollY > 36);
  };
  const requestScroll = () => {
    if (ticking) return;
    ticking = true;
    requestAnimationFrame(updateScroll);
  };
  window.addEventListener("scroll", requestScroll, { passive: true });
  window.addEventListener("resize", requestScroll, { passive: true });
  updateScroll();

  /* نمایش تدریجی بخش‌ها هنگام اسکرول */
  if (!reduced.matches && "IntersectionObserver" in window) {
    const shelves = document.querySelectorAll(".atelier-hero ~ .book-shelf-section .book-shelf, .atelier-hero ~ #publisher-shelves [data-shelf]");
    const shelfCards = new Set();
    if (shelves.length) {
      const entrances = new IntersectionObserver((entries, observer) => {
        for (const { target, isIntersecting } of entries) {
          if (!isIntersecting) continue;
          target.classList.add("shelf-entered");
          observer.unobserve(target);
        }
      });
      shelves.forEach(shelf => {
        shelf.querySelectorAll(":scope > .bookcard").forEach(card => shelfCards.add(card));
        entrances.observe(shelf);
      });
    }
    const selector = [
      "[data-reveal]",
      ".store-benefit",
      ".home-promo",
      ".book-shelf-section > .sectionhead",
      ".why-kabab-head",
      ".why-kabab-card",
      ".atelier-cta",
      ".pagehead-shop",
      ".shoplayout > *",
      ".product-tabs > details",
      ".publisher-directory-head",
      ".publisher-directory-grid > li",
      ".cartlayout > *",
      ".reading > *",
    ].join(", ");
    const items = [...document.querySelectorAll(selector)].filter((el) =>
      !shelfCards.has(el) && !el.closest(".support-chat, .catalog-panel")
    );
    const groups = new Map();
    items.forEach((el) => {
      el.classList.add("reveal-item");
      const parent = el.parentElement;
      const list = groups.get(parent) || [];
      list.push(el);
      groups.set(parent, list);
    });
    groups.forEach((list) => {
      list.forEach((el, index) => {
        const delay = Math.min(index, 6) * 70;
        el.style.setProperty("--reveal-delay", delay + "ms");
      });
    });
    doc.classList.add("atelier-motion");
    const observer = new IntersectionObserver((entries) => {
      entries.forEach((entry) => {
        if (!entry.isIntersecting) return;
        entry.target.classList.add("is-visible");
        observer.unobserve(entry.target);
      });
    }, { threshold: 0.06, rootMargin: "0px 0px -6% 0px" });
    items.forEach((el) => observer.observe(el));
    /* پس از پایان انیمیشن، متغیر تأخیر پاک شود تا هاورها روان بمانند */
    document.addEventListener("animationend", (event) => {
      if (event.target.classList && event.target.classList.contains("reveal-item")) {
        event.target.style.removeProperty("--reveal-delay");
      }
    });
  }

  /* افکت سه‌بعدی ملایم کارت‌های کتاب */
  if (finePointer.matches && !reduced.matches) {
    const cards = [...document.querySelectorAll(".bookcard:not([data-selected-edition]):not(.search-book)")];
    const reset = (card) => {
      card.style.removeProperty("--tilt-x");
      card.style.removeProperty("--tilt-y");
    };
    cards.forEach((card) => {
      let frame = 0;
      card.addEventListener("pointermove", (event) => {
        if (event.pointerType === "touch") return;
        cancelAnimationFrame(frame);
        frame = requestAnimationFrame(() => {
          const rect = card.getBoundingClientRect();
          if (!rect.width || !rect.height) return;
          const x = (event.clientX - rect.left) / rect.width - 0.5;
          const y = (event.clientY - rect.top) / rect.height - 0.5;
          card.style.setProperty("--tilt-y", (x * 7).toFixed(2) + "deg");
          card.style.setProperty("--tilt-x", (-y * 6).toFixed(2) + "deg");
        });
      });
      card.addEventListener("pointerleave", () => {
        cancelAnimationFrame(frame);
        reset(card);
      });
      card.addEventListener("pointercancel", () => reset(card));
    });
  }

  /* افکت پارالاکس ملایم هیرو */
  const hero = document.querySelector(".atelier-hero");
  if (hero && finePointer.matches && !reduced.matches) {
    hero.addEventListener("pointermove", (event) => {
      const rect = hero.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      const x = (event.clientX - rect.left) / rect.width - 0.5;
      const y = (event.clientY - rect.top) / rect.height - 0.5;
      hero.style.setProperty("--hero-mx", (x * 14).toFixed(1) + "px");
      hero.style.setProperty("--hero-my", (y * 10).toFixed(1) + "px");
    });
    hero.addEventListener("pointerleave", () => {
      hero.style.removeProperty("--hero-mx");
      hero.style.removeProperty("--hero-my");
    });
  }

  /* کنترل تعداد در صفحهٔ محصول */
  document.querySelectorAll("[data-qty-step]").forEach((button) => {
    button.addEventListener("click", () => {
      const wrap = button.closest(".qty-stepper");
      const input = wrap ? wrap.querySelector("input[type='number']") : document.querySelector("#quantity");
      if (!input) return;
      const step = Number(button.dataset.qtyStep) || 0;
      const min = input.min ? Number(input.min) : 1;
      const max = input.max ? Number(input.max) : 100;
      const current = Number(input.value) || min;
      const next = Math.min(max, Math.max(min, current + step));
      if (next === current) return;
      input.value = String(next);
      input.dispatchEvent(new Event("input", { bubbles: true }));
      input.dispatchEvent(new Event("change", { bubbles: true }));
    });
  });

  /* بستن منوی ناوبری هنگام اسکرول افقی در موبایل و شروع دوباره با تغییر جهت */
  reduced.addEventListener?.("change", () => {
    if (reduced.matches) {
      document.querySelectorAll(".reveal-item").forEach((el) => el.classList.add("is-visible"));
    }
  });
})();
