# BlackBird 3.4.0 — داشبورد عملیات ترید پیپر

موتور قانون‌محور و داشبورد عملیات سازمان بلک‌برد: دموی کهکشان، داشبورد دسکتاپ،
**داشبورد موبایل جدید**، راهنمای جامع و احراز هویت سازمانی **چهارروشه**
(معمولی، گوگل، گیت‌هاب، Cloudflare Access) — با یک قرارداد روشن:
**Paper-only**، بدون معاملهٔ زنده و بدون سکرت در مخزن.

بدون وابستگی خارجی؛ فقط Python standard library. فرانت‌اند بدون CDN و
بدون فریم‌ورک است (CSS/JS محلی + فونت Vazirmatn خودمیزبان).

> سایت پروژه (GitHub Pages): https://vahid55555.github.io/BlackBird-VerdRoid/
> شاخهٔ توسعه: `integration/live-paper-dashboard` (نسخهٔ منتشرشده روی `master` نیز هست).

## اجرا

```bash
cp .env.example .env            # مقادیر واقعی فقط در .env سمت سرور
python3 run_dashboard_orig.py   # فقط داشبورد — HOST/PORT (پیش‌فرض 0.0.0.0:20089)
python3 run_dashboard.py        # کامل روی سرور: دروازه + داشبورد + موتور پیپر (+ تونل اختیاری)
PORT=5000 python3 run_dashboard_orig.py
python3 -m unittest discover -s tests   # ۱۷۶ تست
```

`run_dashboard_orig.py` فایل `.env` کنار خودش را می‌خواند؛ متغیرهای محیطی موجود
همیشه بر آن اولویت دارند. لانچر کامل (`run_dashboard.py`) دروازهٔ عمومی را روی
`PORT` (پیش‌فرض ۲۰۰۸۹) بالا می‌آورد و داشبورد داخلی را روی ۲۰۰۹۱ اجرا می‌کند.

### پیش‌نمایش داخل iframe

پیش‌فرض امن است: `X-Frame-Options: DENY` و `frame-ancestors 'none'`.
اگر صفحه باید در پنل میزبان دیده شود، فقط «مبدأ دقیق» همان پنل را بنویسید
(بدون مسیر، بدون `*`):

```bash
BLACKBIRD_FRAME_ANCESTORS="https://panel.example.com" PORT=3000 python3 run_dashboard_orig.py
```

`*` پذیرفته نمی‌شود؛ در تولید خالی بگذارید.

### کش دارایی‌ها و تم

CSS/JS با `Cache-Control: no-cache` و `ETag` سرو می‌شوند (بازاعتبارسنجی ۳۰۴).
پیوند دارایی‌ها `?v=ASSET_VERSION` دارد (فعلی: `3.4.0` در `blackbird/server.py`).
تم روشن/تیره تابع `prefers-color-scheme` است و انتخاب دستی در `localStorage` می‌ماند.

## صفحه‌ها

| مسیر | دسترسی | توضیح |
|---|---|---|
| `/` | همه | ناشناس: دموی کهکشان · عضو: ریدایرکت به داشبورد |
| `/dashboard` | عضو | داشبورد دسکتاپ عملیات |
| `/mobile` | پوسته عمومی، داده نشست‌دار | داشبورد موبایل جدید با ورود یکپارچه و اخبار بازار |
| `/guide` | عضو | راهنمای جامع داخل برنامه |
| `/openmind` | عضو | پنل ذهن‌باز (پیشنهاد/اثبات/فعال‌سازی کنترل‌شده) |
| `/healthz` | همه | سلامت سرویس و وضعیت فید |

## احراز هویت — چهار روش هم‌زمان

