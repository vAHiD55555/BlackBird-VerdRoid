"""Print per-roster advisor performance from advisor_decisions.jsonl.

Usage:
  python scripts/compare_models.py [path-to-jsonl]

If no path argument is given, uses BLACKBIRD_ADVISOR_DECISIONS,
BLACKBIRD_ADVISOR_DECISIONS_LOG, or $BLACKBIRD_VAR_DIR/advisor_decisions.jsonl.
Closed trades are joined by cycle_id from live_state.json when present.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from blackbird.advisor_roster import (  # noqa: E402
    format_table, resolve_decisions_path, summarize_decisions,
)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    path = resolve_decisions_path(args[0] if args else None)
    state_path = args[1] if len(args) > 1 else None
    rows = summarize_decisions(path, state_path=state_path)
    if not rows:
        print(f"no advisor decisions found at {path}")
        return 0
    print(format_table(rows))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
