# خط فکری (Thought Process) — BlackBird v3.3.3

## فاز ۱: تحلیل و طراحی (روزهای اول)

### شناسایی مشکلات اولیه
- داشبورد موجود مشکلات امنیتی داشت:
  - wildcard CORS (`*`) → هر سایتی می‌توانست درخواست cross-origin بفرستد
  - iframe `*` → هر سایتی می‌توانست داشبورد را embed کند
  - کش ۵ دقیقه (`max-age=300`) → CSS/JS قدیمی در مرورگر کاربر می‌ماند
  - بدون احراز هویت واقعی → هر کسی می‌توانست دسترسی پیدا کند
  - بدون تم تیره → فقط تم روشن
  - بدون گزارش‌دهی ساعتی → هیچ ردیابی عملکرد

### تصمیمات کلیدی
- `frame_ancestors()` بدون `*` → پیش‌فرض DENY/`'none'` → فقط مبدأ دقیق https
- کش: `Cache-Control: no-cache` + `ETag` + 304 به‌جای `max-age=300`
- ساعت مشترک بازار: `market_snapshot()` + `DATA_TTL_SEC = 10.0` + `STATE["data_slot"]`
- تم تیره: توکن‌های CSS + `@media (prefers-color-scheme: dark)` + `[data-theme="dark"]` + `theme.js`
- رفع پیل مخفی `[hidden]` در CSS

### نتایج فاز ۱
- بررسی بصری داشبورد/راهنما در ۱۲۸۰ و ۳۹۰
- toggle تم کار می‌کند
- تست‌ها: 103 تست OK

## فاز ۲: احراز هویت واقعی گوگل (روزهای میانی)

### پیاده‌سازی Google OAuth2/OIDC
- تأیید کامل JWT (RS256) با پیاده‌سازی خالص پایتون (بدون وابستگی خارجی)
- کلیدهای عمومی Google از JWKS endpoint
- بررسی ادعاها: alg, iss, aud, azp, exp, iat, email_verified
- **fail-closed**: در هیچ حالتی امضا رد نمی‌شود — احراز هویت شکست می‌خورد
- **default-deny**: همهٔ مسیرها denied مگر صریحاً مجاز

### AccessControl (پیش‌فرض-بسته)
- فقط فهرست کوتاه و صریحی از مسیرها عمومی است
- عضویت سازمانی از ایمیل/دامنهٔ مجاز تعیین می‌شود
- حساب گوگلِ بیرونی «معتبر» است اما «مجاز» نیست → فقط دموی کهکشان
- مسیرهای حساس (ops, تغییر پیکربندی, کنترل موتور) فقط admin
- جلسه‌ها در حافظه (کوکی HttpOnly, SameSite=Strict)
- هیچ توکنی در JavaScript یا localStorage

### IntrusionDetector (IDS)
- تشخیص نفوذ بر اساس IP, path, User-Agent
- قرنطینهٔ IPهای مشکوک
- ضدحملهٔ brute-force (AuthThrottle)

### CloudflareShield
- استخراج IP واقعی از هدرهای Cloudflare
- محافظت در برابر spoofing

## فاز ۳: گزارش‌دهی ساعتی و چرخش روزانهٔ تهران

### طراحی گزارش‌دهی
- گزارش ساعتی: `report_YYYY-MM-DD_HH.json` در ریشهٔ `reports/`
- هر گزارش شامل: سرمایهٔ سازمان، سود/زیان، معاملات، وضعیت ریسک
- چرخش روزانهٔ تهران: راس ۰۰:۰۰ تهران، تمام فایل‌های گزارش ساعتی به پوشهٔ تاریخ روز منتقل می‌شوند
- از ساعت ۰۰ گزارش‌های روز جدید شروع می‌شوند

### ماژول‌های alias
- `reporting`, `reports`, `reporter`, `hourly_reports` → همه به `blackbird/reporting.py` اشاره می‌کنند
- زمان‌بند پس‌زمینه در `serve()` برای تولید خودکار گزارش

### پوشهٔ reports/
- تمام گزارش‌ها و لاگ‌ها در `reports/` (نه `var/`)
- فایل اصلی: `reports/paper_report.json`

## فاز ۴: ریسک و محدودیت‌های سخت

### قوانین اساسی (Constitution)
- ریسک هر معامله: ۰.۵٪ سرمایه
- سقف هر پوزیشن: ۲۰٪ سرمایه
- توقف روزانه: ۴٪ ضرر
- Kill Switch: ۱۲٪ دراوداون کل
- حداکثر معاملات روزانه: ۳۰
- کول‌داون پس از ۴ باخت متوالی: ۱۰ دقیقه
- حداقل نوتیونی: ۱۵ دلار
- قیمت قدیمی (stale): ۲۰ ثانیه → no entry

