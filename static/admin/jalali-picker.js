(() => {
  const { today, years } = JSON.parse(document.getElementById("jalali-picker-data").textContent);
  const months = ["فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور", "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند"];
  const weekdays = ["شنبه", "یکشنبه", "دوشنبه", "سه‌شنبه", "چهارشنبه", "پنجشنبه", "جمعه"];
  const fa = (value) => String(value).replace(/[0-9]/g, (digit) => "۰۱۲۳۴۵۶۷۸۹"[digit]);
  const dateParts = (value) => value.trim().replace(/[۰-۹٠-٩]/g, (digit) =>
    String("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩".indexOf(digit) % 10)).split("/").map(Number);
  const [todayYear, todayMonth, todayDay] = dateParts(today);

  document.querySelectorAll("[data-jalali-picker]").forEach((picker) => {
    const input = picker.querySelector("input");
    const toggle = picker.querySelector(".jalali-picker-toggle");
    const panel = picker.querySelector(".jalali-picker-panel");
    const controls = document.createElement("div");
    controls.className = "jalali-picker-controls";
    const days = document.createElement("div");
    days.className = "jalali-picker-days";

    function select(label, options) {
      const field = document.createElement("select");
      field.setAttribute("aria-label", label);
      options.forEach(([value, name]) => field.add(new Option(name, value)));
      field.addEventListener("change", renderDays);
      return field;
    }

    const yearSelect = select("سال شمسی", Object.keys(years).map((year) => [year, fa(year)]));
    const monthSelect = select("ماه شمسی", months.map((month, index) => [index + 1, month]));
    controls.append(monthSelect, yearSelect);
    panel.append(controls, days);

    function close(restoreFocus) {
      panel.hidden = true;
      toggle.setAttribute("aria-expanded", "false");
      if (restoreFocus) toggle.focus();
    }

    function renderDays() {
      const year = Number(yearSelect.value);
      const month = Number(monthSelect.value);
      const [firstWeekday, lastMonthLength] = years[year];
      const daysInMonth = [...Array(6).fill(31), ...Array(5).fill(30), lastMonthLength];
      const offset = (firstWeekday + daysInMonth.slice(0, month - 1).reduce((sum, length) => sum + length, 0)) % 7;
      const [selectedYear, selectedMonth, selectedDay] = dateParts(input.value);
      days.replaceChildren();
      weekdays.forEach((weekday) => {
        const label = document.createElement("span");
        label.textContent = weekday[0];
        label.title = weekday;
        days.append(label);
      });
      for (let day = 1; day <= daysInMonth[month - 1]; day++) {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = fa(day);
        button.setAttribute("aria-label", `${fa(day)} ${months[month - 1]} ${fa(year)}`);
        if (day === 1) button.style.gridColumnStart = String(offset + 1);
        const selected = year === selectedYear && month === selectedMonth && day === selectedDay;
        button.setAttribute("aria-pressed", String(selected));
        if (year === todayYear && month === todayMonth && day === todayDay) {
          button.setAttribute("aria-current", "date");
        }
        button.addEventListener("click", () => {
          input.value = fa([year, month, day].map((part) => String(part).padStart(2, "0")).join("/"));
          input.dispatchEvent(new Event("change", { bubbles: true }));
          close(false);
          input.focus();
        });
        days.append(button);
      }
    }

    toggle.hidden = false;
    toggle.addEventListener("click", () => {
      if (!panel.hidden) {
        close(false);
        return;
      }
      const [year, month] = dateParts(input.value);
      const valid = years[year] && month >= 1 && month <= 12;
      yearSelect.value = valid ? year : todayYear;
      monthSelect.value = valid ? month : todayMonth;
      renderDays();
      panel.hidden = false;
      toggle.setAttribute("aria-expanded", "true");
      monthSelect.focus();
    });
    picker.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && !panel.hidden) {
        event.preventDefault();
        close(true);
      }
    });
    document.addEventListener("click", (event) => {
      if (!picker.contains(event.target) && !panel.hidden) close(false);
    });
  });
})();
