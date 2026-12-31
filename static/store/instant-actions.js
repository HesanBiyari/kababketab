let cartQueue = Promise.resolve();
let cartRedirecting = false;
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
document.addEventListener("submit", event => {
  const form = event.target;
  if (!form.matches("form[data-cart-add]")) return;
  event.preventDefault();
  if (cartRedirecting) return;
  const action = form.action;
  const body = new FormData(form);
  const image = form.closest(".bookcard")?.querySelector(".cover img")
    || (form.closest(".product-actions") && document.querySelector("[data-product-cover] img"));
  const cover = image ? {
    src: image.currentSrc || image.src,
    ...Object.fromEntries(["left", "top", "width", "height"].map(key => [key, image.getBoundingClientRect()[key]])),
    at: Date.now(),
  } : null;
  // The cart is stored in the session. Send each tap after the previous
  // response so concurrent requests do not overwrite one another.
  cartQueue = cartQueue.then(() => {
    if (!cartRedirecting) return addToCart(action, body, cover);
  });
});

window.addEventListener("pageshow", () => { cartRedirecting = false; });

async function addToCart(action, body, cover) {
  try {
    const response = await fetch(action, {method: "POST", headers: {Accept: "application/json"}, body});
    const result = await response.json();
    if (result.redirect) {
      cartRedirecting = true;
      window.location.assign(result.redirect);
      return;
    }
    if (response.ok) {
      document.querySelectorAll(".cart-scroll-shortcut").forEach(link => {
        link.setAttribute("aria-label", `سبد خرید، ${result.count} کالا`);
      });
      if (result.added && cover) document.dispatchEvent(new CustomEvent("cart:added", {detail: {cover}}));
      document.querySelectorAll(".cart-badge,.catalog-count").forEach((badge) => {
        badge.textContent = badge.id === "header-cart-count"
          ? Number(result.count).toLocaleString("fa-IR", {useGrouping: false})
          : result.count;
      });
    }
    cartNotice(result.message || "ثبت سبد خرید ممکن نشد.");
  } catch {
    cartNotice("ارتباط با فروشگاه برقرار نشد. سبد خرید را بررسی کنید.");
  }
}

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
  input.setAttribute("aria-autocomplete", "list");
  list.setAttribute("role", "listbox");
  let timer;
  let controller;
  let activeIndex = -1;
  const select = (index) => {
    const options = list.querySelectorAll('[role="option"]');
    activeIndex = index >= 0 && index < options.length ? index : -1;
    options.forEach((option, i) => option.setAttribute("aria-selected", String(i === activeIndex)));
    if (activeIndex === -1) {
      input.removeAttribute("aria-activedescendant");
    } else {
      input.setAttribute("aria-activedescendant", options[activeIndex].id);
      options[activeIndex].scrollIntoView({block: "nearest"});
    }
  };
  const hide = () => {
    clearTimeout(timer);
    controller?.abort();
    form.removeAttribute("data-suggestions-loading");
    list.hidden = true;
    input.setAttribute("aria-expanded", "false");
    select(-1);
  };
  input.addEventListener("input", () => {
    hide();
    const query = input.value.trim();
    if (query.length < 2) return;
    timer = setTimeout(async () => {
      const request = new AbortController();
      controller = request;
      form.setAttribute("data-suggestions-loading", "");
      try {
        const url = new URL(form.dataset.suggestions, location.href);
        url.searchParams.set("q", query);
        const response = await fetch(url, {signal: request.signal});
        if (!response.ok) return;
        const {books} = await response.json();
        if (request.signal.aborted || input.value.trim() !== query || !form.contains(document.activeElement)) return;
        list.replaceChildren(...books.map((book, index) => {
          const item = document.createElement("li");
          const link = document.createElement("a");
          link.href = book.url;
          link.textContent = book.title;
          link.id = `${list.id}-option-${index}`;
          link.tabIndex = -1;
          link.setAttribute("role", "option");
          link.setAttribute("aria-selected", "false");
          item.setAttribute("role", "presentation");
          item.append(link);
          return item;
        }));
        list.hidden = !books.length;
        input.setAttribute("aria-expanded", String(!list.hidden));
      } catch {
        // The regular search form remains available.
      } finally {
        if (controller === request) form.removeAttribute("data-suggestions-loading");
      }
    }, 250);
  });
  form.addEventListener("focusout", (event) => {
    if (!form.contains(event.relatedTarget)) hide();
  });
  list.addEventListener("mousedown", (event) => {
    if (event.button === 0 && event.target.closest('[role="option"]')) event.preventDefault();
  });
  form.addEventListener("keydown", (event) => {
    if (list.hidden) return;
    if (event.key === "Escape") {
      event.preventDefault();
      hide();
      input.focus();
    }
    if (event.target !== input || event.isComposing) return;
    if (["ArrowUp", "ArrowDown"].includes(event.key)) {
      event.preventDefault();
      const lastIndex = list.querySelectorAll('[role="option"]').length - 1;
      if (event.key === "ArrowDown") select(Math.min(activeIndex + 1, lastIndex));
      else select(activeIndex < 0 ? lastIndex : activeIndex - 1);
    }
    if (event.key === "Enter" && activeIndex >= 0) {
      event.preventDefault();
      list.querySelector('[aria-selected="true"]')?.click();
    }
  });
});
