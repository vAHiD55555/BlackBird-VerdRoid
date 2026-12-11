# BlackBird — Project Notes

## کاربر
- **کاربر ADHD دارد.** در تمام گفتگوها لحاظ کن: خلاصه‌های کوتاه، بولت‌های واضح، اولویت‌گذاری، تقسیم کارهای بزرگ به گام‌های کوچک قابل‌پیگیری، و ارائهٔ بصری/نمونه‌ای.

## استقرار روی سرور (botkeep.cloud، پلن رایگان)

- اجرا: `python run_dashboard.py` → پورت از `PORT` (پیش‌فرض ۸۰۰۰)، هاست `0.0.0.0`
- فایل‌ها: `Procfile` (فرآیند وب)، `.env.example` (مثال متغیرهای محیطی)، `runtime.txt` (پایتون)
- بدون وابستگی خارجی؛ فقط standard library → مناسب پلن رایگان
- endpoints سلامت: `/health`, `/healthz`, `/readyz` → پاسخ `{"status": "ok"}`
- لاگ درخواست‌ها: `BLACKBIRD_QUIET=1` خاموش (پیشنهادی برای پلن رایگان)
- حالت پیش‌فرض: `paper` (بدون کلید API). حالت `live` نیاز به `BLACKBIRD_API_KEY` و `BLACKBIRD_API_SECRET` دارد.
- مسیرهای `/ops/*` نیاز به `ADMIN_TOKEN` دارند.

## اجرا و تست
- اجرای چرخه کامل: `python main.py`
- داشبورد: `python run_dashboard.py` → http://127.0.0.1:20089
- زیرساخت زنده (paper پیش‌فرض): `python run_live.py --once` / `--simulate N` / `Supervisor`
- تست‌ها: `python -m unittest discover -s tests -v`
- بدون وابستگی خارجی؛ فقط standard library (Python 3).

## ساختار
- `blackbird/` — ۷ لایه: `core`, `cognitive`, `governance`, `immune`, `evolution`, `security`, `notify`, `legal`, `architect`.
- `blackbird/live/` — زیرساخت زنده: `config`, `feeds`, `brokers`, `rulebook`, `state`, `spool`, `tracker`, `journal`, `strategy`, `bank`, `researcher`, `plugins`, `opportunity`, `backtest`.
- `blackbird/cores/` — سه هستهٔ مستقل + سرپرست: `core_alpha` (بدن)، `core_beta` (ذهن)، `core_gamma` (ایمنی/دلفین)، `supervisor`.
- `blackbird/security/` — سپر دیجیتال: `crypto` (امضا/رمزنگاری)، `ids` (تشخیص نفوذ)، `shield` (ترکیب).
- `blackbird/notify/` — کانال تلگرام + دو مخبر مخفی (public / angrybird) + رسانه/خبر (`media.py`) + ایمیل (`email.py`).
- `blackbird/legal/` — مشاور حقوقی (رصد قوانین، هشدار تعارض، jurisdictions).
- `blackbird/architect/` — معمار سازمان (اسناد هویت، تشخیص ضعف، پیشنهاد بازسازی).
- `blackbird/monitor/` — پایش بار هسته‌ها (`load_monitor.py`)، منابع خارجی (`source_monitor.py`)، فیلتر هزینه و فایده (`cost_benefit.py`).
- `blackbird/ministry/` — وزارت‌ها:
  - **وزارت عمران و توسعه**: ۳ منبع ناظر + اجماع ۷۷٪ + اجرا در Paper mode.
  - **وزارت برنامه و بودجه (استراتژیست)**: مدل‌های سازگار با زیرساخت وارد می‌شود؛ استراتژی به شورا می‌رود → تائید ۷۷٪ → سوداگر سازمان → استراتژیست نظارت.
  - **وزارت دارایی و بانکداری**: مسئول حمل پول، پرداخت و دریافت در هر معامله. گزارش عملکرد جداگانه در پایان هر معامله و روز مالی. تائید عدم تناقض با وکیل‌مدافع.
  - **وکیل‌مدافع (NanDark Lawyer)**: گزارشات تلگرام + رونوشت به شورا. اسناد قابل اعتنا با اهمیت بالا.
