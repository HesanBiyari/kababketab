(() => {
  const input = document.getElementById("searchbar");
  if (!input || !window.kbBookSuggestUrl) return;
  let list = document.getElementById("book-search-suggestions");
  if (!list) {
    list = document.createElement("datalist");
    list.id = "book-search-suggestions";
    document.body.appendChild(list);
  }
  input.setAttribute("list", list.id);
  input.setAttribute("autocomplete", "off");
  input.placeholder = "عنوان فارسی/لاتین، نویسنده، مترجم، ناشر یا شابک را جست‌وجو کنید";
  let timer;
  input.addEventListener("input", () => {
    window.clearTimeout(timer);
    const term = input.value.trim();
    if (!term) { list.replaceChildren(); return; }
    timer = window.setTimeout(async () => {
      try {
        const response = await fetch(window.kbBookSuggestUrl + "?q=" + encodeURIComponent(term), {headers: {"X-Requested-With": "XMLHttpRequest"}});
        if (!response.ok) return;
        const data = await response.json();
        list.replaceChildren(...data.suggestions.map(item => {
          const option = document.createElement("option");
          option.value = item.value;
          option.label = item.label;
          return option;
        }));
      } catch (_) {}
    }, 140);
  });
})();
