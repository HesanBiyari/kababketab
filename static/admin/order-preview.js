(() => {
  const dialog = document.getElementById("kb-order-preview");
  if (!dialog || !dialog.showModal) return;
  const content = dialog.querySelector(".kb-order-preview-content");
  let pending;
  dialog.addEventListener("close", () => {
    pending?.abort();
    content.replaceChildren();
  });
  document.addEventListener("click", async event => {
    const link = event.target.closest(".kb-order-preview");
    if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    pending?.abort();
    const controller = new AbortController();
    pending = controller;
    content.textContent = "در حال بارگیری سفارش…";
    if (!dialog.open) dialog.showModal();
    try {
      const result = await fetch(link.href, {signal: controller.signal, cache: "no-store"});
      if (!result.ok || result.redirected) throw new Error();
      const html = await result.text();
      if (!controller.signal.aborted) content.innerHTML = html;
    } catch {
      if (!controller.signal.aborted) content.textContent = "پیش‌نمایش باز نشد. دوباره تلاش کنید.";
    }
  });
})();
