# DEPLOY-BOTKEEP.md — چک‌لیست استقرار BlackBird روی botkeep

هدف: استقرار نسخهٔ فعلی (3.4.0) روی botkeep با حداقل غافلگیری — سرور داشبورد،
موتور پیپر، ورودهای پیکربندی‌شده و بررسی سلامت پس از استقرار.
Paper-only؛ هیچ سکرتی در مخزن نمی‌رود.

## پیش‌نیازها

- [ ] مخزن روی همان نسخهٔ منتشرشده باشد (`integration/live-paper-dashboard` که روی `master` هم هست)؛ `ASSET_VERSION=3.4.0`.
- [ ] `.env.botkeep` از روی `.env.botkeep.example` ساخته شده و مقادیر واقعی فقط در سرور پر شده باشد.
- [ ] برای هر روش ورودی که قرار است فعال باشد، پیش‌نیازش آماده باشد:
  - گوگل: `GOOGLE_CLIENT_ID` از Google Cloud Console (OAuth Web) + ثبت مبدأ در Authorized JavaScript origins.
  - گیت‌هاب: OAuth App با callback برابر `https://YOUR_DOMAIN/api/auth/github/callback`.
  - Cloudflare Access: اپ Access روی دامنه + `CLOUDFLARE_ACCESS_TEAM_DOMAIN/AUD`.
  - معمولی/توکن: `BLACKBIRD_USERS` (هش با `generate_user_entry`) و در صورت نیاز `ADMIN_TOKEN`.

> نام متغیر پورت/هاست: اجرای مستقیم داشبورد (`run_dashboard_orig.py` → `serve()`)
> از `HOST` و `PORT` (پیش‌فرض `0.0.0.0:20089`) می‌خواند. الگوی botkeep ممکن است
> `BLACKBIRD_HOST/BLACKBIRD_PORT` را در لایهٔ پلتفرم نگاشت کند — قبل از استقرار
> نگاشت پلتفرم را با چک نهایی (`/healthz`) تأیید کنید. لانچر کامل
> (`run_dashboard.py`) از `PORT` عمومی دروازه استفاده می‌کند.

## مراحل استقرار

1. **کپی متغیرها:** `.env.botkeep.example` را به `.env.botkeep` کپی و مقادیر `<...>` را در سرور پر کنید؛ این فایل در مخزن ثبت نمی‌شود.
2. **تست:** `python3 -m unittest discover -s tests` → باید **۱۷۶ تست OK** باشد (عدد قدیمیِ «۱۰۳» دیگر معتبر نیست).
3. **اجرا:** `python3 run_dashboard_orig.py` (فقط داشبورد) یا `python3 run_dashboard.py` (کامل: دروازه + داشبورد + موتور + تونل اختیاری).
4. **سلامت:** `GET /healthz` → ۲۰۰ و وضعیت فید مشخص (برچسب منشأ صادقانه؛ `no-data` یعنی منبع داده در دسترس نیست، نه خطای استقرار).
5. **ورودها:** هر روش پیکربندی‌شده را یک‌بار تا نشست واقعی آزمایش کنید؛ `/api/session` باید همان روش‌ها را `*_enabled=true` گزارش کند. روش پیکربندی‌نشده عمداً در صفحهٔ ورود نمایش داده نمی‌شود.
6. **موبایل:** `GET /mobile` → داشبورد جدید؛ پس از ورود، `/api/news` باید ۲۰۰ بدهد (خالی بودن فهرست خبر = نبود خبر واقعی، نه خطا).
7. **گزارش‌ها:** پوشهٔ `reports/` را بررسی کنید (`report_YYYY-MM-DD_HH.json`)؛ چرخش روزانهٔ تهران رأس ۰۰:۰۰ انجام می‌شود.

## متغیرهای کلیدی

| متغیر | توضیح | پیش‌فرض |
|---|---|---|
| `HOST` / `PORT` | آدرس اجرای مستقیم داشبورد | `0.0.0.0` / `20089` |
| `GOOGLE_CLIENT_ID` | OAuth Web Client ID گوگل | (خالی = ورود گوگل غیرفعال) |
| `GOOGLE_ALLOWED_DOMAINS` | دامنه‌های مجاز گوگل | (خالی) |
| `GOOGLE_AUTHORIZED_EMAILS` | ایمیل:نقش (admin/employer/user) | مثال: `owner@example.com:admin` |
| `BLACKBIRD_USERS` | ورود معمولی: `ایمیل:هش:نقش` | (خالی) |
| `GITHUB_CLIENT_ID/SECRET` | OAuth اپ گیت‌هاب + callback بالا | (خالی) |
| `CLOUDFLARE_ACCESS_*` | تیم/‏AUD/ایمیل‌های مجاز Access | (خالی) |
| `BLACKBIRD_FRAME_ANCESTORS` | مبدأ دقیق iframe مجاز | (خالی = DENY؛ `*` هرگز) |

## امنیت

- بدون `*` در frame-ancestors — فقط مبدأ دقیق https همان پنل، و فقط برای همان اجرا.
- کش دارایی: `Cache-Control: no-cache` + `ETag` + ۳۰۴؛ نسخهٔ پیوندها `?v=3.4.0`.
- کوکی نشست `HttpOnly` + `SameSite=Lax` (+ `Secure` روی HTTPS)؛ توکن در `localStorage` نیست.
- CSP پیش‌فرض بدون `unsafe-inline`؛ فقط تنظیمات داخلی `/mobile` استثناست.
- مقادیر حساس در نمای متغیرها ماسک می‌شوند؛ `.env` واقعی در `.gitignore` است.

## پس از استقرار (چک‌لیست)

- [ ] `/healthz` → ۲۰۰
- [ ] `/` ناشناس → دموی کهکشان؛ عضو واردشده → `/dashboard`
- [ ] `/dashboard` ناشناس → ریدایرکت به `/`
- [ ] `/mobile` → داشبورد موبایل؛ ورود با روش آزمایشی؛ `/api/news` → ۲۰۰
- [ ] `/static/app.css` → ۲۰۰ با `Cache-Control: no-cache`
- [ ] ورود گوگل/گیت‌هاب/معمولی (هرکدام که پیکربندی شده) با حساب آزمایشی عضو کار می‌کند
- [ ] گزارش ساعتی در `reports/` تولید می‌شود و چرخش روزانهٔ تهران کار می‌کند (رأس ۰۰:۰۰)
- [ ] تست‌ها سبز: ۱۷۶ OK
