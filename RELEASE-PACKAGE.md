# بسته Released سرور BlackBird 3.4

فایل ZIP از طریق ورک‌فلو `.github/workflows/release.yml` روی هر پوش به `master` (یا انتشار ریلیز دستی) ساخته و به عنوان Asset ریلیز آپلود می‌شود.

## فایل‌های داخل ZIP

| پوشه/فایل | توضیح |
|---|---|
| `blackbird/` | موتور، سازمان‌ها، امنیت، RuleBook، فیدها، استارتاپ |
| `dashboard/` | داشبورد دسکتاپ، راهنما، دمو، موبایل (`/mobile`) |
| `constitution/` | قانون اساسی اعلانی |
| `run_dashboard.py` | لانچر کامل سرور (دروازه + داشبورد + موتور) |
| `run_dashboard_orig.py` | اجرای مستقیم داشبورد |
| `run_paper.py` | اجرای چرخه پیپر |
| `config.json` | پیکربندی نمادها و فیدها |
| `.env.example` | الگوی متغیرهای محیطی (سرور side) |
| `vercel.json` | ورودی سرلس Vercel |
| `reports/backtest_24m/` | گزارش بک‌تست ۲۴ماهه |
| `README.md` | راهنمای اجرا و استقرار |
| `DEPLOY-BOTKEEP.md` | چک‌لیست botkeep |

## نصب دستی روی سرور

```bash
unzip blackbird-server-3.4.0.zip -d blackbird-server
cd blackbird-server
cp .env.example .env
nano .env                 # مقادیر واقعی راonly در این فایل بگذارید
python3 run_dashboard.py  # کامل: دروازه + داشبورد + موتور پیپر
# یا فقط داشبورد:
python3 run_dashboard_orig.py   # پورت پیش‌فرض 20089
```

## چک‌لیست پس از نصب
- `GET /healthz` → ۲۰۰
- `GET /` → دموی کهکشان (ناشناس) / داشبورد (عضو)
- `GET /mobile` → داشبورد موبایل جدید
- `python3 -m unittest discover -s tests` → ۱۷۶ OK

> Paper-only: بدون معاملهٔ زنده، بدون کلید صرافی در حالت پیپر.
