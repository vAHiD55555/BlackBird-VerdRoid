# ممیزی آمادگی فارکس برای Paper Trading

**تاریخ بررسی:** 2026-12-21  
**مخزن:** `vAHiD55555/BlackBird-VerdRoid`  
**شاخهٔ پایه:** `integration/live-paper-dashboard`  
**SHA پایه:** `8505a40f4fa8e4fd4973379ab827395c2a9e1bb3`  
**شاخهٔ کار:** `gpt-6/forex-paper-readiness`

## نتیجهٔ اصلی

زیرساخت فارکس در مخزن وجود دارد، اما در وضعیت فعلی برای ارزیابی معتبر سودآوری فارکس آماده نیست. اتصال موجود به Frankfurter نرخ مرجع روزانه است؛ مظنهٔ لحظه‌ای قابل‌معامله، Bid/Ask یا اسپرد زنده ارائه نمی‌کند. بنابراین نباید خروجی آن را به‌عنوان اجرای معاملاتی قابل‌اتکا تفسیر کرد.

به همین دلیل مسیر پیش‌فرض «تغییر کامل بازار به فارکس» را فعال نکردم. اول ایمنی مسیر Paper و صحت حسابداری آن اصلاح شد؛ اتصال فید معاملاتی واقعی، کار مستقل بعدی است.

## شواهد از کد فعلی

1. `blackbird/live/feeds.py`:
   - `FrankfurterFeed` صراحتاً کیفیت `reference_real` دارد.
   - نرخ از endpoint روزانهٔ `/latest` گرفته می‌شود.
   - کندل‌ها از نرخ‌های روزانه ساخته می‌شوند؛ حجم صفر است و OHLC دامنهٔ درون‌روزی بازار را نشان نمی‌دهد.
   - این داده Bid/Ask و نرخ قابل‌معامله نیست.

2. `blackbird/live/instruments.py`:
   - نمادهای فارکس به Frankfurter و `forex_paper` هدایت می‌شوند.
   - کیفیت داده برای این مسیر `reference_real` تعریف شده است.

3. `run_paper.py` پیش از این اصلاح:
   - کیفیت `reference_real` را فقط هشدار می‌داد و `run_once(cfg)` را همچنان اجرا می‌کرد.
   - در نتیجه ممکن بود چرخهٔ استراتژی و Paper با نرخ مرجع روزانه اجرا شود، در حالی که گزارش فقط آن را «غیرقابل ارتقا» می‌نامید.

4. `blackbird/live/brokers/forex_paper.py`:
   - مدل هزینه، اسپرد و کارمزد تخمینی دارد؛ سواپ به‌صورت پیش‌فرض صفر است.
   - جفت‌های کراس فعلاً رد می‌شوند.
   - مسیر بستن جزئی پوزیشن یک اشکال حسابداری داشت: پس از محاسبهٔ سود/زیان مقدار باقی‌ماندهٔ پوزیشن را هم صفر می‌کرد.

## اصلاحات انجام‌شده در این شاخه

### 1. بستن جزئی پوزیشن فارکس

در `ForexPaperBroker.close()`:
- بستن بخشی از حجم دیگر کل پوزیشن را پاک نمی‌کند.
- مقدار باقی‌مانده با همان جهت، نماد و قیمت ورود حفظ می‌شود.
- پس از بستن کامل، وضعیت پوزیشن پاک می‌شود.

آزمون جدید:
- `test_partial_close_preserves_remaining_forex_position`

### 2. توقف چرخهٔ فارکس با دادهٔ غیرقابل‌معامله

در `run_paper.py`:
- اگر بازار فارکس باشد و کیفیت فید `real` نباشد، اجرای چرخه پیش از `run_once` متوقف می‌شود.
- Frankfurter، دادهٔ synthetic و حالت offline دیگر نمی‌توانند ورودی معاملاتی Paper تولید کنند.
- خروجی ساخت‌یافته با دلیل `forex_requires_fresh_tradable_quote_feed` چاپ می‌شود و کد خروج 3 است.
- این تغییر هیچ مسیر معاملهٔ زنده‌ای اضافه نمی‌کند.

### 3. آزمون خودکار