| روش | مسیر | پیکربندی |
|---|---|---|
| معمولی (ایمیل/رمز) | `POST /api/auth/login` | `BLACKBIRD_USERS` (هش با نمک) |
| توکن مدیر | `POST /api/auth/token` | `ADMIN_TOKEN` |
| گوگل | `POST /api/auth/google` | `GOOGLE_CLIENT_ID` + دامنه/ایمیل مجاز |
| گیت‌هاب OAuth | `GET /api/auth/github` | `GITHUB_CLIENT_ID/SECRET` + لاگین مجاز؛ callback: `/api/auth/github/callback` |
| Cloudflare Access | `GET /api/auth/cf` | `CLOUDFLARE_ACCESS_*`؛ فقط JWT معتبر (fail-closed) |

صفحهٔ ورود روش‌های پیکربندی‌شده را از `GET /api/session` می‌خواند؛ اگر هیچ روشی
فعال نباشد، ورود غیرفعال می‌ماند و فقط دمو دیده می‌شود — حالت امن، نه خطا.

فعال‌سازی گوگل: در Google Cloud Console یک OAuth 2.0 Client ID از نوع Web بسازید،
مبدأ سایت را در *Authorized JavaScript origins* ثبت کنید و تنظیم کنید:

```bash
GOOGLE_CLIENT_ID="xxxxx.apps.googleusercontent.com"
GOOGLE_ALLOWED_DOMAINS="blackbird.ir"
GOOGLE_AUTHORIZED_EMAILS="owner@blackbird.ir:admin"   # email:role با کاما
BLACKBIRD_OWNER_EMAIL="owner@blackbird.ir"            # اختیاری؛ همیشه admin
```

## مدل دسترسی و امنیت

| نقش | اختیارات |
|---|---|
| `user` | مشاهدهٔ داشبورد/موبایل، اخبار، چرخه، بانک استراتژی |
| `employer` | همان + گزارش‌های سازمانی |
| `admin` | توقف/ادامه، پیکربندی، whitelist/env، تأیید دستی، عملیات `/ops/*` |

- APIها **default-deny** هستند؛ مسیرهای عمومی فقط: `/`، `/demo`، `/dashboard`،
  `/guide`، `/mobile`، `/health*`، `/api/public/status`، `/api/session`، مسیرهای
  ورود و `/static/*`. بقیه نشست عضو می‌خواهند.
- کوکی نشست `bb_session` با `HttpOnly` + `SameSite=Lax` (+ `Secure` روی HTTPS)؛
  توکن در `localStorage` نیست. درخواست‌های تغییردهنده هم‌مبدأ، بدنه حداکثر ۶۴KB.
- تأیید توکن گوگل با RS256 خالص پایتون؛ خطای کلید/شبکه = شکست احراز (fail-closed).
- CSP سخت‌گیرانه است؛ تنها استثنای اینلاین، مسیر `/mobile` است (داشبورد جدید +
  iframe اخبار sandboxشده). فایل ایستا با `resolve` امن (ضد traversal) سرو می‌شود،
  اسرار در فهرست متغیرها ماسک می‌شوند.
- درخواست‌های ردشده در **صف تأیید دستی** می‌مانند تا مدیر اشتباه را اصلاح کند
  (`/api/admin/confirmations*`، فقط admin).

## داده و صداقت منشأ

منشأ داده همیشه برچسب می‌خورد: سرور دائمی با `AutoFeed` (Bybit/Binance؛ فارکس:
Frankfurter)، روی Vercel فید عمومی زندهٔ بدون کلید در هر درخواست
(`live-public:<source>`). در نبود داده، `no-data` نمایش داده می‌شود —
**عدد ساختگی هرگز ساخته نمی‌شود.** اخبار موبایل (`/api/news`) فقط از
`MediaMonitor` واقعی می‌آید و نشست عضو می‌خواهد.

## موتور و حدود اعمال‌شده

`RuleBook` (`blackbird/live/rulebook.py`) صرفاً قانون‌محور است: ورود فقط با
لبهٔ قیمتی چندبرابر هزینهٔ رفت‌وبرگشت و ATR کافی؛ حد ضرر ATRمحور و هدف با RR ثابت.
همین قوانین در `constitution/` اعلانی‌اند و با تست parity (تطابق ۱۰۰٪) قفل شده‌اند.

