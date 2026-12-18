(() => {
  const reduced = matchMedia("(prefers-reduced-motion: reduce)");
  const drawer = document.querySelector("#catalog-panel");
  const trigger = document.querySelector(".catalog-trigger");
  trigger?.addEventListener("click", () => drawer.showModal());
  drawer?.addEventListener("click", event => {
    if (event.target === drawer) drawer.close();
  });
  drawer?.addEventListener("close", () => trigger.focus());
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
  if (showcase?.querySelector("[data-showcase-position]")) {
    const covers = [...showcase.querySelectorAll("[data-slot]")];
    const title = showcase.querySelector("[data-showcase-title]");
    const price = showcase.querySelector("[data-showcase-price]");
    const position = showcase.querySelector("[data-showcase-position]");
    const number = new Intl.NumberFormat("fa-IR");
    const rotate = () => {
      for (const cover of covers) {
        cover.dataset.slot = (Number(cover.dataset.slot) + covers.length - 1) % covers.length;
      }
      const active = covers.find(cover => cover.dataset.slot === "0");
      title.href = active.href;
      title.textContent = active.dataset.title;
      price.textContent = active.dataset.price;
      position.textContent = `${number.format(covers.indexOf(active) + 1)} / ${number.format(covers.length)}`;
      if (!reduced.matches) {
        showcase.classList.remove("stage-changed");
        requestAnimationFrame(() => requestAnimationFrame(() => showcase.classList.add("stage-changed")));
      }
    };
    const observer = new IntersectionObserver(([entry]) => {
      showcase.classList.toggle("showcase-in-view", entry.isIntersecting);
    });
    observer.observe(showcase);
    setInterval(() => {
      if (!reduced.matches && !document.hidden && showcase.classList.contains("showcase-in-view") &&
          !showcase.matches(":focus-within")) rotate();
    }, 5500);
  }

  const trail = [];
  let lastTrailPoint;
  let trailIndex = 0;
  let glow;
  let glowFade;
  const layerFor = target => target.closest("dialog[open]") || document.body;

  const paintTrail = (x, y, time, target, contact) => {
    if (reduced.matches) return;
    const dx = x - (lastTrailPoint?.x ?? x);
    const dy = y - (lastTrailPoint?.y ?? y);
    const distance = Math.hypot(dx, dy);
    if (lastTrailPoint && (time - lastTrailPoint.time < 24 || distance < 8)) return;

    const layer = layerFor(target);
    if (!glow) {
      glow = document.createElement("span");
      glow.className = "motion-pointer-glow";
      glow.setAttribute("aria-hidden", "true");
    }
    if (glow.parentElement !== layer) layer.append(glow);
    glow.style.transform = `translate3d(${x - 37}px, ${y - 37}px, 0) scale(${contact ? 1.9 : 1.1})`;
    glowFade?.cancel();
    glowFade = glow.animate([{opacity: .85}, {opacity: 0}], {duration: contact ? 530 : 330, easing: "ease-out"});

    if (lastTrailPoint?.layer === layer && distance < 160) {
      const sample = trailIndex++;
      const index = sample % 18;
      if (!trail[index]) {
        const spark = document.createElement("span");
        spark.className = "motion-pointer-spark";
        spark.setAttribute("aria-hidden", "true");
        trail[index] = {spark};
      }
      const particle = trail[index];
      const {spark} = particle;
      if (spark.parentElement !== layer) layer.append(spark);
      spark.dataset.shape = sample % 5 === 3 ? "diamond" : "streak";
      const scatter = spark.dataset.shape === "diamond" ? Math.min(9, distance * .35) * (sample % 2 ? 1 : -1) : 0;
      spark.style.left = `${x - dx / 2 - dy / distance * scatter}px`;
      spark.style.top = `${y - dy / 2 + dx / distance * scatter}px`;
      spark.style.setProperty("--trail-width", `${Math.min(76, distance * 1.35 + 12)}px`);
      const angle = Math.atan2(dy, dx) * 180 / Math.PI;
      const origin = `translate(-50%, -50%) rotate(${angle}deg)`;
      particle.animation?.cancel();
      particle.animation = spark.animate([
        {transform: `${origin} scale(1)`, opacity: .9},
        {transform: `${origin} translateX(-8px) scale(.38)`, opacity: 0},
      ], {duration: spark.dataset.shape === "streak" ? (contact ? 680 : 510) : 360, easing: "ease-out"});
    }
    lastTrailPoint = {x, y, time, layer};
  };

  document.addEventListener("pointerdown", event => {
    if (reduced.matches || !event.isPrimary || event.button !== 0) return;
    lastTrailPoint = undefined;
    paintTrail(event.clientX, event.clientY, event.timeStamp, event.target, event.pointerType !== "mouse");
    const ring = document.createElement("span");
    ring.className = "motion-tap";
    if (event.pointerType !== "mouse") ring.classList.add("motion-tap-contact");
    ring.setAttribute("aria-hidden", "true");
    ring.style.left = `${event.clientX}px`;
    ring.style.top = `${event.clientY}px`;
    layerFor(event.target).append(ring);
    setTimeout(() => ring.remove(), 780);
  }, {passive: true});

  document.addEventListener("pointermove", event => {
    if (!event.isPrimary || event.pointerType === "touch") return;
    paintTrail(event.clientX, event.clientY, event.timeStamp, event.target, event.pointerType === "pen");
  }, {passive: true});

  // Touch events keep reporting positions while the browser handles native scrolling.
  document.addEventListener("touchmove", event => {
    if (event.touches.length !== 1) return;
    const touch = event.touches[0];
    paintTrail(touch.clientX, touch.clientY, event.timeStamp, event.target, true);
  }, {passive: true});
  for (const type of ["touchend", "touchcancel", "pointerleave"]) {
    document.addEventListener(type, () => { lastTrailPoint = undefined; }, {passive: true});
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
      const ready = isCode ? /^[0-9]{6}$/.test(value) : /^(?:09|(?:0098|98|[+]98)9)[0-9]{9}$/.test(value) && authInput.validity.valid;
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
      selectedCover = link.querySelector("img");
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
  const updateCartShortcut = () => {
    if (cartShortcut && storefrontNav) {
      cartShortcut.hidden = storefrontNav.getBoundingClientRect().bottom > 0;
    }
  };
  if (cartShortcut && storefrontNav) {
    const observer = new IntersectionObserver(updateCartShortcut);
    observer.observe(storefrontNav);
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
