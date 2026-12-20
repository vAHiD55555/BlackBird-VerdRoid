# ممیزی Katabump — 2026-12-20

## دامنه و نتیجه تطبیق
منابع بررسی: بسته تحویلی `blackbird-katabump-staging(1).zip`، آرشیو استقرار Katabump و گزارش‌های همان آرشیو.

- ZIP تحویلی و ZIP داخلی آرشیو استقرار: **249/249 فایل از نظر محتوا یکسان**.
- فایل‌های متناظر در snapshot استقرار: تنها اختلاف محتوایی مشاهده‌شده `.env` است.
- هر دو فایل env دارای 101 کلید هستند و 16 مقدار متفاوت‌اند. هیچ مقدار محرمانه‌ای در این سند ثبت نشده و هیچ envی commit نشده است.
- نتیجه: سورس ZIP تحویلی با ZIP داخلی مستقر یکسان است؛ محیط پیکربندی مستقر متفاوت است. تطبیق سورس به‌تنهایی صحت runtime را اثبات نمی‌کند.

## یافته‌های تأییدشده و اولویت

### P0 — ایمنی معاملاتی و حسابداری
1. داده‌های استقرار 6 معامله بسته‌شده را ثبت می‌کنند؛ هر شش مورد BTCUSDT / SELL و هر شش با علت `time` بسته شده‌اند.
2. equity از 1000.00 به حدود 999.187884 رسیده؛ تغییر خالص حدود **-0.812116**.
3. مجموع fee حدود **0.959559** است. مجموع فیلد pnl معاملات با تغییر equity هم‌خوان است؛ fee را نباید دوباره از PnL خالص کسر کرد.
4. آخرین engine snapshot: `cost_bp=22.0`, `edge_bp=-6.9`, `executed=false`, `cycles=0`, `feed=bybit`. این snapshot فقط آخرین وضعیت را اثبات می‌کند و ثابت نمی‌کند شش معامله قبلی با همین edge اجرا شده‌اند.
5. تا بررسی منطق سیگنال و هزینه، ورود خودکار جدید متوقف بماند. Paper-only حفظ شود. پوشه `var/` و فایل runtime `.env` حذف یا reset نشوند.

### P1 — امنیت و Governance
6. اجرای مستقیم `LocalSecurityWatch._check_config_guard()` خطای `ModuleNotFoundError: No module named 'blackbird.security.governance'` را بازتولید کرد.
7. علت، import نسبی اشتباه در `blackbird/security/local_watch.py` بود. در این شاخه به `from ..governance.config_guard import ConfigGuard` اصلاح و تست رگرسیون افزوده شد.
8. لازم است سیاست `TELEGRAM_BOT_TOKEN` روشن شود: اگر اعلان تلگرام اختیاری است، نبود آن نباید مانند نقص امنیتی اجباری گزارش شود.

### P1 — صحت نمایش فید
9. `blackbird/live/feeds.py` فید عمومی واقعی (Bybit → OKX → Bitget → MEXC) را از synthetic جدا می‌کند.
10. snapshot مستقر `feed=bybit` و قیمت را ثبت کرده، اما `feed_live` نامشخص/خالی است؛ بنابراین مسیر Bybit گزارش شده ولی live بودن از این snapshot به‌تنهایی قطعی نیست.
11. `blackbird/server.py::_analysis()` متن ثابت SyntheticProvider دارد، درحالی‌که برای engine در شرایطی متن فید زنده می‌سازد. این متن ثابت می‌تواند در داشبورد تناقض ایجاد کند. متن باید فقط از status واقعی ساخته شود و در نبود status، unknown نشان دهد.
12. در خطای فید واقعی نباید سقوط پنهانی به synthetic رخ دهد؛ مرز فعلی باید با تست حفظ شود.

### P1 — شمارنده‌های هسته
13. `cycles=0` به‌تنهایی به معنای خاموش‌بودن Alpha/Beta/Gamma نیست.
14. journalهای آرشیو: Alpha=706، Beta=12، Gamma=6، ledger=6 خط؛ spool نیز 6 proposal، 6 decision، 6 order و 6 verdict دارد.
15. داشبورد باید runner cycles، engine cycles، journal counts و heartbeatها را جداگانه نمایش دهد.

### P2 — تست
16. compileall فایل‌های اصلی و پکیج موفق است.
17. تست انتخابی شامل تست جدید، accounting integrity، paper-only boundary، feeds، cost model و signal diagnostics: **42 passed**.
18. اجرای کامل suite در این محیط timeout شد. در `test_security_hardening.py`، 21 تست نخست موفق شدند ولی `TestHttpSurface.test_admin_api_ok` منتظر پاسخ HTTP ماند و timeout شد. بنابراین ادعای 256/256 که در مکالمه مطرح شده بود در این نوبت مستقلاً تأیید نشده و نباید نتیجه قطعی تلقی شود.

## فهرست رسیدگی‌ها
- [x] تطبیق ZIP تحویلی با ZIP داخلی استقرار؛ نتیجه 249/249.
- [x] شناسایی اختلاف env بدون افشای مقادیر؛ 16 مقدار متفاوت از 101 کلید.
- [x] بازتولید و اصلاح import مربوط به ConfigGuard.
- [x] افزودن تست رگرسیون import.
- [x] اجرای تست انتخابی 42/42 و compileall.
- [ ] حفظ backup از `var/` و `.env` پیش از هر استقرار؛ هیچ reset/overwrite انجام نشود.
- [ ] رفع timeout تست HTTP و اجرای کل suite در CI.
- [ ] اصلاح فیلدهای feed source/live/stale/last_tick/last_error در API و داشبورد.
- [ ] حذف تناقض متن ثابت SyntheticProvider با engine feed واقعی.
- [ ] تحلیل شش معامله SELL و علت خروج time-based؛ بازبینی تکرار سیگنال و منطق رژیم.
- [ ] اعمال گیت ورود بر اساس edge خالص پس از هزینه؛ edge منفی یا کمتر از هزینه نباید معامله شود.
- [ ] بازسازی حسابداری از trades/ledger/broker_paper/live_state/equity_snapshots و تست تطبیق دقیق.
- [ ] تفکیک شمارنده‌های Alpha/Beta/Gamma، runner و engine در داشبورد.
- [ ] بازبینی امن 16 تفاوت env؛ هیچ secret از ZIP جایگزین secretهای runtime نشود.
- [ ] بررسی تنظیمات Admin/Google/Cloudflare و تعیین اختیاری/اجباری بودن Telegram.
- [ ] تست end-to-end با فید mock و Paper broker؛ بدون هیچ سفارش واقعی.
- [ ] تأیید Paper-only در تست‌های منفی و عدم وجود مسیر فعال Live.

## معیار پذیرش نسخه بعدی
- کل suite در CI سبز و قابل تکرار.
- وضعیت feed بدون تناقض و با live/stale شفاف.
- عدم ورود با edge خالص منفی یا پایین‌تر از هزینه.
- دفتر حسابداری با equity و broker cash تطبیق دقیق داشته باشد.
- شمارنده‌های هسته و runner تفکیک‌شده و درست باشند.
- Paper-only در تست‌های مثبت و منفی اثبات شود.
- هیچ `.env`، token، secret یا فایل runtime خصوصی در Git commit نشود.

## محدوده این commit
فقط import Governance و تست رگرسیون آن اصلاح شده‌اند. هیچ تغییری در env، داده‌های var، سرمایه، محدودیت ریسک، منطق استراتژی یا مسیر Live Trading انجام نشده است. موارد باز بالا هنوز تکمیل نشده‌اند.
