# آپدیت ادامه کار — Katabump / BlackBird

**Branch جاری:** `gpt-6/core-reliability`  
**Branch پایه:** `gpt-6/katabump-audit-stabilization`  
**Base:** `GPT-Advanced` @ `b1f5d17f105adab9ad07daadc9b275d6714e8359`

## وضعیت
- بسته ZIP تحویلی و ZIP داخلی استقرار: 249/249 فایل یکسان.
- env runtime متفاوت است: 16 مقدار از 101 کلید؛ مقادیر محرمانه نباید جابه‌جا یا منتشر شوند.
- 6 معامله Paper بسته‌شده، همه BTCUSDT / SELL / time exit.
- PnL و تغییر equity حدود -0.812116؛ fee aggregate حدود 0.959559 است و نباید دوباره از PnL خالص کسر شود.
- آخرین snapshot: feed=bybit، cost=22bp، edge=-6.9bp، executed=false، cycles=0.
- journal: Alpha 706، Beta 12، Gamma 6، ledger 6؛ cycles=0 به‌تنهایی نشان‌دهنده خاموشی هسته نیست.

## تغییرات انجام‌شده
1. اصلاح import ConfigGuard در `blackbird/security/local_watch.py`.
2. افزودن `tests/test_local_security_watch_governance_import.py`.
3. ثبت ممیزی کامل و فهرست اقدام‌ها در `AUDIT_KATABUMP_2026-12-20_FA.md`.

## تست
- compileall: موفق.
- تست‌های انتخابی: 42 passed.
- full suite در محیط بررسی timeout شد؛ `test_admin_api_ok` در تست HTTP امنیتی منتظر پاسخ ماند. بنابراین 256/256 هنوز تأیید نشده است.

## دستور اپراتوری
1. اگر سرویس هنوز ورود خودکار انجام می‌دهد، ورودهای جدید را متوقف نگه دارید؛ Live Trading غیرفعال بماند.
2. `var/` و `.env` را حفظ کنید؛ پاک، reset یا با ZIP جایگزین نکنید.
3. این شاخه را تا سبزشدن CI کامل و رفع موارد P0/P1 به production merge/deploy نکنید.

## کارهای بعدی به ترتیب
1. رفع timeout تست HTTP و اجرای کل suite.
2. اصلاح نمایش feed live/stale و متن Synthetic/live در داشبورد.
3. تطبیق کامل ledger، broker_paper، live_state و equity snapshots.
4. بررسی تکرار شش معامله SELL، خروج time-based و گیت edge خالص بعد از هزینه.
5. تفکیک شمارنده‌های runner/journal/heartbeat/engine.
6. بازبینی امن 16 تفاوت env بدون افشای secrets.
7. اجرای CI کامل و تحویل بسته Katabump.

**Safety boundary:** Paper-only. هیچ اجازه یا مسیر تازه‌ای برای معامله زنده اضافه نشده است.


## قابلیت جدید گزارش جامع
- داشبورد دارای بخش مستقل «گزارش جامع» شده است.
- گزارش نوشتاری از snapshot واقعی و فایل TXT ذخیره‌شده/قابل دریافت ساخته می‌شود.
- ارزیابی مدل فقط با درخواست صریح کاربر و از Worker محافظت‌شده Cloudflare Workers AI انجام می‌شود.
- AI خاموش به‌صورت پیش‌فرض است؛ گزارش پایه بدون Worker هم کار می‌کند.
- Worker فقط متن گزارش پالایش‌شده را می‌گیرد؛ هیچ secret یا امکان اجرای معامله دریافت نمی‌کند.
- نظر AI صرفاً مشورتی است و در مسیر سیگنال، ریسک یا سفارش استفاده نمی‌شود.
- تنظیمات فعال‌سازی در `REPORTS_AND_WORKER_AI_FA.md` و `workers/report-review/README.fa.md` مستند شده‌اند.
- تست‌های واحد جدید اضافه شده‌اند؛ اجرای CI کامل هنوز در انتظار نتیجه است.
- نسخه دارایی‌های داشبورد به 3.4.1 ارتقا یافته است.


## تأیید نهایی قابلیت گزارش
- گزارش شامل وضعیت موتور، داده بازار، حساب، ریسک، ژورنال، رکوردهای معاملات، ماژول‌ها، امنیت و خطاهای snapshot است.
- دفتر معاملات از `trades.jsonl` و `live_state.json` فقط خوانده می‌شود؛ تولید گزارش این فایل‌های منبع را تغییر نمی‌دهد.
- فایل‌های TXT تولیدی حداکثر تا ۲۰۰ گزارش آخر نگهداری می‌شوند.
- آخرین CI روی commit `5207a17c00855fa6eb672a714c6b264d5fd77df7`: compile موفق و **261 تست موفق**.
- GitHub Actions بسته staging را ساخته است؛ Artifact ID نسخه نهایی شامل نمای موبایل: `17362458778`.
- SHA256 ZIP استقرار نهایی: `984e59e2c7f80cc1f43b7c1078927eea4e4331f2fa4800e3351741ad377218ef`.
- Worker در Cloudflare هنوز deploy نشده و AI review تا زمان تنظیم URL/token خاموش می‌ماند.
- هیچ تغییری در حساب Paper، ریسک معاملاتی یا مسیر Live Trading ایجاد نشده است.
- بسته ZIP دارای فایل `.env` نمونه با مقادیر placeholder است؛ هنگام استقرار نباید روی `.env` واقعی Katabump نوشته شود. بکاپ `.env` و `var/` لازم است.
- بخش گزارش جامع در داشبورد اصلی و نمای موبایل (/mobile) در دسترس است.
- CI نهایی روی commit `71f243399961def45244fe6c1240d13b0a693c5e`: compile موفق و 261 تست موفق؛ بسته staging نیز با موفقیت ساخته و integrity-check شد.


## پیشرفت مرحله بهبود هسته — 2026-12-20
- شاخه کاری مستقل `gpt-6/core-reliability` از شاخه گزارش/استقرار ساخته شد؛ production و master دست‌نخورده‌اند.
- اصلاح تناقض provenance داشبورد: اگر موتور نام فید را گزارش کند اما وضعیت `_live_public` تأیید نشده باشد، داشبورد دیگر داده را Synthetic یا Live اعلام نمی‌کند؛ وضعیت live/stale را «تأییدنشده» می‌نویسد.
- تست رگرسیون برای این حالت افزوده شد؛ CI این شاخه باید پس از push سبز شود.
- آخرین baseline پیش از این تغییرات: CI موفق، compile موفق و 261 تست در 6.884 ثانیه.
- خبرخوان فارسی به‌عنوان نقص شناخته‌شده ثبت شد و عمداً برای مرحله مستقل بعدی کنار گذاشته شد. ترجمه نباید مانع نمایش متن اصلی خبر شود.
- اولویت‌های بعدی: feed freshness/last tick، گیت edge خالص پس از هزینه، تطبیق ledger و equity، تحلیل تکرار SELL/time-exit، تفکیک runner/engine/journal heartbeat، و رفع timeout تست HTTP در محیط محلی.
- Paper-only حفظ می‌شود؛ هیچ مجوز یا مسیر Live Trading اضافه نشده است.
