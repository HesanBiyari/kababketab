"use strict";

const province = document.getElementById("id_province");
const city = document.getElementById("id_city");
const data = document.getElementById("destination-choices");

if (province && city && data) {
  const destinations = JSON.parse(data.textContent);
  const fields = [province, city].map(select => {
    const search = document.createElement("input");
    search.type = "search";
    search.dir = "rtl";
    search.className = "destination-search";
    search.placeholder = select === province ? "جست‌وجوی استان" : "جست‌وجوی شهر";
    search.setAttribute("aria-label", search.placeholder);
    search.setAttribute("aria-controls", select.id);
    search.autocomplete = "off";
    select.before(search);
    search.addEventListener("keydown", event => {
      if (event.key === "Enter") {
        event.preventDefault();
        select.focus();
      }
    });
    return search;
  });
  const [provinceSearch, citySearch] = fields;
  const normalize = value => value.replace(/[يى]/g, "ی").replace(/ك/g, "ک").replace(/[\s\u200c]/g, "");
  const provinceOptions = Array.from(province.options).slice(1).map(option => [option.value, option.text]);

  function fill(select, options, query, empty, selected) {
    const normalized = normalize(query);
    select.replaceChildren(new Option(empty, ""));
    for (const [value, label] of options) {
      if (value === selected || normalize(label).includes(normalized)) {
        select.add(new Option(label, value));
      }
    }
    select.value = selected;
  }

  function showCities(selected = city.value) {
    const chosen = province.value;
    const options = Object.hasOwn(destinations, chosen) ? destinations[chosen] : [];
    city.disabled = citySearch.disabled = !chosen;
    fill(city, options, citySearch.value, chosen ? "شهر را انتخاب کنید" : "ابتدا استان را انتخاب کنید", selected);
  }

  provinceSearch.addEventListener("input", () => {
    fill(province, provinceOptions, provinceSearch.value, "استان را انتخاب کنید", province.value);
  });
  citySearch.addEventListener("input", () => showCities());
  province.addEventListener("change", () => {
    citySearch.value = "";
    showCities("");
    city.dispatchEvent(new Event("input", { bubbles: true }));
  });
  city.addEventListener("change", () => city.dispatchEvent(new Event("input", { bubbles: true })));
  showCities();
}
