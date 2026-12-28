(() => {
  const province = document.getElementById("id_province");
  const city = document.getElementById("id_city");
  const method = document.getElementById("id_shipping_method");
  const radios = Array.from(method.querySelectorAll('input[type="radio"]'));
  const availability = document.getElementById("shipping-availability");
  const description = document.getElementById("shipping-description");
  const summary = document.getElementById("checkout-shipping-summary");
  const shippingCost = document.getElementById("checkout-shipping-cost");
  const totalCost = document.getElementById("checkout-total");
  const payment = document.querySelector(".checkout-payment");
  const gateways = payment.querySelector(".checkout-gateways");
  const paymentSummary = document.getElementById("checkout-payment-summary");
  const walletOption = document.getElementById("checkout-wallet-option");
  const wallet = walletOption.querySelector('input[type="checkbox"]');
  const submit = document.getElementById("checkout-submit");
  const options = JSON.parse(document.getElementById("shipping-options").textContent);
  const number = new Intl.NumberFormat("fa-IR");

  function update() {
    const hasDestination = Boolean(province.value.trim() && city.value.trim());
    const isTehran = province.value.trim().replace(/^استان +/, "") === "تهران"
      && city.value.trim().replace(/^شهر +/, "") === "تهران";
    const allowed = new Set(options.filter(option => hasDestination &&
      (isTehran ? option.tehran : option.other)).map(option => option.code));
    for (const radio of radios) {
      radio.disabled = !allowed.has(radio.value);
      radio.closest("div").hidden = radio.disabled;
      if (radio.disabled) radio.checked = false;
    }
    availability.textContent = !hasDestination
      ? "برای دیدن روش‌های دریافت، استان و شهر را انتخاب کنید."
      : allowed.size ? "" : "برای این مقصد روش دریافت فعالی وجود ندارد.";
    const selectedCode = radios.find(radio => radio.checked)?.value;
    const selected = options.find(option => option.code === selectedCode);
    description.textContent = selected ? selected.description : "";
    const total = selected ? Number(summary.dataset.subtotal) + selected.cost : 0;
    shippingCost.textContent = selected ? `${number.format(selected.cost)} تومان` : "پس از انتخاب روش دریافت";
    totalCost.textContent = selected ? `${number.format(total)} تومان` : "—";
    const walletAvailable = Boolean(selected && total > 0 && Number(payment.dataset.walletBalance) >= total);
    walletOption.hidden = wallet.disabled = !walletAvailable;
    if (!walletAvailable) wallet.checked = false;
    if (gateways) {
      gateways.hidden = wallet.checked;
      for (const option of gateways.querySelectorAll('input[type="radio"]')) {
        option.disabled = wallet.checked;
      }
    }
    paymentSummary.textContent = wallet.checked
      ? `از کیف پول: ${number.format(total)} تومان · ماندهٔ پرداخت: ۰ تومان`
      : "";
    submit.textContent = wallet.checked || !gateways ? "ثبت سفارش" : "ثبت سفارش و پرداخت";
  }

  province.addEventListener("input", update);
  city.addEventListener("input", update);
  method.addEventListener("change", update);
  payment.addEventListener("change", update);
  update();
})();
