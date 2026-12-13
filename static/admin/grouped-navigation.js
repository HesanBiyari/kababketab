"use strict";

const groups = document.querySelectorAll("#nav-sidebar .kb-admin-group");
if (matchMedia("(hover: hover) and (pointer: fine)").matches) {
  groups.forEach((group) => {
    let openedByHover = false;
    group.addEventListener("pointerenter", () => {
      if (!group.open) {
        openedByHover = true;
        group.open = true;
      }
    });
    group.querySelector("summary").addEventListener("click", (event) => {
      if (openedByHover && group.open) {
        event.preventDefault();
        openedByHover = false;
      }
    });
    group.addEventListener("pointerleave", () => {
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
