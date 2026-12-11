# Idea — پوشهٔ ایده‌ها، گفتگوها و خط فکری

این پوشه حاوی تمام گفتگوها، خط فکری، چرایی ساخت و فرایند تفکر تا اجرا
برای پروژهٔ **BlackBird v3.3.3** است.

## فایل‌ها
- `thought-process.md`: خط فکری و فرایند تفکر تا اجرا (از تحلیل تا آپلود)
- `conversation-summary.md`: خلاصهٔ گفتگوهای کاربر و دستیار (چندین روزه)
- `rationale.md`: چرایی ساخت این پروژه به این شکل

## فرایند تفکر تا اجرا
1. تحلیل داشبورد موجود و شناسایی مشکلات
2. طراحی راه‌حل‌ها (exact-origin, ETag, dark theme)
3. پیاده‌سازی امنیت (Google OAuth, default-deny)
4. پیاده‌سازی گزارش‌دهی (ساعتی + چرخش روزانهٔ تهران)
5. پیاده‌سازی ریسک (kill switch, cooldown, daily loss)
6. استقرار (botkeep, .env.example, DEPLOY guide)
7. آپلود GitHub (repo, Pages, Idea folder)
8. شبیه‌سازی ۲ ساله (3 seeds, +35% تا +39.7% بازده)
9. بستهٔ استقرار botkeep + چک‌لیست

## بستر پروژه
- **زبان**: Python 3 (standard library only — بدون وابستگی خارجی)
- **پورت پیش‌فرض**: 20089
- **مخزن GitHub**: `vAHiD55555/BlackBird-v3.3.3` (شاخهٔ master)
- **حساب GitHub**: github_radian-hatted (vAHiD55555)
- **ایمیل admin**: vAHiD.GhaziNour@gmail.com
- **تست‌ها**: 103 تست OK
- **سیستم آنلاین**: http://127.0.0.1:20089

## ساختار پروژه
- `blackbird/` — ۷ لایه: core, cognitive, governance, immune, evolution, security, notify, legal, architect
- `blackbird/live/` — زیرساخت زنده: config, feeds, brokers, rulebook, state, spool, tracker, journal, strategy, bank, researcher, plugins, opportunity, backtest
- `blackbird/cores/` — سه هستهٔ مستقل + سرپرست: core_alpha, core_beta, core_gamma, supervisor
- `blackbird/security/` — سپر دیجیتال: crypto, ids, shield, access, google_auth, cloudflare
- `blackbird/notify/` — کانال تلگرام + دو مخبر مخفی + رسانه/خبر + ایمیل
- `blackbird/legal/` — مشاور حقوقی
- `blackbird/architect/` — معمار سازمان
- `blackbird/monitor/` — پایش بار هسته‌ها، منابع خارجی، فیلتر هزینه/فایده
- `blackbird/ministry/` — وزارت‌ها (عمران، برنامه/بودجه، دارایی، وکیل‌مدافع)
- `blackbird/resources/` — مدیریت منابع سازمانی و مدل‌های AI رایگان
- `dashboard/` — داشبورد Apple/Microsoft UI + galaxy demo + guide
- `tests/` — 103 تست
- `Idea/` — این پوشه: ایده‌ها، گفتگوها، خط فکری

## نسخه ۳.۱ — دسترسی، UI و سخت‌سازی
- APIها پیش‌فرض-بسته‌اند (default-deny)
- ورود گوگل واقعی: تأیید RS256 با پیاده‌سازی خالص پایتون، fail-closed
- جلسه در کوکی HttpOnly + SameSite=Strict
- فرانت‌اند بدون CDN و بدون inline style/script (CSP سخت‌گیرانه)
- داده صادقانه: SyntheticProvider با برچسب synthetic-paper
- حدود ریسک در چرخه اعمال می‌شوند (4%/12%/0.5%/20%/30 معامله/کول‌داون 600ث/15$)
- KillSwitch یک منبع حقیقت است
"