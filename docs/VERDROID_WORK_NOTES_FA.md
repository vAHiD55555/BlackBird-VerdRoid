# یادداشت کاری VerdRoid — کرده‌ها، فهمیده‌ها، حدس‌ها

تاریخ ثبت: 2026-12-15 (Asia/Tehran)  
هدف: ثبت وضعیت واقعی کار تا ادامه‌ی مسیر بدون حدس و تکرار انجام شود.  
قاعده‌ی کلی: Paper-only؛ بدون معامله‌ی واقعی، بدون سکرت در ریپو/لاگ.

---

## ۱) کرده‌ها (انجام‌شده و قابل استناد)

### BlackBird-VerdRoid — برنچ `integration/live-paper-dashboard`

- داشبورد Paper با فید عمومی زنده کامل و تست شد.
- کامیت محلی `508a254c` با ریموت `e582169` ادغام شد؛ نتیجه:  
  `d437364fae73803a8b4b67667a41eca762daa71c`
- همین کامیت روی ریموت پوش شد.
- تست‌ها: **176/176 پاس**.
- ZIP ریلیز ساخته و بررسی شد:  
  `Output/blackbird-server-3.4.0-d437364fae73803a8b4b67667a41eca762daa71c.zip`
- SHA256: `5a23ffb30c36dcf26f283dfc9ade3a7fc4db0a175f410ff8fcd0b930fcfd1a68`
- SHA1: `a05b93f848735f493c835605d33098e0965e8052`
- یادداشت ریلیز: `Output/Release-Notes-BlackBird-d437364fae7.md`
- وضعیت بررسی اخیر: برنچ فعلی `integration/live-paper-dashboard`، تمیز، HEAD روی `d437364`.

### BlackBird-AgentBuilder — برنچ `buffy` و شاخه‌ی کاری `verdroid`

- ریپو کلون شد و فایل‌های `README.md`، `VISION/*`، `DoIt/*` خوانده شدند.
- روی `master` یک draft محلی Guardian ساخته شد، اما بعد مشخص شد برنچ `buffy` پیاده‌سازی کامل‌تری دارد؛ draft در stash ذخیره شد:
  - `stash@{0}: verdroid local guardian draft (pre-buffy base)`
- برنچ `verdroid` روی `origin/buffy` ساخته و تمیز تحویل گرفته شد.
- پایه‌ی `verdroid`: `c5402bd feat: connect Guardian to live BlackBird Core`
- تست‌های پایه‌ی `buffy` از داخل ریپو اجرا شدند: **110/110 پاس**.

### فایل‌های مانیتورینگ که در AgentBuilder ساخته شدند (هنوز کامیت نشده)

در ورک‌تری AgentBuilder این فایل‌ها ساخته شده‌اند ولی هنوز commit/push نشده‌اند:

- `guardian/monitor.py`
- `scripts/monitor_probe.py`

طراحی آن‌ها:

- فقط GET خواندنی/passive
- فقط مقصدهای پیکربندی‌شده (`GUARDIAN_MONITOR_TARGETS`)
- سقف ۲۰ مقصد، timeout بین 0.1 تا 30 ثانیه
- بدون نگه‌داشتن body پاسخ
- خروجی JSON با status، latency، reachable/healthy و findings

پچ اتصال مانیتورینگ به `config/policy/orchestrator/api/mock` در فایل خارج از ریپو آماده شده است:

- `Documents/Verdroid/Internal/monitor_patch.py`

اما این پچ اجرا نشده است؛ علت: پنجره‌ی تأیید سیستم دو بار دستور shell را deny کرد. طبق دستور ابزار، همان کار با روش دیگری دور زده نشد.

---

## ۲) فهمیده‌ها (از خواندن کد/مستندات تأیید شده)

### VerdRoid/Core

- `GET /health` و `/healthz` عمومی‌اند و `feed_stale`، `feed_last_tick_at` و وضعیت فید را می‌دهند.
- `GET /ops/status` با admin token/session اطلاعات `bird`، `bank` و `engine` را برمی‌گرداند.
- فعال‌سازی استراتژی از مسیر `POST /api/strategies/activate` انجام می‌شود.
- ورود Guardian به Core باید با حساب کم‌اختیار خودش باشد، نه حساب admin.
- admin token فقط برای خواندن `/ops/status` است، نه برای activate.
- kill switch کور (`POST /api/control {"action":"halt"}`) باید انسانی و خارج از اختیار agent بماند.
- در Core فعلی idempotency key برای activate وجود ندارد؛ Guardian باید کلید خودش را نگه دارد.

### Guardian روی `buffy`

