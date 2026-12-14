# بررسی امنیتی (Security Review) — داشبورد BlackBird 3.3.0

> **به‌روزرسانی ۲۰۲۶-۱۲-۱۴ (هم‌راستا با کد 3.4.0):** احراز هویت اکنون چهارروشه است (معمولی با `BLACKBIRD_USERS`، توکن مدیر، گوگل با تأیید RS256 و عضویت جدا، گیت‌هاب OAuth با `state` سمت سرور، و Cloudflare Access فقط با JWT معتبر — هدر ایمیل به‌تنهایی پذیرفته نمی‌شود). کوکی نشست `bb_session` با `HttpOnly` و `SameSite=Lax` است (روی HTTPS همراه `Secure`). مسیرهای `/mobile` و `/api/session` عمومی‌اند (پوسته و وضعیت ورود)، اما `/api/news` و همهٔ APIهای داده/کنترل نشست عضو می‌خواهند. CSP در همه‌جا سخت‌گیرانه است و فقط `/mobile` اینلاین محدود دارد. متن زیر بازبینی تاریخی نسخهٔ 3.3.0 است و برای بندهای ورود باید با این بنر و README ریشه خوانده شود.

تنها برای مراجعهٔ مالک و داوری. Conventions: Paper-only، بدون معاملهٔ زنده، بدون راز در مخزن.

## ۱. احراز هویت و نشست
- **Google ID token** (OAuth2 Web Client): Verify RS256 در سرور،標準 کتابخانه پایتون. خطای شبکه/کلید → fail-closed (ورود شکست می‌خورد).
- **کوچ** `bb_session`: `HttpOnly` + `SameSite=Lax` + `Secure` (فقط HTTPS)، Max-Age ۸ ساعت. هیچ توکنی در `localStorage` نیست.
- **Cloudflare Access** (اختیاری): فقط با `Cf-Access-Jwt-Assertion` معتبر. هدر ایمیل تنها **نội** کافی نیست (fail-closed). لیست مجاز از `CLOUDFLARE_ACCESS_ALLOWED_EMAILS`.
- **نقش‌ها**: `user` (فقط-read dashboard + تکنیک)، `employer` (_additionally گزارش‌ها)، `admin` (کلیه کنترل‌های اداری). بدون `GOOGLE_CLIENT_ID` /عضو → فقط دموی کهکشان (محافظت‌شده).

## ۲.허가‌ها (Authorization)
- تمام `/api/*` default-deny؛ فقط `/healthz`, `/api/public/status`, `/api/session`, `/api/auth/google`, فایل‌های ایستا عمومی.
- `/ops/*` و `/api/admin/*` فقط با توکن ادمین (`ADMIN_TOKEN`) یا نشست نقش admin.
- `/api/control` (halt/resume) فقط admin.
- `/api/series` (چرخهٔ چندگانه) فقط admin (วันاΔ۱۲ مرحله_limit).
-ypass برای none-member → ۴۰۳/۴۰۱.

## ۳. هدرها و CSP
- `X-Content-Type-Options: nosniff`، `X-Frame-Options: DENY` (بدون `frame-ancestors` مجاز).
- `Content-Security-Policy`: `default-src 'self'`, `frame-ancestors 'none'`, `form-action 'self'`, `img-src 'self' data: https://*.googleusercontent.com`, `script-src 'self' https://accounts.google.com/gsi/client`, `style-src 'self'`, `font-src 'self'`, `connect-src 'self' https://accounts.google.com`, `frame-src https://accounts.google.com`, `worker-src 'none'`.
- موبایل: هیچ inline script نیست؛ CSP-Compatible.

## ۴. درخواست و بدنه
- سقف بدنه ۶۴KB؛ بدنه باید JSON object باشد.
- هم‌مبدأ بودن (`Origin`/`Host`/`APP_ORIGIN`) برای POST.
- مسیر ایستا (`/static/*`) با `resolve` امن → بدون path traversal؛ فقط پسوندهای مجاز (`.css/.js/.svg/.png/.webp/.woff2`).

## ۵. ورز/runtime
- `BLACKBIRD_QUIET=1` پیش‌فرض (لاگ‌هایverbose خاموش روی پلن رایگان).
- متغیرهای حساس (secret/token/password/api_key) در `/api/vars/list` و `overview.vars` Maske شده (`••••••`).
- لاگ بک‌آپ (`/api/logs/backup`) redacted؛ secretory离開-off-organization.
- فونت Vazirmatn.woff2 **موجود نیست** (فقط `OFL.txt`) → مرورگر به فونت سیستم fallback می‌کند (بدون خطای نمایش).

## ۶. تست‌ها و unterstützung
- `test_rules_parity`: ۳ passing، ۱۰۰٪ مطابقت.
- `test_model_reporting`: ثبت немед، خلاصهٔ ۴۸ ساعت، خاموش‌سازی با `BLACKBIRD_MODEL_REPORTING=0`.
- تست‌های security+e2e/feeds/risk قبلاً عبور یافته‌اند (shuttle-test توسط کاربر مسدود شد — فایل‌تولز فقط).
- خطای زحل فید synthetic-paper صادقانه اعلام می‌شود (هیچ عدد جعلی).

## ۷. وظایف剩餘 مالک (قبل از پیکربندی عمومی)
1. `GOOGLE_CLIENT_ID` + `GOOGLE_AUTHORIZED_EMAILS` (یا `GOOGLE_ALLOWED_DOMAINS`) در `.env` (نه مخزن).
2. `CLOUDFLARE_ACCESS_ALLOWED_EMAILS` + Team domain/AUD اگر کلودفلر گ이트 استفاده می‌شود.
3. `.env` را به `.env.example` کپی کرده و مقادیر واقعی را وارد کنید؛ `.env` هرگز کامیت نشود (.gitignore).
4. PENDING-026: Doman/گزینه‌های کلودفلر برای دسترسی عمومی.
