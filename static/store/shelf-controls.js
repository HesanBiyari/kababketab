document.querySelectorAll("[data-shelf]").forEach((track) => {
  const frame = document.createElement("div");
  frame.className = "shelf-frame";
  track.before(frame);
  frame.append(track);

  const rtl = getComputedStyle(track).direction === "rtl";
  const forward = rtl ? -1 : 1;
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");

  const makeButton = (title, arrow, direction, placement) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "shelf-arrow shelf-arrow-" + placement;
    button.setAttribute("aria-label", title);
    button.textContent = arrow;
    button.addEventListener("click", () => {
      track.scrollBy({
        left: direction * Math.floor(track.clientWidth * 0.8),
        behavior: reducedMotion.matches ? "instant" : "smooth",
      });
    });
    frame.append(button);
    return button;
  };

  const previous = makeButton("کتاب‌های قبلی", rtl ? "→" : "←", -forward, "start");
  const next = makeButton("کتاب‌های بعدی", rtl ? "←" : "→", forward, "end");
  const scrollLimit = () => track.scrollWidth - track.clientWidth;
  const update = () => {
    const end = scrollLimit();
    const position = Math.abs(track.scrollLeft);
    previous.hidden = next.hidden = end <= 2;
    previous.disabled = position <= 2;
    next.disabled = position >= end - 2;
  };

  if (!track.hasAttribute("tabindex")) track.tabIndex = 0;
  track.addEventListener("scroll", update, { passive: true });
  new ResizeObserver(update).observe(track);
  update();
});
