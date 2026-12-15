(() => {
  const province = document.getElementById("id_province");
  const city = document.getElementById("id_city");
  const method = document.getElementById("id_shipping_method");
  const description = document.getElementById("shipping-description");
  const summary = document.getElementById("checkout-shipping-summary");
  const options = JSON.parse(document.getElementById("shipping-options").textContent);
  const number = new Intl.NumberFormat("fa-IR");

  function update() {
    const hasDestination = Boolean(province.value.trim() && city.value.trim());
    const isTehran = province.value.trim().replace(/^استان +/, "") === "تهران"
      && city.value.trim().replace(/^شهر +/, "") === "تهران";
    const allowed = new Set(options.filter(option => hasDestination &&
      (isTehran ? option.tehran : option.other)).map(option => option.code));
    Array.from(method.options).slice(1).forEach(option => {
      option.hidden = option.disabled = !allowed.has(option.value);
    });
    if (!allowed.has(method.value)) method.value = "";
    const selected = options.find(option => option.code === method.value);
    description.textContent = selected ? selected.description : "";
    summary.textContent = selected
      ? `هزینه ارسال ${number.format(selected.cost)} تومان · جمع کل ${number.format(Number(summary.dataset.subtotal) + selected.cost)} تومان`
      : "";
  }

  province.addEventListener("input", update);
  city.addEventListener("input", update);
  method.addEventListener("change", update);
  update();
})();
