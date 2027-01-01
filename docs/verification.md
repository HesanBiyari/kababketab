# آزمون و بازگشت امن

در پوشه‌ای تازه، با Python 3.12 و بدون فایل .env یا دسترسی به شبکه عملیاتی کار کنید. دستورها برای Bash هستند. در صورت استفاده از ZIP کامل، اعمال Patch لازم نیست. برای استفاده از Patch آن را در ریشه نسخه دست‌نخورده پیوست، کنار manage.py، با git apply --check و سپس git apply اعمال کنید. در محیط تست، خروجی شبکه به جز loopback را پس از نصب بسته‌ها ببندید.

## SQLite و تست‌های رفتاری

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
export DJANGO_SETTINGS_MODULE=config.settings.development
export DJANGO_SECRET_KEY="$(python -c 'import secrets; print(secrets.token_hex(40))')"
export DJANGO_DATABASE=sqlite DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1,testserver
export IPPANEL_ENABLED=false SEP_TERMINAL_ID="" IPPANEL_API_KEY=""
python manage.py migrate --noinput
python manage.py migrate --check
python manage.py makemigrations --check --dry-run
python manage.py check
python manage.py test store.test_audit store.test_cancellation --noinput
python manage.py test --noinput
python manage.py audit_catalog
python manage.py runserver 127.0.0.1:8000
```

پس از آزمون مرورگر سرور محلی را با Ctrl+C متوقف کنید. برای بررسی آسیب‌پذیری، ابزار pip-audit را در محیط ابزارها نصب کنید و از pip-audit -r requirements.txt استفاده کنید. برای بررسی آفلاین رفتار وب، از داده ساختگی و mock استفاده کنید. هیچ worker یا زمان‌بندی فعال نباشد.

## PostgreSQL و تنظیمات تولید

یک کلاستر موقت PostgreSQL 16 فقط روی localhost و پورت اختصاصی ۵۵۳۴۹ با دیتابیس خالی kk_audit و کاربر محلی kk_test دارای CREATEDB آماده کنید. مقادیر زیر فقط برای این محیط هستند. پیش از اجرا، هویت و نام پایگاه را بررسی کنید. دستورات migrate روی همین پایگاه محلی می‌نویسند.

```bash
export DJANGO_DATABASE=postgresql DB_NAME=kk_audit DB_USER=kk_test
export DB_HOST=127.0.0.1 DB_PORT=55349
read -rs -p "Local database password " DB_PASSWORD
export DB_PASSWORD
python manage.py migrate --noinput
python manage.py check --deploy --settings=config.settings.production
python manage.py collectstatic --noinput --settings=config.settings.production
DJANGO_SETTINGS_MODULE=config.settings.production python -m gunicorn --check-config config.wsgi:application
python manage.py test store.tests.CheckoutTests.test_legacy_coupon_is_ignored_at_checkout store.test_sep --noinput
python manage.py test --noinput
```

در نسخه اصلاح مالی، نتیجه مورد انتظار ۱۲۴ تست موفق روی هر موتور است. workflow فقط آزمون است و مسیر انتشار ندارد. اخطارهای HSTS را تنها پس از تأیید HTTPS تمام زیردامنه‌ها و بررسی تصمیم preload رفع کنید.

## بازبینی در مرورگر

- با داده آزمایشی، خانه، کتاب‌ها، ناشر، صفحه سفارشی، حالت ناموجود، محصول با و بدون نظر، صفحه بعد، ورود، سبد، پشتیبانی و صفحه ناموجود را در عرض ۳۶۰، ۷۶۸ و ۱۳۶۶ باز کنید. کنسول و عرض سند را بررسی کنید.
- یک بار «كتاب» و یک بار «کتاب» را امتحان کنید. در پیشنهادها کلید پایین و Escape را بزنید. سبد را فقط تا افزودن محصول بررسی کنید. با دو کاربر ساختگی مالکیت فاکتور و پیام را بسنجید.
- در حالت کاتالوگ برای مهمان، offers نباید در JSON-LD باشد. برای محصول دارای نظر، اسکریپت باید یک شیء JSON معتبر باشد. نقشه صفحات نباید صفحه منتشرنشده را برگرداند.

## ریدایرکت دامنهٔ قدیمی فروشگاه

در بخش ریدایرکت دامنهٔ `kababoketab.com`، این دو شرط و قاعده را پس از استثناهای تأیید گواهی، SEP و تصویر جلد و پیش از قاعدهٔ عمومی موجود به خانه قرار دهید. عبارت `THE_REQUEST` مسیر کدگذاری‌شده را از خط درخواست برمی‌دارد. رشتهٔ پارامترها به مقصد منتقل می‌شود.

```apache
RewriteCond %{REQUEST_METHOD} ^(GET|HEAD)$
RewriteCond %{THE_REQUEST} "^[^[:space:]]+[[:space:]]+(/[^?[:space:]]*)[?[:space:]]"
RewriteRule ^ https://kababoketab.ir%1 [R=301,L,NE]
```

پیش از اعمال، از `.htaccess` همین دامنه نسخهٔ پشتیبان بگیرید. یک نشانی کتاب، `/books/?page=2`، یک مسیر قدیمی با حروف فارسی و `/robots.txt` را از دامنهٔ قدیمی بررسی کنید. تغییر پاسخ SEP را با مقایسهٔ قواعد بررسی کنید. برای بازگشت، نسخهٔ قبلی همین فایل را بازیابی کنید.

آزمون `store.test_indexability` مقصدهای قطعی وردپرس، Canonical صفحه‌بندی، `noindex` فیلترها، ۴۰۴ و نقشه‌های سایت را پوشش می‌دهد. URLهای نتیجهٔ جست‌وجو و فیلتر باید برای خواندن `noindex` از طریق `robots.txt` قابل خزیدن باشند.

## پیامک ورود و سفارش

برای ورود با کد چهاررقمی، مقدار `IPPANEL_LOGIN_PATTERN` برابر `0izukgrnei` و پارامتر آن `code` است. برای استفاده از همین الگو برای همهٔ مشتریان، `IPPANEL_NAMED_LOGIN_PATTERN` را خالی بگذارید.
برای «در حال انجام» مقدار `IPPANEL_ORDER_PATTERN` برابر `x5dsx5ai6ouogug` و برای «ارسال‌شده» مقدار `IPPANEL_SHIPPED_PATTERN` برابر `gcn2psklvkfp5co` است. هر دو متن ثابت از پنل، بدون متغیر و پس از ثبت تراکنش به شمارهٔ سفارش ارسال می‌شوند. در فهرست سفارش‌ها «بدون پیامک» فقط همان تغییر را بی‌صدا می‌کند. مسیرهای `/t` و `/t/` به صفحهٔ رهگیری می‌روند.
در استقرار پشت پراکسی، تنظیم معتبر `DJANGO_TRUSTED_PROXY_IPS` و ثبت IP مبدأ را بررسی کنید.

## پترن‌های پیامک پشتیبانی و ورود

پترن‌ها را با این متغیرها تعریف کنید. همهٔ متغیرها از نوع رشته هستند. در پترن پاسخ، دامنهٔ عمومی HTTPS فروشگاه Django را به‌عنوان بخش ثابت لینک وارد کنید.

| تنظیم محیط | متن پترن |
|---|---|
| `IPPANEL_SUPPORT_REPLY_PATTERN` | کباب و کتاب · %name%، پشتیبانی به پیام شمارهٔ %ticket_id% پاسخ داد. مشاهدهٔ پاسخ: https://kababoketab.ir/support/t/%ticket_id%/ |
| `IPPANEL_NAMED_LOGIN_PATTERN` | کباب و کتاب · %name%، کد ورود شما: %code% |

اعلان‌ها فقط به موبایل تأییدشدهٔ صاحب حساب فرستاده می‌شوند. نام کوچک و در صورت نبود آن، نام خانوادگی برای خطاب به کار می‌رود. در پیامک پاسخ پشتیبانی، نبود هر دو با «همراه گرامی» پوشش داده می‌شود. در ورود، حالت بدون نام از پترن عادی استفاده می‌کند. لینک پاسخ کاربر مهمان را پس از ورود به همان تیکت برمی‌گرداند و به حساب‌های دیگر پاسخ ۴۰۴ می‌دهد. ثبت تیکت در سایت تأیید می‌شود و پیامک ندارد. ثبت پاسخ تازه یا ویرایش محتوای آن پس از ذخیره اعلان دارد. ذخیرهٔ مجدد همان پاسخ، بستن تیکت و خالی‌کردن پاسخ اعلان ندارند.

در محیط محلی، `IPPANEL_ENABLED=false` و `PYTHON_DOTENV_DISABLED=1` تنظیم کنید و `store.test_sms` را با ارسال شبیه‌سازی‌شده اجرا کنید. پس از تأیید پترن‌ها، کدها را در محیط سرویس قرار دهید. برای غیرفعال‌کردن پیامک پاسخ پشتیبانی، `IPPANEL_SUPPORT_REPLY_PATTERN` را خالی و سرویس را راه‌اندازی مجدد کنید. این تغییر migration ندارد.

## محیط مرحله‌ای، پایش و بازگشت

- برای staging از حساب سیستم‌عامل، DB، مسیر فایل، socket، پورت، دامنه و کلیدهای مستقل و داده ساختگی استفاده کنید. تنظیم Nginx صرفاً نمونه است. zone را فقط یک بار در http تعریف کنید. دسترسی مستقیم به Gunicorn را ببندید. فقط اگر پراکسی روی socket اختصاصی، هدر IP را بازنویسی می‌کند DJANGO_TRUSTED_PROXY_IPS=unix بگذارید. تنظیمات سراسری سرور مشترک را جایگزین نکنید.
- برای سنجش دسترسی، robots.txt و برای بررسی مسیر کاتالوگ یک GET کم‌تعداد به /books/ با نام میزبان و HTTPS معتبر بفرستید. ۵۰۳ تعمیرات را از خطای عادی تفکیک کنید. نرخ ۴۲۹، خطاهای ۵xx، زمان پاسخ، رشد RequestQuota، آخرین اجرای موفق صف و سن پشتیبان را پایش کنید. پارامترهای URL، کلید تعمیرات، گوشی، داده فرم و شناسه پرداخت در لاگ عمومی ثبت نشوند.
- پیش از هر انتشار مجاز، فایل‌های release، نسخه وابستگی‌ها، رسانه و dump سفارشی PostgreSQL را با دسترسی محدود جداگانه نگه دارید. برای تمرین محلی پس از تعیین متغیرهای بالا و ایجاد یک بانک خالی مستقل، از نمونه زیر استفاده کنید. بانک مقصد نباید موجود یا مشترک باشد.

```bash
export PGHOST="$DB_HOST" PGPORT="$DB_PORT" PGUSER="$DB_USER"
umask 077
pg_dump -Fc -f kk-local.dump "$DB_NAME" &&
pg_restore -l kk-local.dump >/dev/null &&
createdb kk_restore_check &&
pg_restore --exit-on-error --no-owner --no-acl -d kk_restore_check kk-local.dump &&
psql -d kk_restore_check -c 'select count(*) from store_book'
```

- شمارش و نمونه رکوردها و سازگاری رسانه را در مقصد بررسی کنید. این نسخه migration جدید ندارد. برای بازگشت کد در staging، نسخه قبلی را با venv و staticfiles متناظر آن برگردانید و فقط سرویس اختصاصی پروژه را بازآزمایی کنید. برای بازگشت فایل‌های Patch روی نسخه بدون تغییر بعدی، ابتدا git apply -R --check و سپس git apply -R را با مسیر Patch اجرا کنید. بازگردانی دیتابیس عملیاتی به تصمیم مستقل و برنامه حفظ نوشته‌های جدید نیاز دارد.
