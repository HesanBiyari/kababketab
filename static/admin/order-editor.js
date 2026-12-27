const shippingMethod = document.getElementById("id_shipping_method");
const shippingSummary = document.querySelector("[data-order-shipping]");

if (shippingMethod && shippingSummary) {
  const displayShippingMethod = () => {
    shippingSummary.textContent = shippingMethod.value
      ? shippingMethod.selectedOptions[0].textContent.trim()
      : "—";
  };
  shippingMethod.addEventListener("change", displayShippingMethod);
  displayShippingMethod();
}

const pencil = document.querySelector("[data-order-pencil]");
if (pencil) {
  const panel = pencil.closest(".order-items-panel");
  const readout = panel.querySelector("[data-order-item-readout]");
  const itemFields = document.getElementById("order-item-fields");
  const shippingFields = document.getElementById("order-shipping-fields");
  const cost = document.getElementById("id_shipping_cost");
  const currency = new Intl.NumberFormat("fa-IR");
  const toman = (value) => `${currency.format(value)} تومان`;
  let itemsChanged = false;

  function updateAmounts() {
    const priceFields = itemFields.querySelectorAll('tr:not(.empty-form) input[name$="-unit_price"]');
    let subtotal = Number(panel.dataset.orderSubtotal);
    if (itemsChanged && priceFields.length) {
      subtotal = 0;
      priceFields.forEach((price) => {
        const row = price.closest("tr");
        const quantity = row.querySelector('input[name$="-quantity"]');
        if (!quantity || !price.validity.valid || !quantity.validity.valid) return;
        const amount = Number(price.value) * Number(quantity.value);
        subtotal += amount;
        const lineTotal = row.querySelector(".field-line_total");
        if (lineTotal) lineTotal.textContent = toman(amount);
      });
    }
    if (cost.value === "" || !cost.validity.valid) return;
    const shipping = Number(cost.value);
    const total = Math.max(0, subtotal - Number(panel.dataset.orderDiscount)) + shipping + Number(panel.dataset.orderPostalCredit);
    const remaining = Math.max(0, total - Number(panel.dataset.orderWallet));
    const amounts = { subtotal, shipping, total, remaining };
    panel.querySelectorAll("[data-order-amount]").forEach((amount) => {
      amount.textContent = toman(amounts[amount.dataset.orderAmount]);
    });
  }

  function openEditor(focus) {
    readout.hidden = true;
    itemFields.hidden = false;
    shippingFields.hidden = false;
    pencil.hidden = true;
    updateAmounts();
    if (focus) itemFields.querySelector('input[name$="-unit_price"]:not([name*="__prefix__"])')?.focus();
    if (focus && !itemFields.contains(document.activeElement)) cost.focus();
  }

  itemFields.addEventListener("input", (event) => {
    if (event.target.matches('input[name$="-unit_price"], input[name$="-quantity"]')) {
      itemsChanged = true;
      updateAmounts();
    }
  });
  cost.addEventListener("input", updateAmounts);
  pencil.addEventListener("click", () => openEditor(true));
  if (itemFields.hasAttribute("data-order-form-bound")) {
    itemsChanged = true;
    openEditor(false);
  } else {
    pencil.hidden = false;
    readout.hidden = false;
    itemFields.hidden = true;
    shippingFields.hidden = true;
  }
  panel.addEventListener("invalid", () => {
    if (shippingFields.hidden) openEditor(false);
  }, true);
}