پارامتر فعلی (پس از بک‌تست ۲۴ماهه): `ema_fast=20`، `ema_slow=100`، `atr_period=14`،
`atr_mult=1.5`، `rr=2.0`، `min_edge_mult=1.5`، `min_atr_mult=1.2`،
`max_hold_bars=12`، `slope_lookback=3`.

حدود سخت: ریسک هر معامله ۰٫۵٪، سقف هر پوزیشن ۲۰٪، زیان روزانه ۴٪، دراوداون ۱۲٪
(Kill Switch)، سقف ۳۰ معامله در روز، کول‌داون ۶۰۰ ثانیه.

## بک‌تست واقعی ۲۴ماهه

داده Binance (BTC/ETH روزانه، BTC ‏4h و ‏1h؛ دسامبر ۲۰۲۴ تا دسامبر ۲۰۲۶)،
هزینهٔ رفت‌وبرگشت ۰٫۲۲٪ — جزئیات: `reports/backtest_24m/REPORT_FA.md`

| حالت (ریسک ۰٫۵٪) | BTC روزانه | ETH روزانه |
|---|---:|---:|
| پایه EMA 12/48 | +4.39% (DD 2.81%) | +6.37% (DD 3.00%) |
| **تیون‌شده EMA 20/100** | **+6.78% (DD 1.73%)** | +3.38% (DD 3.92%) |
| خرید و نگهداری (بنچمارک) | −51.37% (DD 65.44%) | −60.61% (DD 72.48%) |

روی تایم‌فریم ۴ساعته و ۱ساعته هر دو تنظیم منفی‌اند؛ پارامتر تیون‌شده برای کندل
روزانه اعتبارسنجی شده است. این نتایج درون‌نمونه‌اند و سود آینده را تضمین نمی‌کنند.

## استقرار

- **سرور دائمی (پیشنهادی):** `run_dashboard.py` (دروازه + داشبورد + موتور + تونل اختیاری)
  یا فقط `run_dashboard_orig.py`. چک‌لیست botkeep: `DEPLOY-BOTKEEP.md`.
- **Vercel:** `api/index.py` + `vercel.json`؛ متغیرها در پنل Vercel (نه مخزن)؛
  موتور دائمی نیست و فید عمومی زنده صادقانه برچسب می‌خورد.
- **GitHub Pages:** همین سایت از `docs/` با `.github/workflows/pages.yml` منتشر می‌شود.

## تست

```bash
python3 -m unittest discover -s tests
```

۱۷۶ تست در ۱۲ فایل: احراز هویت (امضا، aud/iss/exp، non-member)، ورودهای چهارگانه،
default-deny، CSP و هدرها، CSRF/هم‌مبدأ، پیمایش مسیر، ماسک اسرار، انقضای نشست،
توقف/ادامه، کول‌داون و حدود ریسک، هم‌ارزی ConstitutionEngine و RuleBook.

## ساختار

```
blackbird/                موتور، سازمان‌ها، امنیت، وزارت‌ها، RuleBook
dashboard/                index · guide · demo · openmind · mobile
dashboard/static/         CSS/JS، فونت و دارایی‌های موبایل
constitution/             قانون اساسی اعلانی (A1..) + تاریخچه
docs/                     سایت GitHub Pages (خانه + راهنما/معماری/امنیت/بک‌تست/استقرار/FAQ)
reports/backtest_24m/     گزارش بک‌تست واقعی ۲۴ماهه
Vision/                   چشم‌انداز، سناریو و اسناد داوری (فهرست: Vision/README.md)
tests/                    تست‌ها
run_dashboard.py          لانچر کامل سرور (دروازه + داشبورد + موتور)
run_dashboard_orig.py     اجرای مستقیم داشبورد
run_paper.py / run_live.py  اجرای پیپر / مسیر زندهٔ جدا (خارج از قرارداد پیش‌فرض پیپر)
```

## اسناد

- فهرست چشم‌انداز: `Vision/README.md`
- راهنما: مسیر `/guide` (پس از ورود) و سایت Pages ← «راهنما»
- استقرار botkeep: `DEPLOY-BOTKEEP.md`
