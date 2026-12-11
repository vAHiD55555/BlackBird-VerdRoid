"""Log Backup / Export — صادرات امن لاگ‌ها برای بک‌آپ خارج سازمان (بدون راز)."""

from __future__ import annotations

import gzip
import json
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from .security.redact import redact_text, redact_obj


@dataclass
class LogBackupConfig:
    enabled: bool = True
    interval_sec: int = 3600          # هر ساعت
    max_entries_per_file: int = 5000
    compress: bool = True
    destination: str = "file"          # "file" | "webhook" (سازگاری آینده)
    output_dir: str = "var/log_backup"
    redact: bool = True                # همیشه محتوا محو شود
    # webhook settings (اختیاری)
    webhook_url: str = ""
    webhook_secret: str = ""


class LogBackup:
    """جمع‌آوری، محو کردن رازها و ذخیره/ارسال لاگ‌ها برای بک‌آپ خارج سازمان."""

    def __init__(self, cfg: Optional[LogBackupConfig] = None) -> None:
        self.cfg = cfg or LogBackupConfig()
        self._buffer: list[dict] = []
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self.stats = {"exported": 0, "files": 0, "errors": 0, "last_export": None}
        self._ensure_dir()

    def _ensure_dir(self) -> None:
        Path(self.cfg.output_dir).mkdir(parents=True, exist_ok=True)

    def add(self, level: str, message: str, extra: Optional[dict] = None,
            source: str = "app", timestamp: Optional[float] = None) -> None:
        """افزودن یک ورودی لاگ به بافر."""
        if not self.cfg.enabled:
            return
        entry = {
            "ts": timestamp or time.time(),
            "level": level,
            "source": source,
            "message": redact_text(message) if self.cfg.redact else message,
            "extra": redact_obj(extra) if (self.cfg.redact and extra) else (extra or {}),
        }
        with self._lock:
            self._buffer.append(entry)
            if len(self._buffer) >= self.cfg.max_entries_per_file:
                self._flush_locked()

    def _flush_locked(self) -> None:
        """نوشتن بافر به فایل (قفل گرفته شده است)."""
        if not self._buffer:
            return
        ts = time.time()
        date_str = time.strftime("%Y-%m-%d", time.localtime(ts))
        fname = f"blackbird-log-{date_str}-{int(ts)}.jsonl"
        if self.cfg.compress:
            fname += ".gz"
        path = Path(self.cfg.output_dir) / fname

        try:
            if self.cfg.compress:
                with gzip.open(path, "wt", encoding="utf-8") as f:
                    for entry in self._buffer:
                        f.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
            else:
                with path.open("w", encoding="utf-8") as f:
                    for entry in self._buffer:
                        f.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
            self.stats["exported"] += len(self._buffer)
            self.stats["files"] += 1
            self.stats["last_export"] = ts
            self._buffer.clear()
        except Exception as exc:
            self.stats["errors"] += 1
            # لاگ خطا را در stderr می‌نویسیم (محتوا محو شده)
            print(f"[log_backup] export error: {redact_text(exc)}", flush=True)

    def flush(self) -> None:
        with self._lock:
            self._flush_locked()

    def start_auto_flush(self) -> None:
        if self._thread and self._thread.is_alive():
            return

        def loop():
            while not self._stop.is_set():
                try:
                    self.flush()
                except Exception as exc:
                    print(f"[log_backup] flush error: {redact_text(exc)}", flush=True)
                self._stop.wait(self.cfg.interval_sec)

        self._thread = threading.Thread(target=loop, name="blackbird-log-backup", daemon=True)
        self._thread.start()

    def stop_auto_flush(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
        self.flush()

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "enabled": self.cfg.enabled,
                "interval_sec": self.cfg.interval_sec,
                "buffer_size": len(self._buffer),
                "stats": dict(self.stats),
                "output_dir": self.cfg.output_dir,
                "compress": self.cfg.compress,
                "redact": self.cfg.redact,
            }


LOG_BACKUP: Optional[LogBackup] = None


def init_log_backup(cfg: Optional[LogBackupConfig] = None) -> LogBackup:
    global LOG_BACKUP
    LOG_BACKUP = LogBackup(cfg)
    return LOG_BACKUP


def get_log_backup() -> Optional[LogBackup]:
    return LOG_BACKUP