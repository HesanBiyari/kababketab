"use strict";

const wrap = document.querySelector(".kb-bot-wrap");
const mode = document.getElementById("id_mode");
const preview = document.getElementById("id_preview");
const help = document.getElementById("catalog-mode-help");
const submit = document.getElementById("catalog-submit");

const messages = {
  live_import: "با کد یا لینک هر اثر، نسخه‌های آن در ایران‌کتاب بررسی می‌شوند. نسخه‌های تازهٔ واجد شرایط ثبت و نسخه‌های منطبق به‌روزرسانی می‌شوند.",
  live_fast: "قیمت و وضعیت فروش کتاب‌های ثبت‌شده از فهرست ناشران بررسی می‌شود. در صورت نامشخص‌بودن موجودی، بررسی جداگانه در صف ثبت می‌شود.",
  live_price: "قیمت پشت جلد کتاب‌های منطبق بررسی می‌شود.",
  live_stock: "وضعیت فروش کتاب‌های منطبق بررسی می‌شود. نتیجهٔ نامشخص در گزارش می‌آید.",
  live_both: "قیمت و موجودی کتاب‌های منطبق بررسی می‌شود.",
  live_desc: "معرفی خالی کتاب‌های منطبق و در صورت نیاز شناسهٔ اثر تکمیل می‌شود.",
  live_group: "برای کتاب‌های واجد شرایط، شناسهٔ اثر از ایران‌کتاب تکمیل می‌شود تا نسخه‌ها قابل گروه‌بندی باشند.",
  live_meta: "مشخصات چاپ و معرفی کتاب‌های منطبق بررسی می‌شود.",
  repair: "فقط جلدهای خالی از ایران‌کتاب دریافت می‌شوند.",
  live_covers: "جلد نسخهٔ منطبق از ایران‌کتاب دریافت و بررسی می‌شود.",
  live_rebuild: "محصولات فروشگاه تطبیق داده می‌شوند و بات می‌تواند محصولات تازه را از فهرست ایران‌کتاب پیدا کند. اجرای سراسری با تغییر داده به پشتیبان تأییدشده نیاز دارد."
};

function fieldVisibility(id, visible) {
  const block = document.getElementById(id);
  block.hidden = !visible;
  for (const input of block.querySelectorAll("input")) input.disabled = !visible;
}

function render() {
  const workImport = mode.value === "live_import";
  fieldVisibility("catalog-publisher", !workImport);
  fieldVisibility("catalog-limit", !workImport);
  fieldVisibility("catalog-confirm", mode.value === "live_rebuild" && !preview.checked);
  help.textContent = messages[mode.value] || "";
  submit.textContent = preview.checked ? "ثبت پیش‌نمایش در صف" : "ثبت اجرای واقعی در صف";
  submit.classList.toggle("kb-live-submit", !preview.checked);
}

mode.addEventListener("change", render);
preview.addEventListener("change", render);
render();

wrap.addEventListener("submit", event => {
  const form = event.target;
  const question = form.id === "catalog-form-ready" && !preview.checked
    ? "این اجرا می‌تواند داده‌های فروشگاه را تغییر دهد. درخواست ثبت شود؟"
    : form.dataset.confirm;
  if (form.dataset.submitting || (question && !window.confirm(question))) {
    event.preventDefault();
    return;
  }
  form.dataset.submitting = "true";
  form.setAttribute("aria-busy", "true");
  if (event.submitter) event.submitter.setAttribute("aria-disabled", "true");
});
window.addEventListener("pageshow", () => {
  for (const form of wrap.querySelectorAll("[data-submitting]")) {
    delete form.dataset.submitting;
    form.removeAttribute("aria-busy");
    form.querySelector("[aria-disabled='true']")?.removeAttribute("aria-disabled");
  }
});

const jobs = document.getElementById("catalog-jobs");
const activeCount = document.getElementById("kb-active-count");
const pausedCount = document.getElementById("kb-paused-count");
const pollError = document.getElementById("catalog-poll-error");
const number = new Intl.NumberFormat("fa-IR");
let active = Number(activeCount.dataset.count);
let reportVersion;

function updateReport(data) {
  if (data.report_version === reportVersion || jobs.querySelector("[data-submitting]")) return;
  const focused = jobs.contains(document.activeElement) ? document.activeElement : null;
  if (focused && focused.tagName !== "SUMMARY") return;
  const open = Array.from(jobs.querySelectorAll("details[open]"), detail => {
    return [detail.closest("[data-job-id]").dataset.jobId, detail.dataset.jobDetail, detail.contains(focused)];
  });
  const next = new DOMParser().parseFromString(data.report_html, "text/html");
  jobs.replaceChildren(...next.body.childNodes);
  for (const [id, key, hadFocus] of open) {
    const detail = jobs.querySelector(`[data-job-id="${id}"] [data-job-detail="${key}"]`);
    if (detail) {
      detail.open = true;
      if (hadFocus) detail.querySelector("summary").focus();
    }
  }
  reportVersion = data.report_version;
}

async function poll() {
  if (!document.hidden) {
    try {
      const url = new URL(wrap.dataset.statusUrl, window.location.href);
      if (reportVersion) url.searchParams.set("version", reportVersion);
      const response = await fetch(url, {
        credentials: "same-origin", headers: { Accept: "application/json" }, redirect: "error"
      });
      if (!response.ok) throw new Error(response.status);
      const data = await response.json();
      active = data.active_jobs;
      activeCount.textContent = number.format(active);
      pausedCount.textContent = number.format(data.paused_jobs);
      updateReport(data);
      pollError.hidden = true;
    } catch {
      pollError.hidden = false;
    }
  }
  window.setTimeout(poll, active ? 5000 : 15000);
}

window.setTimeout(poll, active ? 5000 : 15000);
