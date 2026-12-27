(() => {
  const province = document.getElementById("id_province");
  const city = document.getElementById("id_city");
  const method = document.getElementById("id_shipping_method");
  const radios = Array.from(method.querySelectorAll('input[type="radio"]'));
  const availability = document.getElementById("shipping-availability");
  const description = document.getElementById("shipping-description");
  const summary = document.getElementById("checkout-shipping-summary");
  const payment = document.querySelector(".checkout-payment");
  const paymentSummary = document.getElementById("checkout-payment-summary");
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
    summary.textContent = selected
      ? `هزینه ارسال ${number.format(selected.cost)} تومان · جمع کل ${number.format(total)} تومان`
      : "";
    const useWallet = payment.querySelector('input[value="wallet"]').checked;
    const debit = useWallet ? Math.min(Number(payment.dataset.walletBalance), total) : 0;
    paymentSummary.hidden = !selected || !useWallet;
    paymentSummary.textContent = paymentSummary.hidden ? "" :
      `از کیف پول: ${number.format(debit)} تومان · ماندهٔ پرداخت: ${number.format(total - debit)} تومان`;
  }

  province.addEventListener("input", update);
  city.addEventListener("input", update);
  method.addEventListener("change", update);
  payment.addEventListener("change", update);
  update();
})();
