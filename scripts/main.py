def main() -> None:
    from blackbird.live.config import LiveConfig
    from blackbird.live.feeds import AutoFeed
    from blackbird.lifecycle import BlackBird
    from blackbird.models import Account
    import json, time, os

    # تنظیمات Paper mode
    cfg = LiveConfig.from_env()
    cfg.mode = "paper"
    cfg.symbol = "BTCUSDT"
    cfg.feed = "synthetic"  # synthetic for fast test without API
    cfg.ensure_dirs()

    # اتصال به فید
    feed = AutoFeed(mode=cfg.feed)
    print(f"📡 فید فعال: {feed.active}")

    # مقداردهی اولیه
    account = Account(equity=10_000.0, start_of_day_equity=10_000.0,
                      peak_equity=10_000.0)
    bird = BlackBird(account)

    # ساخت استراتژی ساده
    from blackbird.live.strategy import DonchianBreakout
    strategy = DonchianBreakout(ch=20, trend=200)

    # تولید کندل‌های sintetیک (100 روز)
    import random
    random.seed(42)
    candles = []
    price = 100000.0
    for i in range(500):  # 500 کندل
        # روند تصادفی
        drift = random.uniform(-0.001, 0.001)
        price = max(1.0, price * (1.0 + drift))
        o = price * (1.0 + random.uniform(-0.001, 0.001))
        c = price
        hi = max(o, c) * (1.0 + random.uniform(0.0, 0.002))
        lo = min(o, c) * (1.0 - random.uniform(0.0, 0.002))
        candles.append({"ts": time.time() + i, "open": o, "high": hi, "low": lo,
                        "close": c, "volume": random.uniform(10, 100)})

    # اجرای چرخه روی کندل‌های sintetیک
    for i, candle in enumerate(candles):
        # ساخت داده بازار
        data = type("M", (), {})()
        data.symbol = cfg.symbol
        data.price = candle["close"]
        data.vwap = candle["close"]
        data.trend = "up" if candle["close"] > candle["open"] else "down"
        data.timestamp = candle["ts"]

        # اجرای چرخه
        result = bird.run_cycle(data)

        # ثبت نتیجه یادگیری
        if result.proposal:
            from blackbird.evolution.learner import Outcome
            researcher_obs = bird.learner.observe(
                Outcome(scout=result.proposal.scout, correct=result.decision.approved))

    # گزارش نهایی
    print("\n=== گزارش Paper Mode (synthetic, 500 کندل) ===")
    print(f"fair equity: {bird.account.equity:.2f}")
    print(f"peak equity: {bird.account.peak_equity:.2f}")
    print(f"total loss pct: {(bird.account.peak_equity - bird.account.equity) / bird.account.peak_equity * 100:.2f}%")
    print(f"journal entries: {len(bird.journal.entries)}")
    print(f"biases: {bird.biases()}")

    # ذخیره گزارش در پوشه reports
    report = {
        "symbol": cfg.symbol,
        "candles_analyzed": len(candles),
        "final_equity": bird.account.equity,
        "peak_equity": bird.account.peak_equity,
        "mode": "paper_synthetic",
        "timestamp": time.time(),
    }
    report_path = os.path.join("reports", "paper_report.json")
    os.makedirs("reports", exist_ok=True)
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(f"💾 گزارش ذخیره شد: {report_path}")

    if report["final_equity"] >= 10_000:
        print("✅ نتیجه: سودآوری مثبت")
    else:
        print("⚠️ نتیجه: بازبینی استراتژی")


if __name__ == "__main__":
    main()