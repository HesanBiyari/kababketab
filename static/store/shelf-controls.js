document.querySelectorAll("[data-shelf]").forEach((track) => {
  const frame = document.createElement("div");
  frame.className = "shelf-frame";
  track.before(frame);
  frame.append(track);

  const rtl = getComputedStyle(track).direction === "rtl";
  const forward = rtl ? -1 : 1;
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
  let wheelTimer;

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

  track.addEventListener("wheel", (event) => {
    if (event.ctrlKey || event.shiftKey || Math.abs(event.deltaX) >= Math.abs(event.deltaY)) return;
    const position = Math.abs(track.scrollLeft);
    const scale = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? track.clientWidth : 1;
    const distance = event.deltaY * scale;
    const target = Math.min(scrollLimit(), Math.max(0, position + distance));
    if (Math.abs(target - position) < 1) return;

    event.preventDefault();
    track.classList.add("shelf-wheel-active");
    track.scrollLeft = forward * target;
    clearTimeout(wheelTimer);
    wheelTimer = setTimeout(() => track.classList.remove("shelf-wheel-active"), 160);
  }, { passive: false });
  if (!track.hasAttribute("tabindex")) track.tabIndex = 0;
  track.addEventListener("scroll", update, { passive: true });
  new ResizeObserver(update).observe(track);
  update();
});
