let cartRequestPending = false;
let noticeTimer;
function cartNotice(message) {
  let notice = document.querySelector("#cart-action-notice");
  if (!notice) {
    notice = document.createElement("div");
    notice.id = "cart-action-notice";
    notice.setAttribute("role", "status");
    document.body.append(notice);
  }
  notice.hidden = false;
  notice.textContent = message;
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => { notice.hidden = true; }, 3500);
}
document.addEventListener("submit", async (event) => {
  const form = event.target;
  if (!form.matches("form[data-cart-add]")) return;
  event.preventDefault();
  if (cartRequestPending) return;
  cartRequestPending = true;
  const button = event.submitter || form.querySelector("button");
  const body = new FormData(form);
  const image = form.closest(".bookcard")?.querySelector(".cover img")
    || (form.closest(".product-actions") && document.querySelector("[data-product-cover] img"));
  const cover = image ? {
    src: image.currentSrc || image.src,
    ...Object.fromEntries(["left", "top", "width", "height"].map(key => [key, image.getBoundingClientRect()[key]])),
    at: Date.now(),
  } : null;
  if (button) button.disabled = true;
  try {
    const response = await fetch(form.action, {method: "POST", headers: {Accept: "application/json"}, body});
    const result = await response.json();
    if (response.ok) {
      document.querySelectorAll(".cart-scroll-shortcut").forEach(link => {
        link.setAttribute("aria-label", `سبد خرید، ${result.count} کالا`);
      });
      if (result.added && cover) document.dispatchEvent(new CustomEvent("cart:added", {detail: {cover}}));
      document.querySelectorAll(".cart-badge,.catalog-count").forEach((badge) => {
        badge.textContent = result.count;
      });
    }
    cartNotice(result.message || "ثبت سبد خرید ممکن نشد.");
  } catch {
    cartNotice("ارتباط با فروشگاه برقرار نشد. سبد خرید را بررسی کنید.");
  } finally {
    cartRequestPending = false;
    if (button) button.disabled = false;
  }
});

document.querySelectorAll("form[data-suggestions]").forEach((form) => {
  const input = form.elements.q;
  const list = document.createElement("ul");
  list.className = "book-suggestions";
  list.setAttribute("aria-label", "پیشنهادهای جست‌وجو");
  list.hidden = true;
  form.append(list);
  list.id = "book-suggestions-" + Array.from(document.forms).indexOf(form);
  input.setAttribute("aria-controls", list.id);
  input.setAttribute("aria-expanded", "false");
  input.setAttribute("role", "combobox");
  input.setAttribute("aria-haspopup", "listbox");
  list.setAttribute("role", "listbox");
  let timer;
  let controller;
  const hide = () => {
    clearTimeout(timer);
    controller?.abort();
    list.hidden = true;
    input.setAttribute("aria-expanded", "false");
  };
  input.addEventListener("input", () => {
    hide();
    const query = input.value.trim();
    if (query.length < 2) return;
    timer = setTimeout(async () => {
      controller = new AbortController();
      try {
        const url = new URL(form.dataset.suggestions, location.href);
        url.searchParams.set("q", query);
        const response = await fetch(url, {signal: controller.signal});
        if (!response.ok) return;
        const {books} = await response.json();
        if (input.value.trim() !== query || !form.contains(document.activeElement)) return;
        list.replaceChildren(...books.map((book) => {
          const item = document.createElement("li");
          const link = document.createElement("a");
          link.href = book.url;
          link.textContent = book.title;
          item.setAttribute("role", "option");
          item.append(link);
          return item;
        }));
        list.hidden = !books.length;
        input.setAttribute("aria-expanded", String(!list.hidden));
      } catch {
        // The regular search form remains available.
      }
    }, 250);
  });
  form.addEventListener("focusout", (event) => {
    if (!form.contains(event.relatedTarget)) hide();
  });
  form.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !list.hidden) {
      event.preventDefault();
      hide();
      input.focus();
    }
    if (list.contains(event.target) && ["ArrowUp", "ArrowDown"].includes(event.key)) {
      event.preventDefault();
      const links = Array.from(list.querySelectorAll("a"));
      const offset = event.key === "ArrowDown" ? 1 : -1;
      (links[links.indexOf(event.target) + offset] || input).focus();
    }
    if (event.key === "ArrowDown" && event.target === input && !list.hidden) {
      event.preventDefault();
      list.querySelector("a")?.focus();
    }
  });
});
