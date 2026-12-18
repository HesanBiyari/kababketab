(() => {
  const editor = document.querySelector(".kb-product-editor");
  if (!editor) return;
  const buttons = [...editor.querySelectorAll("[data-panel]")];
  const panels = [...editor.querySelectorAll("[data-panel-content]")];
  function showPanel(name) {
    buttons.forEach(button => {
      const active = button.dataset.panel === name;
      button.classList.toggle("active", active);
      button.setAttribute("aria-selected", String(active));
      button.setAttribute("role", "tab");
    });
    panels.forEach(panel => {
      panel.hidden = panel.dataset.panelContent !== name;
      panel.setAttribute("role", "tabpanel");
    });
  }
  buttons.forEach(button => button.addEventListener("click", () => showPanel(button.dataset.panel)));
  const errorPanel = panels.find(panel => panel.querySelector(".errorlist"));
  showPanel(errorPanel ? errorPanel.dataset.panelContent : "general");
  const description = editor.querySelector("#id_description");
  const count = editor.querySelector(".kb-word-count");
  if (description && count) {
    const updateCount = () => {
      const words = description.value.trim().split(/\s+/).filter(Boolean).length;
      count.textContent = "تعداد واژه‌ها: " + words.toLocaleString("fa-IR");
    };
    description.addEventListener("input", updateCount);
    updateCount();
  }
})();
