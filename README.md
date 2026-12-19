# BlackBird 3.xx

داشبورد عملیات سازمان بلک‌برد — بازطراحی‌شده با زبان بصری اپل و معماری تعاملی
مایکروسافت (ریل ناوبری، نوار فرمان، بازرس جزئیات، نوار وضعیت)، همراه با
احراز هویت واقعی گوگل و دموی کهکشان برای افراد غیرعضو.

بدون وابستگی خارجی؛ فقط Python standard library. فرانت‌اند بدون CDN و
بدون فریم‌ورک است (CSS/JS محلی + فونت Vazirmatn خودمیزبان).

## اجرا

```bash
cp .env.example .env    # مقادیر را در .env تنظیم کنید
python3 run_dashboard.py          # http://127.0.0.1:20089
PORT=5000 python3 run_dashboard.py
```

`run_dashboard.py` فایل `.env` کنار خودش را می‌خواند؛ متغیرهای محیطی موجود
همیشه بر آن اولویت دارند.

### پیش‌نمایش داخل iframe

پیش‌فرض امن است: `X-Frame-Options: DENY` و `frame-ancestors 'none'`.
اگر می‌خواهید صفحه در پنل/iframe یک میزبان دیده شود، فقط برای همان اجرا و
فقط «مبدأ دقیق» همان پنل را بنویسید (بدون مسیر و بدون `*`):

```bash
BLACKBIRD_FRAME_ANCESTORS="https://panel.example.com" PORT=3000 python3 run_dashboard.py
```

`*` پذیرفته نمی‌شود؛ تنها مبدأ ذکرشده در iframe مجاز است. در تولید این
متغیر را تنظیم نکنید.

### کش دارایی‌ها

CSS/JS با `Cache-Control: no-cache` و `ETag` سرو می‌شوند: مرورگر هر بار
بازاعتبارسنجی می‌کند (پاسخ ۳۰۴ سبک است) و هر اصلاح ظاهری فوراً دیده می‌شود.
پیوند دارایی‌ها در HTML نسخهٔ `?v=` دارد؛ برای تغییر بعدی `ASSET_VERSION`
در `blackbird/server.py` را بالا ببرید.

### تم روشن / تیره

تم تیره به‌صورت خودکار از تنظیم سیستم (`prefers-color-scheme`) پیروی می‌کند.
دکمهٔ خورشید/ماه در نوار فرمان، انتخاب دستی را در `localStorage` نگه می‌دارد
و رنگ نوار مرورگر (`theme-color`) را هم هم‌راستا می‌کند. همهٔ رنگ‌ها توکن‌های
`app.css` هستند؛ تم تیره فقط همان توکن‌ها را بازتعریف می‌کند.

- `/` → دموی کهکشان برای ناشناس‌ها؛ عضو واردشده به `/dashboard` هدایت می‌شود.
- `/dashboard` → داشبورد (فقط عضو سازمانی).
- `/guide` → راهنمای جامع، هم‌وزن داشبورد (فقط عضو).
- `/healthz` → سلامت سرویس.

## فعال‌سازی ورود گوگل

۱. در Google Cloud Console یک **OAuth 2.0 Client ID** از نوع *Web* بسازید.
۲. مبدأ سایت را در *Authorized JavaScript origins* ثبت کنید (مثلاً `https://dash.example.com`).
۳. متغیرها را تنظیم کنید:

```bash
export GOOGLE_CLIENT_ID="xxxxx.apps.googleusercontent.com"
export GOOGLE_ALLOWED_DOMAINS="blackbird.ir"
export GOOGLE_AUTHORIZED_EMAILS="owner@blackbird.ir:admin"
export BLACKBIRD_OWNER_EMAIL="owner@blackbird.ir"
```

بدون `GOOGLE_CLIENT_ID` ورود غیرفعال می‌ماند و همه فقط دمو را می‌بینند؛ این
حالت امن است. اگر هیچ عضوی تعریف نشود، حتی حساب گوگل معتبر هم فقط دمو می‌بیند.

## مدل دسترسی

| نقش | اختیارات |
|---|---|
| `user` | مشاهدهٔ داشبورد، اجرای چرخه، بانک استراتژی |
| `employer` | همان + گزارش‌های سازمانی |
| `admin` | توقف/ادامه، پیکربندی، وضعیت امنیتی و نشست‌ها |