- `blackbird/resources/` — مدیریت منابع سازمانی و مدل‌های AI رایگان: برنامه‌ریز کار، انتخاب مدل رایگان، محاسبه‌گر هزینه، مجرای هوش مصنوعی.

## نکات کلیدی
- **ثبت فعالیت مدل‌ها همیشه روشن است** (دستور دائمی کاربر، تا توقف صریح او): هر فراخوانی `AIManager.handle` در `var/model_reports.jsonl` ثبت می‌شود؛ سهم ۴۸ساعته با `get_provider_summary(since_hours=48)` یا `AI.snapshot()["model_reports"]`. خاموشی اضطراری: `BLACKBIRD_MODEL_REPORTING=0`.
- **بدون ویرایش فایل روی سرور**: استراتژی‌ها داده هستند (JSON)، نه کد.
- Proposal.rationale اجباری است؛ KillSwitch مستقیم به Account وصل است.
- PaperBroker از بلند و کوتاه پشتیبانی می‌کند.
- CoreAlpha در هر چرخه از بانک استراتژی براساس رژیم بازار انتخاب می‌کند.
- بک‌تست صادقانه: از همان RuleBook و CoreAlpha استفاده می‌کند، هیچ سود مصنوعی تزریق نمی‌شود.
- اجماع استراتژی: حداقل ۷۷٪ (به جای ۷۵٪ قبلی) برای تائید به سوداگر سازمان.
- **گزارشات**: تمام گزارش‌ها و لاگ‌ها در پوشه `reports/` ذخیره می‌شوند (نه `var/`). فایل اصلی: `reports/paper_report.json`.
- ساختار وزارتخانه‌ها:
  - وزارت برنامه و بودجه: مدل‌های AI سازگار با زیرساخت → استراتژیست → شورا (≥۷۷٪) → سوداگر سازمان → نظارت استراتژیست.
  - وزارت دارایی و بانکداری: حمل پول/پرداخت/دریافت → گزارش عملکرد جداگانه → تائید عدم تناقض با وکیل.
  - وکیل‌مدافع نان‌دارک: گزارش تلگرام + رونوشت شورا → اسناد قابل اعتنا.

## نسخه ۳.۱ — دسترسی، UI و سخت‌سازی (قواعد الزامی)

- **APIها پیش‌فرض-بسته‌اند.** فقط `/healthz`, `/api/public/status`, `/api/session`,
  `/api/auth/google` و `/static/*` عمومی‌اند. هیچ دادهٔ مالی/عملیاتی را عمومی نکنید.
- **ورود گوگل واقعی است**: تأیید RS256 با پیاده‌سازی خالص پایتون و fail-closed؛
  هیچ «fallback بدون بررسی امضا» مجاز نیست. عضویت از `GOOGLE_ALLOWED_DOMAINS`
  یا `GOOGLE_AUTHORIZED_EMAILS` می‌آید؛ حساب گوگلِ غیرعضو فقط دمو می‌بیند.
- **جلسه** در کوکی `HttpOnly` + `SameSite=Strict` است؛ توکن را در localStorage،
  URL یا JavaScript قرار ندهید. همهٔ POSTها باید هم‌مبدأ باشند.
- **فرانت‌اند بدون CDN و بدون inline style/script** است تا CSP سخت‌گیرانه بماند
  (`style-src 'self'`). فونت و دارایی‌ها محلی‌اند.
- **داده صادقانه**: مسیر داشبورد `SyntheticProvider` است و باید `synthetic-paper`
  برچسب بخورد. هیچ عدد بازار جعل نمی‌شود.
- **حدود ریسک در چرخه اعمال می‌شوند** (۴٪/۱۲٪/۰.۵٪/۲۰٪/۳۰ معامله/کول‌داون ۶۰۰ث/۱۵$).
  `KillSwitch` یک منبع حقیقت است و `resume` فقط زیر حد دراوداون پذیرفته می‌شود.
- تست‌ها: `python3 -m unittest discover -s tests -v` باید سبز بماند.