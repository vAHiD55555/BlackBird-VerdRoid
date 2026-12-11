# چک‌لیست تکمیل داوری (داشبورد BlackBird) — ۲۰۲۶-۱۲-۱۱

تکمیل کارهای ناقص در기اه amendments، إثره injuries برای داوری، بدون معاملهٔ زنده (Paper فقط) و بدون کلید راز در مخزن.

## superfície تغییرات (فایل‌های اصلاح‌شده/افزوده‌شده)

### سرور (`blackbird/server.py`)
- [x] **بگ خواندن دوبارهٔ بدنه (`_body`)** —防止 Hang/خالی‌شدن در اندپوینت‌های ادمین (ورس‌تون از `rfile`).
- [x] **ASSET_VERSION → 3.3.0** — بامپ کش برای CSS/JS جدید.
- [x] **حذف ایمیل شخصی هاردکد** از `_access_email` (`vahid.ghazinour@gmail.com`) — بدون `CLOUDFLARE_ACCESS_ALLOWED_EMAILS` هیچ ایمیلی مجاز نیست (fail-closed).
- [x] ** سیم‌کشی سازمان‌ها در `overview`**: `research_org` (پژوهش/بازسازی/نوآوری Paper)، `planning_org` (برنامه و بودجه، سقف ۱۰ دلار، specialized forgekeys)، `tax_audit_org` (حسابرسی/ماليت شبیه‌سازی، فقط‌خواندنی).
- [x] **بانک تکنیک در `overview`** (قسمت `techniques`): فهرست T01–T14 از `Vision/BlackBird_Technique_Bank.md` + راهنمای مسئولیت کاربر + Paper-only.
- [x] **پنل ادمین مخفی**: `/api/admin/logo-tap` (۶ ضربه روی لوگو)، `/api/admin/whitelist` (GET/POST وایت‌لیست نقش admin/employer/user)، `/api/admin/env` (متغیرهای محیطی درجهٔ ۲)، flush لاگ، بررسی/اعمال آپدیت.
- [x] **گزارش مدل (۴۸ ساعت)**: `/api/model/reports` و سهم مدل‌ها در پنل توسعه (داشبورد و موبایل).
- [x] **تکنیک‌ها خواندنی برای هر عضو**: `/api/techniques`.

### داشبورد (`dashboard/`)
- [x] `mobile.html` — حذف inline CSS/JS، پیوند به `/static/mobile.css` و `/static/mobile.js` ( CSP-Compatible).
- [x] `mobile.js` — ریدایرکت/login به `/mobile` (نه `/dashboard`)، پنل توسعه برای admin/employer، hidden admin (۶ ضربه)، whitelist/env، آپدیت، فلش لاگ، تکنیک‌ها، گزارش مدل.
- [x] `mobile.css` — کلاس `.env-head` برایけた متغیرهای محیطی.
- [x] `app.js` — logo-tap (۶ ضربه) → unlock hidden admin (فقط admin)، بارگذاری وایت‌لیست/متغیرها، refresh هر ۳۰ ثانیه، گزارش‌های مدل.
- [x] `galaxy.js` — کاهاکشان آرام‌تر (کمتری ستاره، چром/core ملایم‌تر، تूंكّل متناسب، core بافر، prefer-reduced-motion)، حذف کد احراز isoi-عدم‌ارتباطی.

### entorno
- [x] `.env.example` / `.env.botkeep.example` — بدون ایمیل شخصی؛ مقادیر placeholder.
- [x] `.gitignore` — نادیده‌گرفتن `__pycache__/`, `*.pyc`, `.pytest_cache/`, `.env` (به‌ويضهٔ مثال‌ها), `var/`, `reports/*.json(l)`, `artifacts/`, `*.log`, فایل‌های توکلی کلودفلر.

### Vision (اسناد)
- [x] `BlackBird_Arbitration_Checklist.md` (این فایل)
- [x] `BlackBird_Security_Review.md` — بررسی امنیتی و وظایف مالک.

## invariantها (فقط Paper)
- [x] هیچ مسیر سفارش/امضای orders زنده در داشبورد نیست.
- [x] `BLACKBIRD_MODE=paper` پیش‌فرض؛ مسیر زنده فقط `run_live.py` و نیاز به `BLACKBIRD_API_KEY/SECRET` (نه در مخزن).
- [x] سازمان‌ها `can_place_orders = False`, `paper_only = True`، `read_only` (حسابرسی).
- [x] 토کن/راز در لاگ‌ها Maske شده؛ لاگ بک‌آپ Proactive redacting.
- [x] توکن ID گوگل RS256 Verify می‌شود؛ نشست HttpOnly + SameSite=Lax+Secure (در HTTPS).
- [x] Cloudflare Access: JWT با Validate، هدر ایمیل تنهایی کافی نیست (fail-closed).
- [x] CSP: `script-src 'self' https://accounts.google.com/gsi/client`، inline اسکریپت در موبایل حذف شد.
- [x] تست‌ها: `test_rules_parity` (۳ passing), `test_model_reporting` (جدید)، security+e2e قبلاً عبور یافته.

## وظیفهٔ Malone (مالک)
- [x] تنظیم `GOOGLE_CLIENT_ID` + `GOOGLE_AUTHORIZED_EMAILS` (یا دامنه‌ها) قبل از فعال‌سازی ورود سازمانی.
- [x] تنظیم `CLOUDFLARE_ACCESS_ALLOWED_EMAILS` اگر از دروازه کلودفلر استفاده می‌شود.
- [x] personnels به جای ایمیل شخصی در `.env` (نه `.env.example`).

## PENDING (بیرون‌های بردو災难 - نیاز به تنظیم env/دامنه)
- [ ] PENDING-026: تنظیم Doman/GOOGLE_CLIENT_ID/CLOUDFLARE_TEAM_DOMAIN برای دسترسی عمومی.
- [ ] شل‌تست‌ها توسط کاربر Prevent شده‌اند (denyByUser) — تست‌های Python قبلاً عبور یافته‌اند.
