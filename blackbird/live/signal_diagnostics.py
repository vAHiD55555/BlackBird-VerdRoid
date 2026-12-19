"""Read-only aggregation of ConstitutionEngine signal rejection telemetry."""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter, defaultdict

from .config import LiveConfig
from .journal import DiskJournal


_REASON_LABELS = {
    "daily_trade_cap": "daily trade cap",
    "cooldown": "cooldown",
    "warmup": "insufficient candle history",
    "zero_equity_or_price": "invalid equity or price",
    "atr_too_small": "ATR below cost threshold",
    "edge_too_small": "EMA edge below cost threshold",
    "wrong_regime": "trend/regime confirmation failed",
    "no_signal": "no qualifying signal",
}


class SignalDiagnostics:
    """Summarize logged evaluations without changing strategy parameters."""

    def __init__(self, cfg: LiveConfig) -> None:
        self.cfg = cfg

    def inspect(self, hours: float = 48.0, now: float | None = None) -> dict:
        if hours <= 0 or hours > 24 * 90:
            raise ValueError("hours must be in (0, 2160]")
        now = float(now if now is not None else time.time())
        cutoff = now - float(hours) * 3600.0
        journal = DiskJournal(self.cfg, "alpha")
        records = []
        for entry in journal.journal.entries:
            if entry.kind != "signal_evaluation":
                continue
            payload = json.loads(entry.payload)
            ts = float(payload.get("ts") or 0.0)
            if cutoff <= ts <= now + 5.0:
                records.append(payload)

        reasons: Counter[str] = Counter()
        by_symbol: dict[str, dict] = defaultdict(
            lambda: {"evaluations": 0, "proposals": 0, "rejections": 0}
        )
        by_strategy: dict[str, dict] = defaultdict(
            lambda: {"evaluations": 0, "proposals": 0, "rejections": 0}
        )
        by_hour_utc: Counter[int] = Counter()
        proposals = 0

        for record in records:
            accepted = record.get("proposal_generated") is True
            proposals += int(accepted)
            symbol = str(record.get("symbol") or "UNKNOWN")
            strategy = str(record.get("strategy") or "UNKNOWN")
            by_symbol[symbol]["evaluations"] += 1
            by_strategy[strategy]["evaluations"] += 1
            by_symbol[symbol]["proposals"] += int(accepted)
            by_strategy[strategy]["proposals"] += int(accepted)
            by_symbol[symbol]["rejections"] += int(not accepted)
            by_strategy[strategy]["rejections"] += int(not accepted)
            ts = float(record.get("ts") or 0.0)
            by_hour_utc[time.gmtime(ts).tm_hour] += 1
            if not accepted:
                reason = str(record.get("dominant_rejection") or "no_signal")
                reasons[reason] += 1

        total = len(records)
        rejected = total - proposals
        top_reason = reasons.most_common(1)[0][0] if reasons else None
        return {
            "status": "OK" if total else "NO_DATA",
            "window_hours": float(hours),
            "evaluations": total,
            "proposals": proposals,
            "rejections": rejected,
            "hit_rate_pct": round(proposals / total * 100.0, 2) if total else None,
            "rejection_counts": dict(reasons.most_common()),
            "rejection_labels": {key: _REASON_LABELS.get(key, key) for key in reasons},
            "dominant_rejection": top_reason,
            "by_symbol": dict(by_symbol),
            "by_strategy": dict(by_strategy),
            "by_hour_utc": {str(k): v for k, v in sorted(by_hour_utc.items())},
            "as_of": now,
        }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Read-only BlackBird signal diagnostics")
    parser.add_argument("--hours", type=float, default=48.0)
    args = parser.parse_args(argv)
    cfg = LiveConfig.from_env()
    result = SignalDiagnostics(cfg).inspect(hours=args.hours)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("status") in ("OK", "NO_DATA") else 2


if __name__ == "__main__":
    raise SystemExit(main())
