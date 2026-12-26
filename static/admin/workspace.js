"use strict";
{
  const menu = document.querySelector(".kb-workspace-mobile");
  if (menu) {
    document.addEventListener("click", event => {
      if (menu.open && !menu.contains(event.target)) menu.open = false;
    });
    document.addEventListener("keydown", event => {
      if (event.key === "Escape" && menu.open) {
        menu.open = false;
        menu.querySelector("summary").focus();
      }
    });
    matchMedia("(min-width: 851px)").addEventListener("change", event => {
      if (event.matches) menu.open = false;
    });
  }
}
