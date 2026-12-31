if (typeof HTMLDialogElement !== "undefined") {
  document.querySelectorAll(".search-book").forEach(card => {
    if (card.querySelector("[data-book-details]")) card.classList.add("has-mobile-details");
  });

  let panel;
  let opener;
  document.addEventListener("click", event => {
    const trigger = event.target.closest("[data-book-details]");
    if (!trigger) return;
    const card = trigger.closest(".search-book");

    if (!panel) {
      panel = document.createElement("dialog");
      panel.className = "book-details-sheet";
      panel.setAttribute("aria-labelledby", "book-sheet-label");
      panel.innerHTML = '<header><h2 id="book-sheet-label">اطلاعات نسخه</h2><button type="button" autofocus>بستن</button></header><div class="sheet-body"></div><footer></footer>';
      panel.querySelector("header button").addEventListener("click", () => panel.close());
      panel.addEventListener("click", event => {
        if (event.target === panel) panel.close();
      });
      panel.addEventListener("close", () => opener?.focus({preventScroll: true}));
      document.body.append(panel);
    }

    opener = trigger;
    const body = panel.querySelector(".sheet-body");
    const footer = panel.querySelector("footer");
    body.replaceChildren();
    footer.replaceChildren();
    const title = document.createElement("h2");
    title.textContent = card.querySelector(".bookinfo :is(h1,h3)")?.textContent.trim();
    body.append(title);
    card.querySelectorAll(".bookinfo > p:not(:has(.stars)), .search-book-facts").forEach(detail => {
      body.append(detail.cloneNode(true));
    });

    const price = card.querySelector(".search-book-purchase > .price");
    if (price) footer.append(price.cloneNode(true));
    const form = card.querySelector(".search-book-purchase form");
    if (form) {
      const buy = document.createElement("button");
      buy.type = "button";
      buy.className = "btn";
      buy.textContent = "خرید";
      buy.setAttribute("aria-label", "افزودن به سبد خرید");
      buy.addEventListener("click", () => {
        panel.close();
        form.requestSubmit(form.querySelector(".addbtn"));
      });
      footer.append(buy);
    }
    panel.showModal();
  });
}
