(() => {
  let panel = document.querySelector("[data-featured-refresh]");
  if (!panel) return;

  let expires = Date.now() + Number(panel.dataset.featuredRefresh);
  let timer;
  const schedule = () => {
    clearTimeout(timer);
    if (!document.hidden) timer = setTimeout(refresh, Math.max(1000, expires - Date.now()));
  };
  const refresh = async () => {
    if (document.hidden) return;
    expires = Date.now() + 60_000;
    try {
      const response = await fetch(panel.dataset.featuredUrl, {cache: "no-store"});
      if (response.ok) {
        const fragment = new DOMParser().parseFromString(await response.text(), "text/html");
        const updated = fragment.querySelector("[data-featured-refresh]");
        if (updated?.querySelector(".featured-bestseller-cover") && !panel.contains(document.activeElement)) {
          updated.classList.add("store-ajax-enter");
          panel.replaceWith(updated);
          panel = updated;
          expires = Date.now() + Number(panel.dataset.featuredRefresh);
        }
      }
    } catch {
      // Keep the current cover and retry after a transient network failure.
    } finally {
      schedule();
    }
  };
  document.addEventListener("visibilitychange", schedule);
  schedule();
})();
