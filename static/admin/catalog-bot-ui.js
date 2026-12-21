document.addEventListener("DOMContentLoaded", () => {
  const mode = document.getElementById("id_mode");
  const preview = document.getElementById("id_preview");
  const help = document.getElementById("catalog-mode-help");
  const submit = document.getElementById("catalog-submit");
  if (!mode || !preview) return;

  const messages = {
    live_import: "لینک یا کد یک اثر از ایران‌کتاب را وارد کنید؛ تمام نسخه‌های ناشران و مترجمان مختلف مستقل دریافت و از ثبت تکراری جلوگیری می‌شود.",
    live_fast: "قیمت پشت جلد با سرعت بالا از API ساختاریافته ناشر (هر صفحه ۱۰۰ کتاب) دریافت می‌شود و موجودی فقط در صورت نیاز از صفحه اثر استعلام می‌گردد.",
    live_price: "فقط قیمت پشت جلد کتاب‌ها به‌روزرسانی می‌شود؛ وضعیت موجودی تغییر نمی‌کند.",
    live_stock: "فقط وضعیت موجودی از صفحه مشترک اثر (با کش اشتراکی نسخه‌ها) بررسی می‌شود؛ قیمت و معرفی دست‌نخورده می‌مانند.",
    live_both: "قیمت، موجودی و معرفی‌های خالی از صفحه مشترک اثر به‌روزرسانی می‌شوند.",
    live_desc: "فقط معرفی کتاب‌های فاقد توضیحات (و در صورت نبود، شناسه اثر) تکمیل می‌شود. معرفی معتبر قبلی بازنویسی نمی‌شود.",
    live_group: "محصولات فاقد شناسه اثر به‌صورت تدریجی از ایران‌کتاب گروه‌بندی می‌شوند؛ هیچ محصولی ادغام یا حذف نمی‌شود.",
    live_meta: "مشخصات چاپ و معرفی‌های خالی بدون تغییر قیمت و موجودی تکمیل می‌شوند.",
    live_covers: "تصویر جلد نسخه منطبق از ایران‌کتاب دریافت و ذخیره می‌شود.",
    live_rebuild: "هشدار: بازسازی سراسری بدون فیلتر می‌تواند منابع قدیمی را حذف کند. حتماً ابتدا پیش‌نمایش بگیرید."
  };

  function setVisible(id, show) {
    const el = document.getElementById(id);
    if (!el) return;
    el.hidden = !show;
    el.querySelectorAll("input,textarea,select").forEach(input => {
      input.disabled = !show;
    });
  }

  function render() {
    const current = mode.value;
    const isImport = current === "live_import";
    setVisible("catalog-publisher", !isImport);
    setVisible("catalog-limit", !isImport);
    setVisible("catalog-codes", true);
    setVisible("catalog-confirm", current === "live_rebuild" && !preview.checked);
    if (help) {
      help.textContent = messages[current] || "عملیات مورد نظر را انتخاب کنید.";
    }
    if (submit) {
      submit.value = preview.checked
        ? "ثبت پیش‌نمایش (بدون تغییر دیتابیس)"
        : "ثبت اجرای واقعی در صف بات";
      submit.classList.toggle("kb-live-submit", !preview.checked);
    }
    document.querySelectorAll(".kb-bot-shortcuts a[data-mode]").forEach(link => {
      link.classList.toggle("active", link.dataset.mode === current);
    });
  }

  mode.addEventListener("change", render);
  preview.addEventListener("change", render);
  render();

  // Gentle live progress polling only when jobs are queued or running.
  const wrap = document.querySelector(".kb-bot-wrap");
  const statusUrl = (wrap && wrap.dataset.statusUrl) || window.location.pathname.replace(/\/?$/, "/") + "status.json";
  const activeCountEl = document.getElementById("kb-active-count");
  const pausedCountEl = document.getElementById("kb-paused-count");

  function shouldPoll() {
    const count = activeCountEl ? parseInt(activeCountEl.textContent || "0", 10) : 0;
    return count > 0;
  }

  async function pollStatus() {
    if (!shouldPoll()) return;
    try {
      const resp = await fetch(statusUrl, { credentials: "same-origin", headers: { "Accept": "application/json" } });
      if (!resp.ok) return;
      const data = await resp.json();
      if (activeCountEl) activeCountEl.textContent = String(data.active_jobs ?? 0);
      if (pausedCountEl) pausedCountEl.textContent = String(data.paused_jobs ?? 0);
      for (const job of data.jobs || []) {
        const row = document.querySelector(`tr[data-job-id="${job.id}"]`);
        if (!row) continue;
        const badge = row.querySelector("[data-job-status]");
        if (badge) {
          badge.textContent = job.status_label;
          badge.className = `kb-status-badge kb-status-${job.status}`;
        }
        const progress = row.querySelector("progress");
        if (progress && job.total > 0) {
          progress.value = job.checked;
          progress.max = job.total;
        }
        const counter = row.querySelector("[data-job-counter]");
        if (counter && job.total > 0) {
          counter.textContent = `${job.checked} از ${job.total} (${job.percent}٪)`;
        }
      }
    } catch (_err) {
      // Ignore transient polling failures cleanly.
    } finally {
      if (shouldPoll()) {
        window.setTimeout(pollStatus, 4500);
      }
    }
  }

  if (shouldPoll()) {
    window.setTimeout(pollStatus, 4500);
  }
});