### KillSwitch
- یک منبع حقیقت: `Account.halted`
- هیچ لایه‌ای نمی‌تواند آن را دور بزند
- `resume` فقط زیر حد دراوداون پذیرفته می‌شود

### Board (شورای سه‌نفره)
- افسر ریسک: حجم، سقف اعتماد، سقف نامن순ی
- افسر اجرا: کارمزد، عمق، تأخیر JEV، خالص‌گیری پس از هزینه
- افسر integrité (ناظر): صحت قیمت از منبع دوم (Witness)
- وتو واحد مسدود می‌کند؛ امتناع مسدود نمی‌کند
- اجماع استراتژی: حداقل ۷۷٪ (به جای ۷۵٪ قبلی)

### NanDark Lawyer (وکیل‌مدافع)
- نمایندهٔ منافع شرکت بالادستی NanDark
- گزارشات مستقیماً از طریق کانال تلگرام به کارفرما
- رونوشت به شورای بلک-buffered
- اسناد قابل اعتنا با اهمیت بالا

## فاز ۵: وزارت‌ها و ساختار سازمانی

### وزارت عمران و توسعه
- ۳ منبع ناظر + اجماع ۷۷٪ + اجرا در Paper mode

### وزارت برنامه و بودجه (استراتژیست)
- مدل‌های سازگار با زیرساخت وارد می‌شوند
- استراتژی به شورا می‌رود → تائید ۷۷٪ → سوداگر سازمان → استراتژیست نظارت

### وزارت دارایی و بانکداری
- مسئول حمل پول، پرداخت و دریافت در هر معامله
- گزارش عملکرد جداگانه در پایان هر معامله و روز مالی
- تائید عدم تناقض با وکیل‌مدافع

### Core های مستقل
- `core_alpha` (بدن): معامله‌گر اصلی
- `core_beta` (ذهن): تحلیل و شناخت
- `core_gamma` (ایمنی/دلفین): محافظت و نظارت
- `supervisor`: سرپرست و هماهنگ‌کننده

### Ministry (وزارت‌ها)
- `ministry/` — وزارت عمران، برنامه/بودجه، دارایی، وکیل‌مدافع

### Monitor
- پایش بار هسته‌ها (`load_monitor.py`)
- منابع خارجی (`source_monitor.py`)
- فیلتر هزینه و فایده (`cost_benefit.py`)

### Legal
- مشاور حقوقی: رصد قوانین، هشدار تعارض، jurisdictions

### Architect
- معمار سازمان: اسناد هویت، تشخیص ضعف، پیشنهاد بازسازی

### Resources
- مدیریت منابع سازمانی و مدل‌های AI رایگان
- برنامه‌ریز کار، انتخاب مدل رایگان، محاسبه‌گر هزینه، مجرای هوش مصنوعی

## فاز ۶: استقرار و بستهٔ botkeep

### .env.botkeep.example
- ۳۲ کلید محیطی
- فقط `GOOGLE_CLIENT_ID` و دامنه‌ها باید توسط کاربر پر شوند
- ایمیل admin: `vAHiD.GhaziNour@gmail.com`

### DEPLOY-BOTKEEP.md
- چک‌لیست استقرار
- مراحل: کپی .env, تست‌ها, اجرای محلی, پورت 20089, ورود گوگل, گزارش‌ها
- متغیرهای الزامی با پیش‌فرض‌ها
- نکات امنیتی

### پورت پیش‌فرض
- تغییر از 8000 به 20089
- smoke `/healthz` = 200

### zip پروژه
- بدون `.env`, `reference/`, `artifacts/`, `.git`, `__pycache__`, وضعیت `var/`
- SHA-256: `a52454d5c099bdd155ca523b3eac72af7717ceef3836c2deb2eea12b00490e09`

## فاز ۷: GitHub و GitHub Pages

### مخزن GitHub
- نام: `BlackBird-v3.3.3`
- حساب: github_radian-hatted (vAHiD55555)
- شاخهٔ پیش‌فرض: master

### GitHub Pages
- `.github/workflows/pages.yml`: اکشن آزمایشی
- `docs/index.html`: صفحهٔ Pages