فایل `.github/workflows/python-tests.yml` اضافه شد تا روی شاخهٔ کار:
- کامپایل ماژول‌های پایتون انجام شود.
- کل مجموعهٔ `unittest` اجرا شود.

**وضعیت آزمون تأییدشده:** GitHub Actions روی commit کد/تست `5c1fa54cd3fb28bf8cc054ec590e13d19d30050e` با موفقیت پایان یافت: کامپایل موفق، `181 tests` در `4.453s`، نتیجه `OK`. اجرای CI: https://github.com/vAHiD55555/BlackBird-VerdRoid/actions/runs/50701611754 . این آزمون‌ها از fixture/mock استفاده می‌کنند؛ دسترسی زنده به یک FX quote provider در این مرحله اثبات نشده است.

## فید زندهٔ فارکس و اصلاحات مرحلهٔ دوم

### ارزیابی Biquote

مستندات عمومی Biquote می‌گویند endpoint خواندنی آن بدون API key و ثبت‌نام قابل استفاده است و quote شامل Bid، Ask، Mid، timestamp، source، marketState و quoteAgeSeconds است. endpoint سخت‌گیرانهٔ `allowStale=false` برای دادهٔ بیش از پنج دقیقه پاسخ خطا می‌دهد. برای BlackBird آستانهٔ محافظه‌کارانه‌تر ۶۰ ثانیه اعمال شده است.

نمونهٔ زندهٔ EURUSD در بررسی 2026-12-21 دریافت شد:
- bid: 1.06840
- ask: 1.06845
- mid: 1.068425
- quoteAgeSeconds: 10
- marketState: open
- source: ScoreCM.com

این فقط تأیید می‌کند که endpoint در زمان آزمایش یک quote تازه برگردانده است؛ دسترسی Katabump یا شبکهٔ محل استقرار هنوز آزمایش نشده و منبع نیز یک feed تجاری/CFD است، نه قیمت رسمی یک بازار متمرکز.

مستندات Biquote تصریح می‌کنند OHLC از mid ساخته می‌شود، پنجرهٔ آن rolling است نه آرشیو بلندمدت، حجم واقعی FX موجود نیست و برخی کندل‌های backfilled ممکن است از Bid یا Last ساخته شده باشند. بنابراین آداپتر BlackBird کندل باز و backfilled را حذف می‌کند و tickVolume را به‌عنوان حجم معامله جعل نمی‌کند.

### اصلاحات انجام‌شده در مرحلهٔ دوم

1. آداپتر `BiquoteFeed` اضافه شد:
   - خواندن Bid/Ask و Mid با timestamp و source.
   - رد quote کهنه‌تر از ۶۰ ثانیه، بازار بسته، stale flag و قیمت نامعتبر.
   - ساخت کندل از OHLC mid؛ فقط کندل بسته و غیر-backfilled.
   - ثبت spread واقعی quote به واحد basis point.
2. در حالت `auto/live`، نماد فارکس از Biquote استفاده می‌کند؛ Frankfurter فقط با انتخاب صریح برای تحلیل نرخ مرجع روزانه قابل استفاده است.
3. کیفیت فید Biquote با برچسب جداگانهٔ `live_quote` ثبت می‌شود؛ با فیدهای صرافی کریپتو با برچسب `real` یکی نیست و خودبه‌خود قابل ارتقا نیست.
4. دقت قیمت فارکس به ۸ رقم اعشار حفظ شد؛ گردکردن دو رقمی قبلی برای EURUSD و GBPUSD مخرب بود.
5. `CoreAlpha` در مسیر فارکس بدون quote تازهٔ Bid/Ask و spread معتبر اصلاً به ارزیابی/ورود نمی‌رسد؛ منبع، timestamp، سن quote و spread در ژورنال ثبت می‌شود.
6. اسپرد Paper از quote جاری گرفته می‌شود و در ورود/خروج نصف آن اعمال می‌شود؛ دیگر صرفاً به مقدار ثابت فرضی تکیه نمی‌شود.
7. کارمزد فارکس از درصدهای maker/taker کریپتو جدا شد. متغیر `BLACKBIRD_FOREX_COMMISSION_USD_PER_LOT` کارمزد USD برای هر لات استاندارد و هر سمت را تنظیم می‌کند. مقدار پیش‌فرض صفر صرفاً سناریوی spread-only است و نباید هزینهٔ واقعی بروکر تلقی شود.
8. خطای بستن جزئی پوزیشن همچنان با آزمون رگرسیون پوشش داده می‌شود.
9. اسکریپت مستقل `scripts/check_forex_feed.py` اضافه شد تا از خود هاست، دسترسی به چهار جفت اصلی و تازگی Bid/Ask را بدون API key یا وابستگی پایتونی بررسی کند.

