(() => {
  const reduced = matchMedia("(prefers-reduced-motion: reduce)");
  const drawer = document.querySelector("#catalog-panel");
  const trigger = document.querySelector(".catalog-trigger");
  trigger?.addEventListener("click", () => {
    drawer.showModal();
    trigger.setAttribute("aria-expanded", "true");
  });
  drawer?.addEventListener("click", event => {
    if (event.target === drawer) drawer.close();
  });
  drawer?.addEventListener("close", () => {
    trigger.setAttribute("aria-expanded", "false");
    trigger.focus();
  });
  const filters = document.querySelector(".filter-panel");
  if (filters) filters.open = matchMedia("(min-width: 901px)").matches;
  const walletNav = document.querySelector(".wallet-account-nav");
  if (walletNav) walletNav.open = matchMedia("(min-width: 761px)").matches;
  const aboutMenu = document.querySelector(".about-dropdown");
  if (aboutMenu) {
    document.addEventListener("pointerdown", event => {
      if (aboutMenu.open && !aboutMenu.contains(event.target)) aboutMenu.open = false;
    });
    document.addEventListener("keydown", event => {
      if (event.key === "Escape" && aboutMenu.open) {
        aboutMenu.open = false;
        aboutMenu.querySelector("summary").focus();
      }
    });
  }
  const showcase = document.querySelector("[data-showcase]");
  const showcaseControls = showcase?.querySelector("[data-showcase-controls]");
  if (showcaseControls) {
    const covers = [...showcase.querySelectorAll("[data-slot]")];
    const title = showcase.querySelector("[data-showcase-title]");
    const price = showcase.querySelector("[data-showcase-price]");
    const more = showcase.querySelector("[data-showcase-more]");
    const moreTitle = more?.querySelector("[data-showcase-more-title]");
    const position = showcase.querySelector("[data-showcase-position]");
    const number = new Intl.NumberFormat("fa-IR");
    const autoplay = showcaseControls.querySelector("[data-showcase-autoplay]");
    const rotate = (step) => {
      for (const cover of covers) {
        cover.dataset.slot = (Number(cover.dataset.slot) + covers.length - step) % covers.length;
      }
      const active = covers.find(cover => cover.dataset.slot === "0");
      title.href = active.href;
      title.textContent = active.dataset.title;
      if (price) price.textContent = active.dataset.price;
      if (more) more.href = active.href;
      if (moreTitle) moreTitle.textContent = " دربارهٔ " + active.dataset.title;
      position.textContent = `${number.format(covers.indexOf(active) + 1)} / ${number.format(covers.length)}`;
      if (!reduced.matches) {
        showcase.classList.remove("stage-changed");
        requestAnimationFrame(() => requestAnimationFrame(() => showcase.classList.add("stage-changed")));
      }
    };
    showcaseControls.hidden = false;
    for (const button of showcaseControls.querySelectorAll("[data-showcase-step]")) {
      button.addEventListener("click", () => rotate(Number(button.dataset.showcaseStep)));
    }
    const stage = showcase.querySelector(".showcase-stage");
    let touchStart;
    let preventCoverClick = false;
    stage.addEventListener("pointerdown", (event) => {
      preventCoverClick = false;
      if (event.pointerType === "touch" && event.isPrimary) touchStart = event;
    });
    stage.addEventListener("pointercancel", () => { touchStart = undefined; });
    stage.addEventListener("pointerup", (event) => {
      if (event.pointerId !== touchStart?.pointerId) return;
      const horizontal = event.clientX - touchStart.clientX;
      const vertical = event.clientY - touchStart.clientY;
      touchStart = undefined;
      if (Math.abs(horizontal) >= 40 && Math.abs(horizontal) > Math.abs(vertical)) {
        rotate(horizontal > 0 ? 1 : -1);
        preventCoverClick = true;
      }
    });
    stage.addEventListener("click", (event) => {
      if (preventCoverClick && event.detail) event.preventDefault();
      preventCoverClick = false;
    }, {capture: true});

    let timer;
    let inView = false;
    const syncAutoplay = () => {
      clearInterval(timer);
      autoplay.disabled = reduced.matches;
      if (inView && !document.hidden && !reduced.matches && autoplay.getAttribute("aria-pressed") === "true") {
        timer = setInterval(() => {
          if (!showcase.matches(":hover, :focus-within")) rotate(1);
        }, 5500);
      }
    };
    autoplay.addEventListener("click", () => {
      autoplay.setAttribute("aria-pressed", autoplay.getAttribute("aria-pressed") !== "true");
      syncAutoplay();
    });
    const stageVisibility = new IntersectionObserver(([entry]) => {
      inView = entry.isIntersecting;
      syncAutoplay();
    });
    stageVisibility.observe(showcase);
    document.addEventListener("visibilitychange", syncAutoplay);
    reduced.addEventListener("change", syncAutoplay);
    syncAutoplay();
  }

  if (!reduced.matches && "IntersectionObserver" in window) {
    const sections = document.querySelectorAll("[data-editorial-reveal]");
    if (sections.length) {
      const reveal = new IntersectionObserver((entries, observer) => {
        for (const entry of entries) {
          if (entry.isIntersecting) {
            entry.target.classList.add("editorial-enter");
            observer.unobserve(entry.target);
          }
        }
      }, { threshold: 0.1 });
      for (const section of sections) reveal.observe(section);
    }
  }

  const authInput = document.querySelector(".phone-auth-field input");
  if (authInput) {
    const field = authInput.parentElement;
    const marks = [...field.querySelectorAll(".phone-auth-meter i")];
    const isCode = authInput.id === "sms-code";
    const plainDigits = "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩";
    const showProgress = () => {
      const value = authInput.value.replace(/[۰-۹٠-٩]/g, digit => plainDigits.indexOf(digit) % 10).replace(/[\s()\-]/g, "");
      const count = (value.match(/[0-9]/g) || []).length;
      const ready = isCode ? count === authInput.maxLength && count === value.length : /^(?:09|(?:0098|98|[+]98)9)[0-9]{9}$/.test(value) && authInput.validity.valid;
      const progress = isCode ? count : Math.floor(count * marks.length / 11);
      marks.forEach((mark, index) => mark.classList.toggle("is-filled", index < progress));
      field.dataset.state = ready ? "ready" : "";
    };
    const showError = () => {
      field.dataset.state = "error";
      if (reduced.matches) return;
      field.querySelector(".phone-auth-particles")?.remove();
      const particles = document.createElement("span");
      particles.className = "phone-auth-particles";
      particles.setAttribute("aria-hidden", "true");
      [..."۳۷۲۹۶"].forEach((value, index) => {
        const glyph = document.createElement("b");
        glyph.textContent = value;
        glyph.style.setProperty("--start", `${12 + 17 * index}%`);
        glyph.style.setProperty("--delay", `${index * 45}ms`);
        glyph.style.setProperty("--turn", `${(index - 2) * 23}deg`);
        particles.append(glyph);
      });
      field.append(particles);
      setTimeout(() => particles.remove(), 850);
    };
    authInput.addEventListener("input", () => {
      authInput.removeAttribute("aria-invalid");
      showProgress();
    });
    authInput.addEventListener("invalid", showError);
    showProgress();
    if (authInput.getAttribute("aria-invalid") === "true") showError();
  }

  let selectedCover;
  document.addEventListener("click", event => {
    const link = event.target.closest("[data-book-link]");
    selectedCover = undefined;
    if (link && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) {
      selectedCover = link.querySelector("img") || link.closest("[data-clickable-book]")?.querySelector(".cover img");
    }
  });
  const nameCover = (transition, image) => {
    if (!transition || !image || reduced.matches) return;
    image.style.viewTransitionName = "book-cover";
    transition.finished.catch(() => {}).finally(() => { image.style.viewTransitionName = ""; });
  };
  window.addEventListener("pageswap", event => nameCover(event.viewTransition, selectedCover));
  window.addEventListener("pagereveal", event => {
    nameCover(event.viewTransition, document.querySelector("[data-product-cover] img"));
  });

  const storefrontNav = document.querySelector(".storefront-nav");
  const cartShortcut = document.querySelector(".cart-scroll-shortcut");
  const storefrontHeader = document.querySelector(".storefront-sticky > .header");
  const mobileHeader = matchMedia("(max-width: 760px)");
  const updateCartShortcut = () => {
    cartShortcut.hidden = mobileHeader.matches
      ? window.scrollY < (storefrontHeader?.offsetHeight || 60)
      : storefrontNav.getBoundingClientRect().bottom > 0;
  };
  if (cartShortcut && storefrontNav) {
    const observer = new IntersectionObserver(updateCartShortcut);
    observer.observe(storefrontNav);
    window.addEventListener("scroll", () => {
      if (mobileHeader.matches) updateCartShortcut();
    }, {passive: true});
    mobileHeader.addEventListener("change", updateCartShortcut);
    window.addEventListener("pageshow", updateCartShortcut);
    updateCartShortcut();
  }

  const flightKey = "kabab-cart-cover";
  document.addEventListener("submit", event => {
    if (event.target.matches("[data-cart-add]") || !event.target.querySelector(".addbtn")) return;
    const image = event.target.closest(".bookcard")?.querySelector(".cover img")
      || (event.target.closest(".product-actions") && document.querySelector("[data-product-cover] img"));
    if (!image || reduced.matches) return;
    const {left, top, width, height} = image.getBoundingClientRect();
    try {
      sessionStorage.setItem(flightKey, JSON.stringify({
        src: image.currentSrc || image.src, left, top, width, height, at: Date.now(),
      }));
    } catch {}
  });
  const animateCartCover = (cover) => {
    const badge = cartShortcut && !cartShortcut.hidden
      ? cartShortcut.querySelector(".cart-badge")
      : document.querySelector(".header-account .cart-badge");
    if (cover?.src && Date.now() - cover.at < 10000 &&
        badge && !reduced.matches) {
      const target = badge.getBoundingClientRect();
      const image = document.createElement("img");
      image.className = "cart-cover-flight";
      image.alt = "";
      image.src = cover.src;
      Object.assign(image.style, {
        left: `${cover.left}px`, top: `${cover.top}px`,
        width: `${cover.width}px`, height: `${cover.height}px`, transformOrigin: "top left",
      });
      document.body.append(image);
      image.animate([
        {transform: "translate(0, 0) scale(1)", opacity: .9},
        {transform: `translate(${target.left - cover.left}px, ${target.top - cover.top}px) scale(.12)`, opacity: .2},
      ], {duration: 380, easing: "cubic-bezier(.2,.75,.3,1)"}).finished.then(() => {
        image.remove();
        badge.classList.add("cart-bump");
      }, () => image.remove());
    }
  };
  document.addEventListener("cart:added", event => animateCartCover(event.detail.cover));
  try {
    const cover = JSON.parse(sessionStorage.getItem(flightKey));
    sessionStorage.removeItem(flightKey);
    if (document.querySelector(".cart-added")) animateCartCover(cover);
  } catch {}
})();
