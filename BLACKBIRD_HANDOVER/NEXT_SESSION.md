# Next Session — Start Here

Continue BlackBird from this handover. Do not restart discovery from scratch and do not claim completion unless verified.

First:
1. Read all documents in BLACKBIRD_HANDOVER.
2. Fetch latest repository HEAD and confirm branch/tree.
3. Check whether prior conversation uploads are available. If not, ask user to re-upload BlackBird.zip (required design assets) and archive-2026-12-14T000109Z.tar.gz (operational evidence). Fetch source directly from GitHub.
4. Compare current source with historical notes.
5. Create branch integration/live-paper-dashboard from current HEAD. Do not make speculative direct commits to master.
6. Run baseline tests before editing.

Non-negotiable:
- Paper-only; never enable live trading.
- Public read-only market data; no exchange keys/private account APIs.
- No synthetic fallback in operational paper mode.
- Stale/offline data blocks new paper entries.
- Preserve risk controls; diagnose before changing thresholds.
- Preserve stone background and supplied effects.
- Logo starts centered, shrinks/moves upper-left; brand text to its right.
- No deployment or production changes without explicit user authorization.
- Never invent tests, runtime verification or delivery timing.

Definition of done:
One integrated ZIP tied to a known commit SHA, with test report, release notes and checksum. State explicitly what was not verified, especially Wasmer network/runtime behavior.
