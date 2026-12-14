# نصب روی اندروید (Termux) — بسته آموزشی-پژوهشی BlackBird

This package runs BlackBird in **paper mode** on Android with **real market data** (no live broker keys).
It is intended for education/research, not production trading.

## پیش‌نیازها
- اندروید با برنامه **Termux** (از F-Droid)
- اینترنت برای دریافت دادهٔ Binance/Bybit (بسته AutoFeed)

## مراحل نصب

```bash
pkg update && pkg install python git
git clone https://github.com/vAHiD55555/BlackBird-VerdRoid.git
cd BlackBird-VerdRoid

# متغیرها را فقط در .env بگذارید (نه در مخزن)
cp .env.example .env
nano .env   # BLACKBIRD_MODE=paper  و نمادها را تنظیم کنید

# اجرای داشبورد (پورت 20089)
python3 run_dashboard_orig.py

# یا اجرای کامل (دروازه + داشبورد + موتور پیپر)
python3 run_dashboard.py
```

## داشبورد موبایل
بعد از اجرا، در مرورگر اندروید باز کنید:
```
http://127.0.0.1:20089/mobile
```

صفحه `/mobile` ورودی‌های چهارگانه را دارد (معمولی، گوگل، گیت‌هاب، Cloudflare Access) و فقط داده‌های نشست‌دار را می‌خواند.

##다खلیات کاربر (Intervention)
- دکمه «اجرای چرخه» پیشنهاد را می‌سازد؛ در حالت پیپر**.
- کاربر می‌تواند از طریق منوی داشبورد معامله را **تایید/رد** کند قبل از ثبت در ژورنال پیپر.
- «توقف اضطراری» Kill Switch را فعال می‌کند (دراوداون ۱۲٪).

## ساخت APK (اختیاری)
ساخت APK نیاز به Android SDK و buildozer دارد.Workflow `.github/workflows/android.yml` این کار را روی GitHub Actions انجام می‌دهد (نیاز به self-hosted runner یا پیکربندی کامل Android SDK در رنر有免费).
فایل خروجی: `android/bin/BlackBirdMobile-3.4.0.apk`

## امنیت
- فقط حالت پیپر فعال است (`BLACKBIRD_MODE=paper`).
- هیچ کلید صرافی زنده در بسته نیست.
- داده‌های بازار با برچسب منشأ (`live-public` / `real`) نمایش داده می‌شوند.
