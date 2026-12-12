(() => {
  const reduced = matchMedia("(prefers-reduced-motion: reduce)");
  const drawer = document.querySelector("#catalog-panel");
  const trigger = document.querySelector(".catalog-trigger");
  trigger?.addEventListener("click", () => drawer.showModal());
  drawer?.addEventListener("click", event => {
    if (event.target === drawer) drawer.close();
  });
  drawer?.addEventListener("close", () => trigger.focus());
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

  document.addEventListener("pointerdown", event => {
    if (reduced.matches || event.button !== 0 ||
        !event.target.closest('a[href], button:not(:disabled), summary, input[type="submit"], [role="button"]')) return;
    const ring = document.createElement("span");
    ring.className = "motion-tap";
    ring.setAttribute("aria-hidden", "true");
    ring.style.left = `${event.clientX}px`;
    ring.style.top = `${event.clientY}px`;
    ring.addEventListener("animationend", () => ring.remove(), {once: true});
    document.body.append(ring);
  });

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

  const flightKey = "kabab-cart-cover";
  document.addEventListener("submit", event => {
    if (!event.target.querySelector(".addbtn")) return;
    const image = event.target.closest(".bookcard")?.querySelector(".cover img");
    if (!image || reduced.matches) return;
    const {left, top, width, height} = image.getBoundingClientRect();
    try {
      sessionStorage.setItem(flightKey, JSON.stringify({
        src: image.currentSrc, left, top, width, height, path: location.pathname, at: Date.now(),
      }));
    } catch {}
  });
  try {
    const cover = JSON.parse(sessionStorage.getItem(flightKey));
    sessionStorage.removeItem(flightKey);
    const badge = document.querySelector(".cart-badge");
    if (cover?.src && cover.path === location.pathname && Date.now() - cover.at < 10000 &&
        badge && document.querySelector(".cart-added") && !reduced.matches) {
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
  } catch {}
})();

const supportNotice = document.getElementById("support-notice");
const supportCredit = document.querySelector(".shop-footer-bottom");
if (supportNotice && supportCredit) {
  let dismissed = false;
  let creditVisible = false;
  const noticeKey = "hideSupportStockNotice";
  try {
    dismissed = localStorage.getItem(noticeKey) === "1" || localStorage.getItem("hideStickyNotice") === "1";
  } catch {}

  const updateNotice = () => {
    supportNotice.hidden = dismissed || creditVisible;
  };
  supportNotice.querySelector(".support-notice-close").addEventListener("click", () => {
    dismissed = true;
    updateNotice();
    supportNotice.closest(".support-dock").querySelector(".support-float").focus();
    try { localStorage.setItem(noticeKey, "1"); } catch {}
  });
  const creditObserver = new IntersectionObserver(([entry]) => {
    creditVisible = entry.isIntersecting;
    updateNotice();
  });
  creditObserver.observe(supportCredit);
}
