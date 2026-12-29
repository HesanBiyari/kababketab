(() => {
  const mobile = matchMedia("(max-width: 760px)");
  const support = document.querySelector(".header-account .support-dock");
  if (support) {
    const position = document.createComment("support link in desktop header");
    support.before(position);
    const placeSupport = () => {
      if (mobile.matches) {
        document.querySelector("#support-chat").before(support);
        support.classList.add("mobile-support-dock");
      } else {
        position.after(support);
        support.classList.remove("mobile-support-dock");
      }
    };
    mobile.addEventListener("change", placeSupport);
    placeSupport();
  }

  const reduced = matchMedia("(prefers-reduced-motion: reduce)");
  if (!reduced.matches && "IntersectionObserver" in window) {
    const reveal = new IntersectionObserver((entries, observer) => {
      for (const {target, isIntersecting} of entries) {
        if (!isIntersecting) continue;
        target.classList.add("store-enter");
        observer.unobserve(target);
      }
    }, {threshold: 0.12});
    for (const target of document.querySelectorAll(
      "[data-store-reveal], .bookgrid .bookcard:not([data-selected-edition]), .book-shelf .bookcard"
    )) {
      reveal.observe(target);
    }
  }

  const ticker = document.querySelector("[data-home-ticker]");
  if (!ticker || !("ResizeObserver" in window) || !("IntersectionObserver" in window)) return;
  const viewport = ticker.querySelector(".home-ticker-window");
  const track = ticker.querySelector(".home-ticker-track");
  const items = ticker.querySelector(".home-ticker-items");
  const toggle = ticker.querySelector(".home-ticker-toggle");
  const speed = Math.max(15, Math.min(100, Number(ticker.dataset.speed) || 45));
  let animation;
  let visible = false;
  let paused = false;
  let hovered = false;
  let distance = 0;

  const syncPlayback = () => {
    if (!animation) return;
    if (paused || hovered || !visible || document.hidden) animation.pause();
    else animation.play();
  };
  const layout = () => {
    const enabled = !reduced.matches && typeof track.animate === "function";
    toggle.hidden = !enabled;
    ticker.classList.toggle("has-motion", enabled);
    const width = enabled ? items.getBoundingClientRect().width : 0;
    const copies = width > 0 ? Math.max(1, Math.ceil(viewport.clientWidth / width)) : 0;
    const nextDistance = copies * width;
    if (nextDistance === distance) return;

    animation?.cancel();
    animation = undefined;
    distance = nextDistance;
    track.replaceChildren(items);
    if (!copies) return;
    for (let index = 1; index < copies * 2; index++) {
      const duplicate = items.cloneNode(true);
      duplicate.setAttribute("aria-hidden", "true");
      track.append(duplicate);
    }
    animation = track.animate(
      [{transform: "translateX(0)"}, {transform: `translateX(-${distance}px)`}],
      {duration: distance * 1000 / speed, iterations: Infinity}
    );
    syncPlayback();
  };

  toggle.addEventListener("click", () => {
    paused = !paused;
    toggle.setAttribute("aria-pressed", String(paused));
    syncPlayback();
  });
  viewport.addEventListener("pointerenter", event => {
    if (event.pointerType === "mouse") {
      hovered = true;
      syncPlayback();
    }
  });
  viewport.addEventListener("pointerleave", () => {
    hovered = false;
    syncPlayback();
  });
  document.addEventListener("visibilitychange", syncPlayback);
  reduced.addEventListener("change", layout);
  const intersection = new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting;
    syncPlayback();
  });
  intersection.observe(ticker);
  const resize = new ResizeObserver(layout);
  resize.observe(viewport);
  resize.observe(items);
  layout();
})();
