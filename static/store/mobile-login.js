(() => {
  const timer = document.querySelector("[data-otp-seconds]");
  if (!timer) return;
  const display = timer.querySelector("time");
  const readyAt = Date.now() + Number(timer.dataset.otpSeconds) * 1000;
  const format = new Intl.NumberFormat("fa-IR", { minimumIntegerDigits: 2, useGrouping: false });

  function tick() {
    const seconds = Math.max(0, Math.ceil((readyAt - Date.now()) / 1000));
    if (seconds === 0) {
      window.clearInterval(interval);
      timer.hidden = true;
      document.querySelectorAll("[data-otp-wait]").forEach(button => { button.disabled = false; });
      document.querySelector("[data-otp-status]").textContent = "اکنون می‌توانید کد تازه درخواست کنید.";
      return;
    }
    display.textContent = format.format(Math.floor(seconds / 60)) + ":" + format.format(seconds % 60);
  }

  const interval = window.setInterval(tick, 1000);
  document.addEventListener("visibilitychange", tick);
})();
