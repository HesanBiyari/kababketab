(() => {
  let gesture;
  document.addEventListener("pointerdown", (event) => {
    const card = event.target.closest("[data-clickable-book]");
    if (!event.isPrimary) return;
    gesture = card && {card, id: event.pointerId, x: event.clientX, y: event.clientY, moved: false};
  }, {passive: true});
  const checkMovement = (event) => {
    if (gesture?.id === event.pointerId && Math.hypot(event.clientX - gesture.x, event.clientY - gesture.y) > 8) {
      gesture.moved = true;
    }
  };
  document.addEventListener("pointermove", checkMovement, {passive: true});
  document.addEventListener("pointerup", checkMovement, {passive: true});
  document.addEventListener("pointercancel", (event) => {
    if (gesture?.id === event.pointerId) gesture.moved = true;
  }, {passive: true});
  document.addEventListener("click", (event) => {
    if (event.detail && gesture?.moved && gesture.card.contains(event.target)) {
      event.preventDefault();
      event.stopPropagation();
    }
    gesture = undefined;
  }, true);
})();
