# استقرار BlackBird روی KataBump

این بسته برای اجرای آزمایشی Paper-only است؛ نه استقرار روی BotKeep و نه Live Trading.

## سازگاری و محدودیت میزبان
KataBump در مستندات رسمی برای بات‌های Python/Node.js معرفی شده است. پلن رایگان طبق FAQ فعلی ۳۰۸MB RAM، ۷۱۶MB فضا و ۲۵٪ CPU دارد و هر ۴ روز باید تمدید شود. مستندات رسمی، انتشار عمومی پورت HTTP برای داشبورد را تضمین نمی‌کنند. بنابراین دسترسی مستقیم را قطعی فرض نکنید.

بسته با یک entry point پایتون اجرا می‌شود. برای دسترسی عمومی داشبورد، در صورت نبود پورت عمومی قابل‌دسترسی، از Cloudflare Tunnel موجود پروژه استفاده کنید. اگر توکن Tunnel خالی باشد، باید دسترسی مستقیم پورت را خودتان در پنل تست کنید.

## تنظیم سرور
- Server type: Python
- Python: نسخه 3.11 یا جدیدتر
- PY FILE: katabump_start.py
- Dependencies: requirements.txt؛ فعلاً فقط استاندارد پایتون
- .env: در ریشه /home/container
- PORT پیش‌فرض 20089 است؛ اگر میزبان PORT تزریق کند همان مقدار اولویت دارد.

پس از Unarchive، requirements.txt، katabump_start.py و .env باید مستقیماً در ریشه باشند، نه داخل زیرپوشه اضافی.

## تکمیل .env
در ZIP یک فایل .env بدون رمز واقعی قرار می‌گیرد. قبل از Start:
1. برای GATE_SECRET، INGEST_SECRET و BLACKBIRD_SECRET سه مقدار تصادفی متفاوت با حداقل ۳۲ کاراکتر بسازید.
   در Termux: python -c "import secrets; print(secrets.token_hex(32))"
   دستور را سه بار اجرا کنید و هر مقدار را در متغیر مربوط قرار دهید.
2. برای GATE_PHRASES یک عبارت محرمانه و تصادفی حداقل ۲۴ کاراکتری بگذارید؛ GATE_DISABLE_BUILTINS=1 را تغییر ندهید. عبارت‌های پیش‌فرض عمومی در این بسته غیرفعال‌اند.
3. اگر ورود Google لازم است، GOOGLE_CLIENT_ID، GOOGLE_AUTHORIZED_EMAILS و BLACKBIRD_OWNER_EMAIL را تنظیم کنید.
4. اگر پورت وب عمومی ندارید، CLOUDFLARE_TUNNEL_TOKEN را با توکن Tunnel خودتان پر کنید.
5. BLACKBIRD_MODE=paper، BLACKBIRD_BROKER=paper و BLACKBIRD_AI_ROUTER_DISABLE=1 را تغییر ندهید.
6. BLACKBIRD_API_KEY و BLACKBIRD_API_SECRET باید خالی بمانند.

راه‌انداز قبل از اجرا رازهای اجباری، وجود فایل‌های اصلی و Paper mode را بررسی می‌کند و در صورت نقض fail-closed متوقف می‌شود.

## گزارش جامع و ارزیابی Worker AI (اختیاری)

داشبورد بخش «گزارش جامع» دارد. گزارش نوشتاری و TXT روی خود Katabump ساخته می‌شود و برای کارکرد آن به مدل خارجی نیاز نیست.

برای فعال‌کردن نظر کارشناسی مدل:
1. Worker مستقل موجود در `workers/report-review/` را طبق `workers/report-review/README.fa.md` در Cloudflare مستقر کنید.
2. مقدار `REPORT_WORKER_TOKEN` را به‌عنوان secret در Worker قرار دهید؛ همان مقدار را در Katabump در `BLACKBIRD_REPORT_WORKER_TOKEN` بگذارید.
3. در Katabump مقدار `BLACKBIRD_REPORT_WORKER_URL` را برابر نشانی HTTPS Worker و `BLACKBIRD_REPORT_AI_ENABLED=1` تنظیم کنید.
4. `BLACKBIRD_REPORT_AI_TIMEOUT=12` را حفظ و سرویس را Restart کنید.

فراخوانی مدل فقط با فشردن «گزارش + نظر مدل هوشمند» انجام می‌شود. در صورت نبود Worker یا اتمام سهمیه، گزارش پایه و TXT همچنان در دسترس‌اند. نظر مدل صرفاً مشورتی است و هیچ دسترسی اجرایی یا اختیار معامله ندارد. فعال‌سازی Workers AI ممکن است مشمول سهمیه یا هزینه حساب Cloudflare باشد؛ رایگان‌بودن دائمی تضمین نمی‌شود.

## بارگذاری
1. در dashboard.katabump.com یک سرور Python بسازید.
2. ZIP خروجی GitHub Actions را از بخش Artifacts دریافت کنید.
3. ZIP را در Files بارگذاری و در /home/container بازگشایی کنید.
4. فایل .env را از File Manager ویرایش و مقادیر لازم را پر کنید.
5. در Startup مقدار PY FILE را katabump_start.py و Python را 3.11+ انتخاب کنید.
6. از Console سرور را Start کنید.

KataBump نصب requirements.txt را هنگام شروع خودکار انجام می‌دهد. تغییر .env نیازمند Restart است.

## آزمون پس از شروع
- Console باید پیام [preflight] PASS را نشان دهد.
- /healthz باید HTTP 200 برگرداند.
- / باید صفحه عمومی را نشان دهد.
- ورود اعضا فقط با OAuth و ایمیل مجاز تنظیم‌شده فعال می‌شود.
- فید باید منبع واقعی و زمان دریافت را نشان دهد؛ اگر منبع در دسترس نبود no-data صحیح است، نه قیمت ساختگی.
- تأیید کنید mode=paper و broker=paper باشد. هیچ API key صرافی وارد نکنید.

## داده و بازگشت
داده‌های اجرایی در var/ ذخیره می‌شوند؛ این پوشه را جداگانه بکاپ بگیرید. پلن رایگان طبق FAQ بکاپ خودکار ندارد و سرور منقضی‌شده ممکن است پس از مهلت اعلام‌شده حذف شود.
برای rollback: سرور را Stop کنید، فایل‌های نسخه قبلی را از ZIP/بکاپ هم‌نسخه بازگردانید، var/ را فقط از بکاپ معتبر همان نسخه برگردانید و سپس Start کنید. state ناسازگار را با نسخه جدید مخلوط نکنید.

## وضعیت تأیید
این بسته روی حساب واقعی KataBump اجرا نشده است؛ پورت عمومی، پایداری ۲۴/۷، مصرف RAM و دوام فایل‌ها هنوز در عمل تأیید نشده‌اند. هیچ تغییری روی BotKeep production، master یا Live Trading انجام نمی‌شود.
