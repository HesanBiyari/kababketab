"use strict";

async function printLabels() {
  const printWindow = window.open("about:blank", "_blank", "popup");
  if (!printWindow) {
    window.alert("برای چاپ برچسب، باز شدن پنجرهٔ چاپ را در مرورگر مجاز کنید.");
    return;
  }
  printWindow.opener = null;

  const printable = printWindow.document.importNode(document.documentElement, true);
  for (const element of printable.querySelectorAll("script, .toolbar, .label-toolbar")) element.remove();

  const stylesLoaded = Array.from(printable.querySelectorAll('link[rel="stylesheet"]'), link =>
    new Promise(resolve => {
      link.addEventListener("load", resolve, { once: true });
      link.addEventListener("error", resolve, { once: true });
    })
  );
  printWindow.document.replaceChild(printable, printWindow.document.documentElement);
  await Promise.all(stylesLoaded);
  await Promise.allSettled(Array.from(printWindow.document.images, image => image.decode()));
  await printWindow.document.fonts.ready;

  if (printWindow.closed) return;
  printWindow.addEventListener("afterprint", () => printWindow.close(), { once: true });
  printWindow.focus();
  printWindow.print();
}

document.getElementById("print-labels").addEventListener("click", printLabels);
document.addEventListener("keydown", event => {
  if ((event.ctrlKey || event.metaKey) && !event.shiftKey && !event.altKey && event.code === "KeyP") {
    event.preventDefault();
    if (!event.repeat) printLabels();
  }
});
