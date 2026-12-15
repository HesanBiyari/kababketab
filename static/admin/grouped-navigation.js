"use strict";

const groups = document.querySelectorAll("#nav-sidebar .kb-admin-group");
if (matchMedia("(hover: hover) and (pointer: fine)").matches) {
  groups.forEach((group) => {
    let openedByHover = false;
    let hoverTimer;
    group.addEventListener("pointerenter", () => {
      hoverTimer = setTimeout(() => {
        if (!group.open) {
          openedByHover = true;
          group.open = true;
        }
      }, 2000);
    });
    group.querySelector("summary").addEventListener("click", (event) => {
      clearTimeout(hoverTimer);
      if (openedByHover && group.open) {
        event.preventDefault();
        openedByHover = false;
      }
    });
    group.addEventListener("pointerleave", () => {
      clearTimeout(hoverTimer);
      if (openedByHover && !group.contains(document.activeElement)) {
        group.open = false;
        openedByHover = false;
      }
    });
    group.addEventListener("focusout", () => {
      if (openedByHover && !group.matches(":hover")) {
        requestAnimationFrame(() => {
          if (!group.contains(document.activeElement)) {
            group.open = false;
            openedByHover = false;
          }
        });
      }
    });
  });
}
