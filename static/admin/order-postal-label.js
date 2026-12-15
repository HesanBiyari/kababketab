document.getElementById("print-labels").addEventListener("click", () => window.print());
const orderDate = new Intl.DateTimeFormat("fa-IR-u-ca-persian", {
  timeZone: "Asia/Tehran",
  dateStyle: "short",
  timeStyle: "short",
});
for (const date of document.querySelectorAll(".postal-label time")) {
  date.textContent = orderDate.format(new Date(date.dateTime));
}
