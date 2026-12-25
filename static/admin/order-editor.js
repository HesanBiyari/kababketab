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
