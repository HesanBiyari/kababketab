document.addEventListener("DOMContentLoaded", () => {
 const mode=document.getElementById("id_mode"), preview=document.getElementById("id_preview"), help=document.getElementById("catalog-mode-help"), submit=document.getElementById("catalog-submit");
 if (!mode || !preview) return;
 const messages={live_import:"لینک یا کد یک اثر را وارد کن؛ همه نسخه‌های قابل تطبیق ناشران مختلف دریافت می‌شوند.",live_fast:"قیمت و موجودی محصولات فروشگاه از کارت ناشر و در صورت نیاز از صفحه اثر استعلام می‌شود.",live_price:"فقط قیمت پشت جلد بررسی می‌شود؛ موجودی تغییر نمی‌کند.",live_stock:"فقط وضعیت موجودی بررسی می‌شود؛ قیمت تغییر نمی‌کند.",live_both:"قیمت، موجودی و معرفی‌های خالی از صفحه اثر بررسی می‌شوند.",live_meta:"مشخصات و معرفی‌های خالی، بدون تغییر قیمت و موجودی، تکمیل می‌شوند.",live_covers:"جلد نسخه منطبق از ایران‌کتاب دریافت می‌شود.",live_rebuild:"هشدار: بازسازی سراسری بدون فیلتر می‌تواند منابع قدیمی را حذف کند. ابتدا پیش‌نمایش بگیر."};
 function visible(id,show){const el=document.getElementById(id);el.hidden=!show;el.querySelectorAll("input,textarea,select").forEach(x=>x.disabled=!show);}
 function render(){let importing=mode.value==="live_import";visible("catalog-publisher",!importing);visible("catalog-limit",!importing);visible("catalog-confirm",mode.value==="live_rebuild"&&!preview.checked);help.textContent=messages[mode.value]||"عملیات را انتخاب کن.";submit.value=preview.checked?"ثبت پیش‌نمایش در صف":"ثبت اجرای واقعی در صف";}
 mode.addEventListener("change",render);preview.addEventListener("change",render);render();
});
