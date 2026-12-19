from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "غیرفعال: همگام‌سازی تأمین‌کننده‌های قدیمی (ققنوس، چشمه، کتاب گستر) با سیاست ایران‌کتاب‌محور متوقف است"

    def add_arguments(self, parser):
        parser.add_argument("--source", help="شناسه منبع برای اجرای تکی")
        parser.add_argument("--apply", action="store_true", help="قیمت و موجودی سایت را از منابع علامت‌خورده نیز به‌روزرسانی کن")
        parser.add_argument("--max-pages", type=int, default=None, help="سقف صفحه برای منبع‌های صفحه‌بندی‌شده (تست)")
        parser.add_argument("--max-products", type=int, default=None, help="سقف محصول برای منبع‌های صفحه‌محور مثل کتاب گستر (تست)")
        parser.add_argument("--sleep", type=float, default=0.4, help="فاصلهٔ مودبانه بین درخواست‌ها به ثانیه")
        parser.add_argument("--import-new", action="store_true", help="کتاب‌های جدید منبع (که با شابک در فروشگاه نیستند) را نیز اضافه کن")
        parser.add_argument("--gbook-chunk", type=int, default=None, help="اندیس chunk مشخص sitemap کتاب گستر")
        parser.add_argument(
            "--allow-legacy-suppliers",
            action="store_true",
            help="کلید دستی صریح؛ کد همگام‌سازی قدیمی حذف شده و اجرا همچنان با سیاست فعلی ممنوع است",
        )

    def handle(self, *args, **options):
        raise CommandError(
            "همگام‌سازی ققنوس، چشمه و کتاب گستر غیرفعال است و کد آن حذف شده است. "
            "منبع مجاز فقط ایران‌کتاب است؛ از بات ایران‌کتاب (run_daily_sync / run_catalog_bot_job) استفاده کنید."
        )