- تأیید توکن ID گوگل با **RS256** و پیاده‌سازی خالص پایتون؛ در نبود کلید یا
  خطای شبکه، احراز هویت **fail-closed** شکست می‌خورد.
- نشست در کوکی `HttpOnly` + `SameSite=Strict`؛ هیچ توکنی در `localStorage` نیست.
- APIها **default-deny** هستند؛ فقط `/healthz`، `/api/public/status`،
  `/api/session`، `/api/auth/google` و فایل‌های ایستا عمومی‌اند.
- درخواست‌های تغییردهنده باید هم‌مبدأ باشند؛ بدنه حداکثر ۶۴KB.
- مسیر فایل ایستا با `resolve` امن محدود می‌شود (بدون path traversal).
- مقادیر حساس در فهرست متغیرها ماسک می‌شوند.

## داده

این نمونه با `SyntheticProvider` (Paper) کار می‌کند و این موضوع در داشبورد،
نوار وضعیت و `/api/overview` با برچسب `synthetic-paper` اعلام می‌شود. هیچ
عدد بازاری جعل نمی‌شود. مسیر اجرای زندهٔ صرافی در `run_live.py` است.

## حدود اعمال‌شده در چرخه

ضرر روزانه ۴٪، دراوداون ۱۲٪ (Kill Switch)، ریسک هر معامله ۰.۵٪، سقف هر پوزیشن
۲۰٪، سقف هر نماد ۲۵٪، سقف ۳۰ معامله در روز، کول‌داون ۶۰۰ ثانیه پس از ۴ باخت
متوالی، حداقل نوشنال ۱۵ دلار و رد دادهٔ کهنه. سقف پوزیشن باز/مواجههٔ خالص به
سبد پوزیشن نیاز دارد و در مسیر `run_live` اعمال می‌شود.

## تست

```bash
python3 -m unittest discover -s tests -v
```

پوشش: احراز هویت (امضا، aud/iss/exp، non-member)، default-deny، پیمایش مسیر،
هدرهای امنیتی، CSRF، ماسک اسرار، انقضای نشست، توقف/ادامه، کول‌داون و حدود ریسک.

## ساختار

```
blackbird/            موتور، سازمان، امنیت، وزارت‌ها
dashboard/            index.html (داشبورد)، guide.html، demo.html
dashboard/static/     app.css، app.js، guide.js، galaxy.js، فونت
tests/                تست‌های واحد و امنیتی
```

## استقرار روی Vercel

- متغیرها را در Vercel → Settings → Environment Variables بگذارید (نه در مخزن):
  `BLACKBIRD_FEED=auto`، `GOOGLE_CLIENT_ID`، `GOOGLE_AUTHORIZED_EMAILS` (مثلاً `you@example.com:admin`)
  و در صورت نیاز `CLOUDFLARE_ACCESS_ALLOWED_EMAILS`.
- روی Vercel موتور دائمی نیست؛ فید عمومی زندهٔ بدون کلید (Bybit → OKX → Bitget → MEXC؛
  فارکس: Frankfurter) در هر درخواست خوانده می‌شود و منشأ داده در داشبورد
  (`live-public:<source>`) نمایش داده می‌شود.
- اگر همهٔ منابع شکست بخورند داشبورد صادقانه `no-data` نشان می‌دهد؛ عدد ساختگی ساخته نمی‌شود.
  اجرا فقط Paper است و کلید صرافی لازم نیست.
- وضعیت نشست/حساب درون‌حافظهٔ تابع است؛ Vercel برای مشاهدهٔ زنده و دمو مناسب است و اجرای
  موتور دائمی روی سرور (VPS) انجام می‌شود.


## Paper safety and diagnostics

The GPT-Advanced branch includes a read-only accounting inspector and signal-rejection report. These commands do not place orders or modify strategy parameters:

```bash
python -m blackbird.live.inspector
python -m blackbird.live.inspector --mark PRICE
python -m blackbird.live.signal_diagnostics --hours 48
```

- The Inspector returns `PASS` or `BLOCK` after reconciling broker state, fees, funding, PnL, and hash-chained journals.
- Signal diagnostics reports the recorded reasons a ConstitutionEngine evaluation did not produce a proposal.
- A `NO_DATA` result means the engine has not yet recorded evaluations in the requested window.
- New entries remain Paper-only and are vetoed when the Inspector cannot reconcile the account.
