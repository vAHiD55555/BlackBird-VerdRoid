# Worker ارزیابی گزارش BlackBird

این Worker یک لایه مشورتی مستقل بر پایه Cloudflare Workers AI است. گزارش اصلی در خود BlackBird تولید می‌شود و بدون Worker هم قابل مشاهده و دریافت TXT است.

## استقرار

1. در Cloudflare یک Worker جدید بسازید و این پوشه را به‌عنوان پروژه آن بارگذاری کنید.
2. در مسیر پروژه، دستورهای Wrangler را اجرا کنید:
   `npx wrangler secret put REPORT_WORKER_TOKEN`
   یک توکن تصادفی بلند (حداقل ۳۲ بایت) وارد کنید.
3. binding هوش مصنوعی با نام `AI` در `wrangler.toml` تعریف شده است. مطمئن شوید Workers AI برای حساب فعال است.
4. اجرا: `npx wrangler deploy`
5. نشانی Worker را در محیط Katabump ثبت کنید:
   - `BLACKBIRD_REPORT_AI_ENABLED=1`
   - `BLACKBIRD_REPORT_WORKER_URL=https://<worker-name>.<account>.workers.dev`
   - `BLACKBIRD_REPORT_WORKER_TOKEN=<همان توکن>`
   - `BLACKBIRD_REPORT_AI_TIMEOUT=12`
6. BlackBird را Restart کنید.

## قرارداد و حفاظت

- فقط POST و احراز هویت Bearer پذیرفته می‌شود؛ Worker بدون secret پاسخ نمی‌دهد.
- بدنه حداکثر ۱۸ KiB است؛ متن گزارش حداکثر ۱۴٬۰۰۰ کاراکتر.
- محدودیت محلی Worker: حداکثر ۳ فراخوانی در دقیقه برای هر IP (محدودیت حافظه‌ای best-effort).
- Worker فقط نظر متنی تولید می‌کند؛ هیچ ابزار، دسترسی به حساب صرافی، endpoint اجرایی یا اختیار تغییر تنظیمات ندارد.
- BlackBird فقط snapshot گزارش را ارسال می‌کند؛ فایل env، token، API key و داده خام خصوصی ارسال نمی‌شود.
- پاسخ مدل صرفاً مشورتی است و در مسیر تصمیم یا اجرای معامله استفاده نمی‌شود.
- اگر Worker یا مدل در دسترس نباشد، گزارش اصلی و فایل TXT همچنان تولید می‌شوند.

## مدل

پیش‌فرض `@cf/zai-org/glm-4.7-flash` است و با متغیر `REPORT_MODEL` قابل تغییر است. هزینه/سهمیه Workers AI تابع وضعیت حساب Cloudflare است؛ رایگان‌بودن دائمی یا دسترس‌پذیری نامحدود تضمین نمی‌شود.
