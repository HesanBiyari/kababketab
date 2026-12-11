document.querySelectorAll("[data-shelf]").forEach((track) => {
  const toolbar = document.createElement("div");
  toolbar.className = "shelf-controls";
  const rtl = getComputedStyle(track).direction === "rtl";
  const makeButton = (title, arrow, direction) => {
    const button = document.createElement("button");
    button.type = "button";
    button.setAttribute("aria-label", title);
    button.textContent = arrow;
    button.addEventListener("click", () => {
      const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      track.scrollBy({ left: direction * Math.floor(track.clientWidth * 0.8), behavior: reducedMotion ? "instant" : "smooth" });
    });
    toolbar.append(button);
    return button;
  };
  const previous = makeButton("قبلی", rtl ? "→" : "←", rtl ? 1 : -1);
  const next = makeButton("بعدی", rtl ? "←" : "→", rtl ? -1 : 1);
  const update = () => {
    const end = track.scrollWidth - track.clientWidth;
    const position = Math.abs(track.scrollLeft);
    toolbar.hidden = end <= 2;
    previous.disabled = position <= 2;
    next.disabled = position >= end - 2;
  };
  track.before(toolbar);
  track.addEventListener("scroll", update, { passive: true });
  new ResizeObserver(update).observe(track);
  update();
});
