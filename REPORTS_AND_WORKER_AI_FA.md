# گزارش جامع و ارزیابی هوشمند — BlackBird

## قابلیت داشبورد
- بخش مستقل «گزارش جامع» به داشبورد اصلی اضافه شده است.
- تولید گزارش نوشتاری از snapshot واقعی سرور، بدون وابستگی به مدل.
- ذخیره نسخه TXT در `reports/generated/` و دریافت آن از داشبورد.
- نگهداری حداکثر ۲۰۰ فایل آخر برای جلوگیری از رشد نامحدود دیسک.
- ارزیابی کارشناسی اختیاری از طریق Worker مستقل Cloudflare Workers AI.
- نظر مدل در گزارش TXT نیز درج می‌شود، اگر فراخوانی موفق باشد.

## مرزبندی اعتماد
- گزارش deterministic منبع اعداد است؛ مدل حق تغییر اعداد یا وضعیت واقعی را ندارد.
- مدل فقط متن گزارش را می‌بیند؛ هیچ API معاملاتی، secret، فایل env یا امکان اجرای ابزار به آن داده نمی‌شود.
- نظر مدل فقط advisory است؛ در تصمیم‌گیری و اجرای سفارش استفاده نمی‌شود.
- مدل نباید سیگنال خرید/فروش یا پیشنهاد فعال‌سازی Live Trading بدهد.
- اگر Worker غیرفعال/ناموجود/سهمیه تمام شده باشد، گزارش اصلی و TXT بدون آن همچنان کار می‌کنند.
- AI opt-in است و با دکمه جداگانه فراخوانی می‌شود؛ پیش‌فرض خاموش است.
- درخواست Worker از سمت سرور و فقط به HTTPS انجام می‌شود؛ توکن در مرورگر افشا نمی‌شود.
- BlackBird برای جلوگیری از مصرف ناخواسته، بین درخواست‌های Worker حداقل ۴۵ ثانیه فاصله می‌گذارد.

## فایل‌ها
- `blackbird/comprehensive_reports.py`: تولید، ذخیره، بازیابی، خواندن فقط-خواندنی دفتر معاملات و فراخوانی Worker.
- `blackbird/server.py`: API احراز هویت‌شده تولید و دریافت گزارش.
- `dashboard/index.html` و `dashboard/mobile.html`، به‌همراه `dashboard/static/reports.js`, `dashboard/static/app.js`, `dashboard/static/app.css`: رابط کاربری دسکتاپ/واکنش‌گرا و موبایل.
- `workers/report-review/`: Worker مستقل و راهنمای استقرار.
- `tests/test_comprehensive_reports.py`: تست‌های واحد.

## فعال‌سازی Worker
در Cloudflare پوشه `workers/report-review` را deploy کنید و secret با نام `REPORT_WORKER_TOKEN` بسازید. سپس در Katabump:
- `BLACKBIRD_REPORT_AI_ENABLED=1`
- `BLACKBIRD_REPORT_WORKER_URL=https://<worker>.workers.dev`
- `BLACKBIRD_REPORT_WORKER_TOKEN=<secret>`
- `BLACKBIRD_REPORT_AI_TIMEOUT=12`

در صورت عدم پیکربندی، فقط گزارش پایه فعال است. Workers AI ممکن است مشمول سهمیه یا هزینه حساب Cloudflare باشد.

## وضعیت تأیید
CI روی commit `5207a17c00855fa6eb672a714c6b264d5fd77df7` موفق شد: compile و **261 تست** سبز شدند. بسته Katabump staging نیز ساخته و ZIP آن با موفقیت اعتبارسنجی شد. Worker هنوز در حساب Cloudflare کاربر deploy و به Katabump متصل نشده است؛ این مرحله نیازمند تنظیم secret و URL است. Paper-only بدون تغییر باقی مانده است.

## نمای موبایل
نمای «گزارش» در داشبورد موبایل نیز به API گزارش متصل شده و همان دو حالت تولید گزارش پایه و ارزیابی اختیاری Worker را ارائه می‌کند.