## وضعیت آزمون

اجرای GitHub Actions روی commit `6b0481ed54a1be0da7736ca59f04c56dac5c41f6` موفق شد:
- کامپایل ماژول‌های پایتون و اسکریپت تشخیصی: موفق
- ۱۸۶ آزمون: موفق در ۳٫۸۰۳ ثانیه
- نتیجه: `OK`

گزارش اجرا: https://github.com/vAHiD55555/BlackBird-VerdRoid/actions/runs/50702214641

## مواردی که هنوز انجام نشده‌اند

1. تأیید دسترسی و پایداری Biquote از خود سرور Katabump و بررسی پیوستهٔ سن quote؛ endpoint در محیط کاربر هنوز آزمایش نشده است.
2. تأیید مستندات رسمی، پوشش نماد، محدودیت نرخ و دسترسی شبکهٔ منبع انتخابی.
3. افزودن منبع دوم مستقل برای مقایسهٔ Bid/Ask و کنترل اختلاف قیمت؛ Biquote به‌تنهایی برای نتیجه‌گیری کافی نیست.
4. تعیین کمیسیون، slippage و swap مطابق هزینه‌های واقعی سناریوی بروکر؛ پیش‌فرض صفر کمیسیون/سواپ فعلاً مدل هزینهٔ کامل نیست.
5. اعتبارسنجی محاسبهٔ pip value و تبدیل ارز مظنه برای جفت‌های مختلف؛ جفت‌های کراس تا آن زمان غیرفعال بمانند.
6. اجرای backtest با دادهٔ تاریخی واقعی، walk-forward و holdout خارج از نمونه.
7. مقایسهٔ خالص عملکرد فارکس و کریپتو با معیارهای یکسان: net expectancy، profit factor، drawdown، هزینه، تعداد معاملات و پایداری بین sessionها.

## تصمیم فنی

- **فارکس هنوز جایگزین کریپتو نمی‌شود.**
- هیچ تغییری به تنظیمات یا داده‌های استقرار کاربر اعمال نشده است.
- هیچ استقرار تولیدی انجام نشده است.
- هیچ API key، حساب بروکر یا مسیر سفارش زنده‌ای اضافه نشده است.
- تا زمان تکمیل فید Bid/Ask و آزمون هزینه‌ها، نتایج فارکس نباید به‌عنوان شواهد edge یا سودآوری پذیرفته شوند.

## گام بعدی

گام بعدی: آزمون endpoint از Katabump، مقایسهٔ quote با منبع دوم، دریافت دادهٔ تاریخی Bid/Ask (برای نمونه از Dukascopy) و سپس تست هزینه‌ها و walk-forward. تا آن زمان این شاخه صرفاً آماده‌سازی Paper است. اگر هیچ منبع بدون کلید و قابل‌دسترسی پیدا نشود، باید صریحاً متوقف شویم و از Frankfurter برای جعل دقت درون‌روزی استفاده نکنیم.

## Hard safety constraint: sanctions, access risk and no live Forex

Forex is a separate **paper-only** line in BlackBird. The following are hard
safety constraints, not preferences:

- **Sanctions and access risk:** BlackBird must not connect to a broker, bank,
  payment rail or venue that is restricted, sanctioned or unavailable from the
  operator's jurisdiction. We do not bypass restrictions, geoblocks, KYC or
  licensing controls.
- **Public Forex quotes only:** the feed uses public indicative Bid/Ask/Mid
  data (Biquote) with a hard 60-second max quote age. It rejects closed or
  stale markets, invalid spreads and open/backfilled bars. It never silently
  falls back to daily reference (Frankfurter) or synthetic prices.
