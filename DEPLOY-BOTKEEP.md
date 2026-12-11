# DEPLOY-BOTKEEP.md — چک‌لیست استقرار BlackBird روی botkeep

## پیش‌نیازها
- [ ] `GOOGLE_CLIENT_ID` را از Google Cloud Console دریافت کنید (OAuth Web Client ID)
- [ ] دامنهٔ نهایی را در Google Cloud Console → Authorized JavaScript origins ثبت کنید
- [ ] `.env.botkeep` را از `.env.botkeep.example` بسازید و پر کنید

## مراحل استقرار
1. **کپی متغیرها**: `cp .env.botkeep.example .env.botkeep` و پر کردن `GOOGLE_CLIENT_ID`
2. **بررسی سلامت**: `python3 -m unittest discover -s tests` → باید ۱۰۳ OK باشد
3. **اجرای محلی**: `python3 run_dashboard.py` → smoke `/healthz` = 200
4. **پورت**: پیش‌فرض `20089`
5. **ورود گوگل**: با `vAHiD.GhaziNour@gmail.com` (admin) وارد شوید
6. **گزارش‌های ساعتی**: پوشهٔ `reports/` را بررسی کنید (`report_YYYY-MM-DD_HH.json`)
7. **چرخش روزانهٔ تهران**: راس ۰۰:۰۰ تهران، فایل‌های ساعتی به پوشهٔ تاریخ روز منتقل می‌شوند

## متغیرهای الزامی
| متغیر | توضیح | پیش‌فرض |
|-------|-------|---------|
| `GOOGLE_CLIENT_ID` | OAuth Web Client ID | (خالی) |
| `GOOGLE_ALLOWED_DOMAINS` | دامنه‌های مجاز | (خالی) |
| `GOOGLE_AUTHORIZED_EMAILS` | ایمیل‌های مجاز با نقش | `vAHiD.GhaziNour@gmail.com:admin` |
| `BLACKBIRD_PORT` | پورت سرور | `20089` |
| `BLACKBIRD_FRAME_ANCESTORS` | مبدأ iframe مجاز | (خالی = DENY) |

## امنیت
- `frame_ancestors` بدون `*` — فقط مبدأ دقیق https
- کش: `Cache-Control: no-cache` + `ETag` + 304
- تم تیره: `@media (prefers-color-scheme: dark)` + `[data-theme="dark"]`

## پس از استقرار
- [ ] `/healthz` → 200
- [ ] `/` → صفحهٔ کهکشان (galaxy.js)
- [ ] `/dashboard` → redirect به `/` (anonymous) یا dashboard (member)
- [ ] `/static/app.css` → 200 با `Cache-Control: no-cache`
- [ ] ورود گوگل با admin email کار می‌کند
- [ ] گزارش ساعتی در `reports/` تولید می‌شود
- [ ] چرخش روزانهٔ تهران کار می‌کند (راس ۰۰:۰۰)
"