`s buffy` یک Guardian v0.1 واقعی و تست‌شده دارد، نه فقط طرح:

- مدل provider-neutral: `mock`، `openai_compat`، `workers_ai`
- نقش‌ها: `USER`، `ADMIN`، `BLACKBIRD_OPERATOR`
- policy engine قطعی و fail-closed
- حالت Pause اضطراری
- audit append-only با hash chain روی sqlite
- regime classifier قطعی
- انتخاب فقط استراتژی ثبت‌شده در Core
- اسکریپت‌ها: proposal + static check + تأیید ADMIN؛ اجرا در v0.1 غیرفعال
- passive security checks با allowlist اجباری
- Persian chat API/UI

محدودیت‌های صریح داخل خود `buffy`:

- deployment واقعی انجام نشده
- live Core round-trip در مستندات AgentBuilder هنوز «unverified against a live Core» ثبت شده
- live model call انجام نشده
- active security testing ساخته نشده
- sandbox executor وجود ندارد
- در مستندات buffy، independent monitoring probes «not built» ثبت شده بود؛ همین شکاف هدف فاز بعدی شد.

### نکته‌ی معماری مهم

- بخش زیادی از draft محلی قبلی با `buffy` هم‌پوشانی داشت؛ `buffy` کامل‌تر و تست‌شده‌تر است.
- بنابراین ادامه‌ی درست، ساختن Guardian دوم از صفر نیست؛ ادامه روی `verdroid` مبتنی بر `buffy` است.
- مانیتورینگ جدید باید به همان ساختار پافی وصل شود، نه به draft قدیمی stash.

---

## ۳) حدس‌ها (تأییدنشده — نباید به‌عنوان واقعیت گزارش شوند)

- Cloudflare Workers AI برای حساب/منطقه‌ی کاربر از ایران حتماً در دسترس و رایگان است — **تأیید نشده**.
- کاتالوگ دقیق مدل رایگان و قابل‌فراخوانی Cloudflare مشخص است — **تأیید نشده**.
- Hostless یا Bot-Hosting برای اجرای پایدار Guardian مناسب‌اند — **تأیید نشده**.
- HttpCoreAdapter با Core زنده‌ی واقعی بدون اصلاح کار می‌کند — از روی سورس و تست stub محتمل است، اما live round-trip هنوز اثبات نشده.
- پچ آماده‌ی مانیتورینگ بدون خطا روی کد فعلی اعمال می‌شود — چون anchorها از روی خواندن فایل‌ها انتخاب شده‌اند محتمل است، اما اجرا و تست نشده.
- Wasmer/sandbox برای اجرای اسکریپت لازم یا کافی است — **unverified**.
- علت deny شدن دستورها مخالفت کاربر نبوده و صرفاً خطای تأیید سیستم بوده — حدس است؛ فقط می‌دانیم خروجی ابزار `denied_by_user` برگرداند.

---

## ۴) نشده‌ها / بلاکرها

- اتصال مانیتورینگ به `guardian/config.py`، `guardian/policy.py`، `guardian/orchestrator.py`، `guardian/api.py` و mock انجام نشده.
- تست‌های مانیتورینگ نوشته/اجرا نشده‌اند.
- هیچ commit/push برای AgentBuilder در این فاز انجام نشده؛ فایل‌های monitor هنوز untracked در ورک‌تری AgentBuilder هستند.
- stash قدیمی draft هنوز فقط محلی است و نباید بدون بررسی روی `buffy` اعمال شود.
- هیچ تغییر جدیدی روی Core/VerdRoid در فاز Guardian انجام نشده؛ پس bump نسخه‌ی VerdRoid به ۴ و ویرایش راهنماها برای این فاز لازم نبود.

---

## ۵) مسیر بعدی پیشنهادی (به همان ترتیب)

1. در صورت Allow شدن shell، پچ `Internal/monitor_patch.py` اجرا شود.
2. تست کامل AgentBuilder اجرا شود؛ انتظار: 110 تست قبلی + تست‌های جدید مانیتورینگ.
3. فقط روی برنچ `verdroid` در AgentBuilder کامیت و پوش شود؛ `buffy/master` و VerdRoid دست نخورند.
4. یک live round-trip کنترل‌شده با Paper Core انجام و خروجی واقعی ثبت شود.
5. eligibility واقعی Cloudflare/Workers AI جداگانه بررسی شود؛ تا قبل از آن هیچ deployment ادعا نشود.
6. اگر قابلیت واقعی جدیدی به Core/VerdRoid اضافه شد، آن موقع bump نسخه و اصلاح راهنماها انجام شود.
