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


const navFilter = document.getElementById("nav-filter");
if (navFilter) {
  const normalize = value => value.trim().replace(/[يى]/g, "ی").replace(/ك/g, "ک");
  let openGroups;
  const filterLinks = () => {
    const query = normalize(navFilter.value);
    if (query && !openGroups) openGroups = new Set([...groups].filter(group => group.open));
    let found = false;
    for (const group of groups) {
      const groupMatch = normalize(group.querySelector("summary").textContent).includes(query);
      let visible = groupMatch;
      for (const item of group.querySelectorAll("li")) {
        item.hidden = !groupMatch && !normalize(item.textContent).includes(query);
        visible ||= !item.hidden;
      }
      group.hidden = !visible;
      if (query) group.open = visible;
      else if (openGroups) group.open = openGroups.has(group);
      found ||= visible;
    }
    if (!query) openGroups = undefined;
    navFilter.classList.toggle("no-results", Boolean(query) && !found);
  };
  navFilter.addEventListener("input", filterLinks);
  navFilter.addEventListener("keyup", filterLinks);
  filterLinks();
}
