(() => {
  "use strict";

  const province = document.getElementById("id_province");
  const city = document.getElementById("id_city");
  const data = document.getElementById("destination-choices");
  if (!province || !city || !data) return;

  const destinations = JSON.parse(data.textContent);
  const normalize = value => value.replace(/[يى]/g, "ی").replace(/ك/g, "ک").replace(/[\s\u200c]/g, "");

  function makeCombobox(select) {
    const wrapper = document.createElement("div");
    wrapper.className = "destination-combobox";

    const input = document.createElement("input");
    input.type = "text";
    input.id = select.id + "-search";
    input.autocomplete = "off";
    input.required = select.required;
    input.setAttribute("role", "combobox");
    input.setAttribute("aria-autocomplete", "list");
    input.setAttribute("aria-expanded", "false");
    for (const attribute of ["aria-describedby", "aria-invalid"]) {
      if (select.hasAttribute(attribute)) input.setAttribute(attribute, select.getAttribute(attribute));
    }
    for (const label of Array.from(select.labels)) label.htmlFor = input.id;

    const list = document.createElement("div");
    list.id = select.id + "-options";
    list.className = "destination-options";
    list.setAttribute("role", "listbox");
    list.hidden = true;
    input.setAttribute("aria-controls", list.id);
    wrapper.append(input, list);
    select.before(wrapper);
    select.hidden = true;
    select.required = false;

    let activeIndex = -1;

    function close() {
      list.hidden = true;
      activeIndex = -1;
      input.setAttribute("aria-expanded", "false");
      input.removeAttribute("aria-activedescendant");
    }

    function sync() {
      input.value = select.value;
      input.disabled = select.disabled;
      input.placeholder = select.options[0].text;
      input.setCustomValidity("");
      close();
    }

    function updateSelection(value) {
      if (select.value === value) return;
      select.value = value;
      select.dispatchEvent(new Event("change", { bubbles: true }));
      select.dispatchEvent(new Event("input", { bubbles: true }));
    }

    function choose(option) {
      updateSelection(option.dataset.value);
      sync();
    }

    function show(query = "") {
      const needle = normalize(query);
      const options = Array.from(select.options).slice(1);
      const matches = options.filter(option => normalize(option.value).includes(needle));
      list.replaceChildren();
      for (const [index, option] of matches.entries()) {
        const row = document.createElement("div");
        row.id = list.id + "-" + index;
        row.dataset.value = option.value;
        row.textContent = option.text;
        row.setAttribute("role", "option");
        row.setAttribute("aria-selected", "false");
        list.append(row);
      }
      activeIndex = -1;
      input.removeAttribute("aria-activedescendant");
      list.hidden = !matches.length;
      input.setAttribute("aria-expanded", String(!list.hidden));
      list.scrollTop = 0;
    }

    input.addEventListener("click", () => {
      if (list.hidden) show(select.value === input.value ? "" : input.value);
    });
    input.addEventListener("input", () => {
      const needle = normalize(input.value);
      const match = Array.from(select.options).find(option => normalize(option.value) === needle);
      updateSelection(match?.value || "");
      input.setCustomValidity(input.value && (!needle || !match) ? "یکی از گزینه‌های فهرست را انتخاب کنید." : "");
      show(input.value);
    });
    input.addEventListener("blur", close);
    input.addEventListener("keydown", event => {
      if (event.isComposing) return;
      if (event.key === "Escape" && !list.hidden) {
        event.preventDefault();
        close();
      } else if (event.key === "Enter" && !list.hidden) {
        event.preventDefault();
        choose(list.children[activeIndex] || list.firstElementChild);
      } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        if (list.hidden) show(select.value === input.value ? "" : input.value);
        if (!list.children.length) return;
        list.children[activeIndex]?.setAttribute("aria-selected", "false");
        activeIndex = event.key === "ArrowDown"
          ? Math.min(activeIndex + 1, list.children.length - 1)
          : activeIndex < 0 ? list.children.length - 1 : Math.max(activeIndex - 1, 0);
        const active = list.children[activeIndex];
        active.setAttribute("aria-selected", "true");
        input.setAttribute("aria-activedescendant", active.id);
        active.scrollIntoView({ block: "nearest" });
      }
    });
    list.addEventListener("mousedown", event => event.preventDefault());
    list.addEventListener("click", event => {
      const option = event.target.closest('[role="option"]');
      if (option) choose(option);
    });

    sync();
    return sync;
  }

  makeCombobox(province);
  const syncCity = makeCombobox(city);

  function showCities(selected) {
    const chosen = province.value;
    const options = Object.hasOwn(destinations, chosen) ? destinations[chosen] : [];
    city.disabled = !chosen;
    city.replaceChildren(new Option(chosen ? "شهر را انتخاب کنید" : "ابتدا استان را انتخاب کنید", ""));
    for (const [value, label] of options) city.add(new Option(label, value));
    city.value = selected;
    syncCity();
  }

  province.addEventListener("change", () => showCities(""));
  showCities(city.value);
})();
