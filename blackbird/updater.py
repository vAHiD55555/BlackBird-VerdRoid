"""GitHub Updater — بررسی و اعمال آپدیت از مخزن GitHub (paper-only)."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .security.redact import redact_text


@dataclass
class UpdateResult:
    ok: bool
    message: str
    current_commit: str = ""
    latest_commit: str = ""
    changed_files: int = 0
    requires_restart: bool = False


class GitHubUpdater:
    """بررسی و آپدیت از GitHub (فقط fast-forward، بدون rebase/merge)."""

    def __init__(self, repo_path: Optional[Path] = None,
                 remote: str = "origin", branch: str = "main",
                 interval_sec: int = 3600) -> None:
        self.repo_path = Path(repo_path or Path(__file__).resolve().parents[2])
        self.remote = remote
        self.branch = branch
        self.interval_sec = interval_sec
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self.last_check: Optional[float] = None
        self.last_result: Optional[UpdateResult] = None
        self._lock = threading.Lock()

    def _run_git(self, *args: str, capture: bool = True) -> tuple[int, str, str]:
        """اجرای git در مسیر مخزن."""
        cmd = ["git", "-C", str(self.repo_path), *args]
        try:
            result = subprocess.run(
                cmd, capture_output=capture, text=True, timeout=30,
                encoding="utf-8", errors="replace"
            )
            return result.returncode, result.stdout.strip(), result.stderr.strip()
        except subprocess.TimeoutExpired:
            return -1, "", "timeout"
        except Exception as exc:
            return -1, "", str(exc)

    def check_update(self) -> UpdateResult:
        """بررسی وجود آپدیت جدید."""
        # fetch latest
        code, out, err = self._run_git("fetch", self.remote, self.branch)
        if code != 0:
            return UpdateResult(ok=False, message=f"git fetch failed: {redact_text(err)}")

        # current commit
        code, curr, _ = self._run_git("rev-parse", "HEAD")
        if code != 0:
            return UpdateResult(ok=False, message="cannot read current commit")

        # latest commit on remote/branch
        code, latest, _ = self._run_git("rev-parse", f"{self.remote}/{self.branch}")
        if code != 0:
            return UpdateResult(ok=False, message="cannot read remote commit")

        if curr == latest:
            return UpdateResult(
                ok=True, message="مخزن بروز است",
                current_commit=curr[:12], latest_commit=latest[:12]
            )

        # count changed files
        code, diff, _ = self._run_git("diff", "--name-only", f"HEAD..{self.remote}/{self.branch}")
        changed = len([l for l in diff.splitlines() if l.strip()]) if code == 0 else 0

        # check if any critical files changed (require restart)
        critical = any(p.startswith(("blackbird/", "dashboard/", "constitution/", "tests/")) for p in diff.splitlines() if p.strip())

        return UpdateResult(
            ok=True, message=f"آپدیت موجود: {changed} فایل",
            current_commit=curr[:12], latest_commit=latest[:12],
            changed_files=changed, requires_restart=critical
        )

    def apply_update(self) -> UpdateResult:
        """اعمال آپدیت (fast-forward فقط)."""
        # verify clean working tree
        code, status, _ = self._run_git("status", "--porcelain")
        if code != 0 or status.strip():
            return UpdateResult(ok=False, message="working tree not clean — commit or stash first")

        # fast-forward merge
        code, out, err = self._run_git("merge", "--ff-only", f"{self.remote}/{self.branch}")
        if code != 0:
            return UpdateResult(ok=False, message=f"fast-forward failed: {redact_text(err)}")

        # recount
        code, curr, _ = self._run_git("rev-parse", "HEAD")
        code2, diff, _ = self._run_git("diff", "--name-only", "HEAD@{1}..HEAD")
        changed = len([l for l in diff.splitlines() if l.strip()]) if code2 == 0 else 0
        critical = any(p.startswith(("blackbird/", "dashboard/", "constitution/")) for p in diff.splitlines() if p.strip())

        return UpdateResult(
            ok=True, message=f"آپدیت اعمال شد: {changed} فایل",
            current_commit=curr[:12], latest_commit=curr[:12],
            changed_files=changed, requires_restart=critical
        )

    def start_auto_check(self) -> None:
        """شروع بررسی دوره‌ای در پس‌زمینه."""
        if self._thread and self._thread.is_alive():
            return

        def loop():
            while not self._stop.is_set():
                try:
                    res = self.check_update()
                    with self._lock:
                        self.last_check = time.time()
                        self.last_result = res
                    if res.ok and res.current_commit != res.latest_commit:
                        # لاگ ساده — بدون راز
                        print(f"[updater] {res.message}", flush=True)
                except Exception as exc:
                    print(f"[updater] check error: {redact_text(exc)}", flush=True)
                self._stop.wait(self.interval_sec)

        self._thread = threading.Thread(target=loop, name="blackbird-updater", daemon=True)
        self._thread.start()

    def stop_auto_check(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "repo": str(self.repo_path),
                "remote": self.remote,
                "branch": self.branch,
                "interval_sec": self.interval_sec,
                "last_check": self.last_check,
                "last_result": self.last_result.__dict__ if self.last_result else None,
            }


UPDATER: Optional[GitHubUpdater] = None


def init_updater(repo_path: Optional[Path] = None,
                 remote: str = "origin", branch: str = "main",
                 interval_sec: int = 3600) -> GitHubUpdater:
    global UPDATER
    UPDATER = GitHubUpdater(repo_path, remote, branch, interval_sec)
    return UPDATER


def get_updater() -> Optional[GitHubUpdater]:
    return UPDATER