- **No live broker connection, no broker credentials, no real orders:** the
  Forex broker is `ForexPaperBroker` only. `mode=live` with a Forex symbol is
  rejected by config validation and by `make_broker`. No Forex API keys or
  account credentials are accepted or stored.
- **Live Forex waits for a compliant licensed route:** live Forex trading is
  intentionally not implemented. It must wait until a compliant, licensed
  broker/route is approved for the operator's jurisdiction. Until then this
  line stays Paper-only and non-promotable.

## Feature flag, major pairs and cost gate

- **Off by default:** `BLACKBIRD_FOREX_ENABLED=0` by default. The runner,
  config validation, CoreAlpha and broker selection fail closed for Forex
  symbols until the operator explicitly sets `BLACKBIRD_FOREX_ENABLED=1`.
  Enabling it still allows Paper only.
- **Small major-pair set:** `EURUSD, GBPUSD, USDJPY, AUDUSD, USDCAD, USDCHF`
  (`FOREX_MAJOR_PAIRS`). Cross pairs are not enabled. Crypto symbols stay in
  `CRYPTO_SYMBOLS`; Forex uses its own broker file and separate state/journal
  files (`*_forex.json`, `*_forex.jsonl`).
- **Risk discipline:** RuleBook produces entry, stop and target with the same
  `risk_per_trade` and `max_position_fraction` limits; Forex caps margin with
  the configured leverage instead of crypto notional units.
- **Cost gate:** observed spread (round trip) plus a configurable
  USD-per-standard-lot commission on entry and exit. Expected profit must be
  strictly greater than total cost, otherwise the entry is blocked and
  journaled as `cost_gate_blocked`. Zero/default commission is labelled
  `spread_only_unverified` — a spread-only scenario, not a real broker cost.
  A configured commission is labelled `spread_plus_commission`.

## Offline tests

Offline unittest coverage includes stale/closed/future quotes, invalid
spreads, cost-gate spread and commission gating, zero-commission labelling,
partial-close commission accounting, feature-flag fail-closed behavior and
separate Forex ledgers.

## Separate Forex budget (paper only)

The Forex paper line runs on its own USD budget, separate from the main
BlackBird paper balance:

- `BLACKBIRD_FOREX_BALANCE` (default `100.0` USD) funds only Forex.
  The main `BLACKBIRD_BALANCE` never funds or limits Forex.
- `LiveConfig.active_balance` returns the Forex budget for Forex symbols and
  the main balance for crypto symbols. `make_broker`, `Store`, and
  `run_paper.py` use it, so Forex sizing and risk come from the Forex budget
  only.
- The Forex ledger (`live_state_forex.json`, `trades_forex.jsonl`),
  broker file (`broker_forex_paper.json`), journal (`*_forex.jsonl`), and
  spool (`var/spool_forex/`, including its own `HALT`) are all separate.
  A Forex budget exhaustion or Forex halt stops only Forex; the main paper
  engine keeps running. The main engine cannot halt Forex.
- The line stays off by default (`BLACKBIRD_FOREX_ENABLED=0`). To turn it on
  for paper only: `BLACKBIRD_FOREX_ENABLED=1` and
  `BLACKBIRD_FOREX_BALANCE=100`.


## وضعیت تأییدشدهٔ نهایی — ۲۰۲۶-۱۲-۲۶
- آخرین SHA شاخه: `ee2e2870cd01485bff5e3defec42fb9d43d08fbe`.
- GitHub Actions run #51024548069: کامپایل موفق، ۲۲۵ تست موفق؛ بررسی syntax جاوااسکریپت نیز موفق.
- PR #7 همچنان باز و Draft است و به شاخهٔ `integration/live-paper-dashboard` وابسته است.
- این نتیجه فقط تست‌های آفلاین را تأیید می‌کند. دسترسی واقعی Biquote از میزبان، منبع دوم، کمیسیون/لغزش/swap، pip value و walk-forward هنوز تأیید نشده‌اند.
- بنابراین خط فارکس همچنان پیش‌فرض خاموش (`BLACKBIRD_FOREX_ENABLED=0`) و فقط Paper می‌ماند؛ آمادهٔ استقرار یا پذیرش نهایی نیست.
