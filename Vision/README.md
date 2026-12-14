# Vision — چشم‌انداز و اسناد مرجع BlackBird

این پوشه «چرایی و داستان» پروژه است؛ وضعیت اجرایی فعلی همیشه در کد و README ریشه مخزن است.
Paper-only: هیچ سندی در این پوشه مجوز معاملهٔ زنده یا نگهداری سکرت در مخزن نیست.

## به‌روزرسانی ۲۰۲۶-۱۲-۱۴ (هم‌راستا با کد فعلی 3.4.0)

- **داشبورد موبایل جدید** (`dashboard/mobile.html`) به‌صورت `/mobile` وصل شد؛
  اخبار از `/api/news` (فقط دادهٔ واقعی `MediaMonitor`، نشست عضو لازم) و
  سلامت اتصال از `/healthz`.
- **احراز هویت چهارروشهٔ هم‌زمان:** معمولی (`BLACKBIRD_USERS`)، گوگل (GSI/RS256)،
  گیت‌هاب OAuth (`/api/auth/github` + callback) و Cloudflare Access (فقط JWT).
  صفحهٔ ورود روش‌های فعال را از `/api/session` می‌خواند.
- **پارامتر موتور تیون شد:** EMA ‏20/100 از بک‌تست واقعی ۲۴ماهه (BTC روزانه:
  ‎+6.78%‎ با افت ‎1.73%‎ در برابر پایه ‎+4.39%‎؛ بنچمارک خریدونگهداری ‎−51.37%‎).
  ریسک روی ۰٫۵٪ ماند. گزارش: `reports/backtest_24m/REPORT_FA.md`.
- **هشدار تایم‌فریم:** پارامتر روزانه روی ۱ساعته/۴ساعته معتبر نیست (نتیجه منفی)؛
  برای تایم‌فریم پایین تیون جدا لازم است.

## فهرست اسناد

| سند | موضوع | وضعیت |
|---|---|---|
| [`BlackBird_Living_Scenario_FA.md`](BlackBird_Living_Scenario_FA.md) | سناریوی زندهٔ مرجع داستان/محصول (فایل حجیم) | مرجع زنده؛ برای وضعیت کد به README ریشه نگاه کنید |
| [`BlackBird_Phase2_Phase3_Strategy_FA.md`](BlackBird_Phase2_Phase3_Strategy_FA.md) | استراتژی فاز ۲ (Paper) و فاز ۳ (شورای هوش مصنوعی) | تاریخی-راهبردی؛ بخش «واقعیت فعلی کد» را با کد امروز بسنجید |
| [`BlackBird_Technique_Bank.md`](BlackBird_Technique_Bank.md) | تکنیک‌بانک ترید: قالب تکنیک و مسیر سنجش آمادگی ایجنت | مرجع تکنیک‌ها |
| [`trading_applications_and_techniques.md`](trading_applications_and_techniques.md) | ابزارها و تکنیک‌های ترید و معیار انتخاب آن‌ها | مرجع پژوهشی |
| [`BlackBird_Security_Review.md`](BlackBird_Security_Review.md) | مرور امنیتی داشبورد (با بنر به‌روزرسانی ۲۰۲۶-۱۲-۱۴ در صدر) | برای مالک/داوری؛ متن تاریخی 3.3.0 + به‌روزرسانی |
| [`BlackBird_Arbitration_Checklist.md`](BlackBird_Arbitration_Checklist.md) | چک‌لیست تکمیل داوری اصلاحات داشبورد | تاریخی (۲۰۲۶-۱۲-۱۱) |
| [`Idea/`](Idea/) | ایدهٔ اولیه: خلاصهٔ گفت‌وگو، چرایی و فرایند فکر | آرشیو منشأ |

## قانون خواندن Vision

1. برای «الان چه کار می‌کند؟» → README ریشه و کد.
2. برای «چرا این‌طور طراحی شد؟» → Living Scenario و اسناد Idea.
3. برای «امنیت امروز چیست؟» → بنر صدر Security Review + صفحهٔ «امنیت و ورود» در GitHub Pages.
4. برای «بازده واقعی چقدر بود؟» → `reports/backtest_24m/REPORT_FA.md` (نه حدس‌های تاریخی این پوشه).