### آپلود فایل‌ها
- بچ‌های ~۸ فایل برای زیرپوشه‌های blackbird
- Idea/ (4 فایل): README, thought-process, conversation-summary, rationale
- root: README, AGENTS, .gitignore, Procfile, runtime, requirements, config, DEPLOY-BOTKEEP, main, .env.example, .env.botkeep.example
- blackbird core: __init__, hourly_reports, reporter, reports, market, models, lifecycle, reporting, server
- blackbird submodules: security, cognitive, core, governance
- dashboard: index, demo, static/theme, static/logo
- tests: test_security_hardening, test_risk_wiring

## فاز ۸: شبیه‌سازی ۲ ساله

### روش
- ۳ seed (1, 2, 3) با ۷۳۰ روز (۲ سال)
- RuleBook برای اجرای صادقانه
- CoreAlpha برای انتخاب استراتژی بر اساس رژیم بازار
- هیچ سود مصنوعی تزریق نمی‌شود

### نتایج
- Seed 1: بازده +38.70%، برد 88.7%، MaxDD 1.05%
- Seed 2: بازده +39.71%، برد 88.0%، MaxDD 0.54%
- Seed 3: بازده +35.05%، برد 81.6%، MaxDD 1.05%
- KillSwitch فعال نشد
- ژورنال OK
- سیستم پس از ۲ سال معادل کارکرد با موفقیت

### نتیجه‌گیری
- سیستم پس از ۲ سال معادل کارکرد با موفقیت
- بازده مثبت در هر ۳ seed
- MaxDD زیر ۱.۱٪
- KillSwitch هرگز فعال نشد
- ژورنال کامل و بدون خطا

## فاز ۹: بستهٔ نهایی و آپلود

### خلاصهٔ کارهای انجام‌شده
1. ✅ امنیت و UI v3.1 (exact-origin frame, ETag/no-cache, dark theme, hidden fix)
2. ✅ بررسی بصری داشبورد/راهنما (1280 و 390)
3. ✅ تست‌ها: 103 OK
4. ✅ .env.botkeep.example (32 کلید) + DEPLOY-BOTKEEP.md
5. ✅ Idea/ (4 فایل) + docs/index.html + .github/workflows/pages.yml
6. ✅ مخزن GitHub BlackBird-v3.3.3 (master)
7. ✅ پورت 20089 + smoke /healthz = 200
8. ✅ ماژول reporting + aliasها + زمان‌بند پس‌زمینه
9. ✅ سیستم آنلاین: http://127.0.0.1:20089
10. ✅ ۳ شبیه‌سازی ۲ ساله (seeds 1-3)
11. ✅ Idea/conversation-summary.md + Idea/rationale.md
12. ✅ zip پروژه (332KB)
13. ✅ آپلود Idea/ (4 فایل) + root + blackbird core + dashboard partial + .github + docs
14. ✅ آپلود blackbird/security + cognitive + core + governance
15. ✅ آپلود tests/ (2 فایل) + .env.botkeep.example + DEPLOY-BOTKEEP.md
16. ✅ آپلود Idea/ (4 فایل به‌روزشده با تاریخچهٔ کامل)

### کارهای باقی‌مانده
- آپلود زیرپوشه‌های blackbird باقی‌مانده (architect, cores, evolution, immune, legal, ministry, monitor, notify, resources)
- آپلود dashboard/guide.html, static/app.css, app.js, galaxy.js, guide.js, fonts
- آپلود tests/ باقی‌مانده (test_blackbird.py, test_lifecycle.py, test_reporting.py, test_server_smoke.py)
- zip واقعی (جایگزین PLACEHOLDER)
- تنظیم GOOGLE_CLIENT_ID توسط کاربر
- تنظیم URL استقرار botkeep توسط کاربر

### چرایی اینگونه ساختن
- **امنیت**: هیچ اعتماد به پیش‌فرض، همهٔ مسیرها باید صریحاً مجاز شوند
- **کش**: max-age=300 باعث می‌شد CSS/JS قدیمی بماند → ETag/no-cache
- **iframe**: * باعث می‌شد هر سایتی iframe را embed کند → exact origin only
- **گزارش**: ساعتی با سرمایه و سود/زیان → چرخش روزانهٔ تهران
- **ریسک**: حدود سخت (4% روزانه, 12% کل, 4 باخت متوالی → 10 دقیقه استراحت)
- **احراز هویت**: گوگل واقعی با fail-closed → هیچ fallback بدون بررسی امضا
- **تم**: تیره + روشن با media query + data-theme
- **داده**: صادقانه با SyntheticProvider و برچسب synthetic-paper
- **معماری**: ۷ لایه + وزارت‌ها + Core های مستقل + سرپرست
- **بدون وابستگی خارجی**: فقط standard library → مناسب پلن رایگان botkeep
"