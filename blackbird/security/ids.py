"""IntrusionDetector — تشخیص نفوذ، نرخ‌محدودی و قرنطینه."""

from __future__ import annotations

import re
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field


@dataclass
class SecurityEvent:
    ts: float
    ip: str
    kind: str          # sqlmap / xss / traversal / brute / rate / noise
    detail: str
    severity: str = "medium"   # low / medium / high

    def to_dict(self) -> dict:
        return {"ts": self.ts, "ip": self.ip, "kind": self.kind,
                "detail": self.detail, "severity": self.severity}


class IntrusionDetector:
    """الگوهای شناخته‌شدهٔ حمله + سقف نرخ درخواست + قرنطینهٔ موقت."""

    PATTERNS = {
        "sqlmap": re.compile(r"(union\s+select|sleep\(|benchmark\(|information_schema)", re.I),
        "xss": re.compile(r"(<script|javascript:|onerror=|%3cscript)", re.I),
        "traversal": re.compile(r"(\.\./|\.\.\\|/etc/passwd|%2e%2e)", re.I),
        "brute": re.compile(r"(/wp-login|/admin|\.env|phpmyadmin)", re.I),
    }

    def __init__(self, window: float = 60.0, max_requests: int = 100) -> None:
        self.window = window
        self.max_requests = max_requests
        self._hits: dict[str, deque] = defaultdict(deque)
        self._high_hits: dict[str, deque] = defaultdict(deque)
        self._quarantine: dict[str, float] = {}
        self.events: list[SecurityEvent] = []
        self.stats = {"inspected": 0, "blocked": 0, "quarantined": 0}

    def inspect(self, ip: str, path: str, user_agent: str = "",
                body: str = "") -> SecurityEvent | None:
        self.stats["inspected"] += 1
        if self.is_quarantined(ip):
            self.stats["blocked"] += 1
            return SecurityEvent(time.time(), ip, "blocked", "درخواست از IP قرنطینه‌شده", "high")

        ev = self._detect(ip, path, user_agent) or self._detect(ip, body or path, user_agent)
        if ev is None and not self._rate_limit(ip):
            ev = SecurityEvent(time.time(), ip, "rate",
                               f"تجاوز نرخ: بیش از {self.max_requests} در {self.window}ث", "medium")
        if ev is not None:
            self.events.append(ev)
            # قرنطینه فقط پس از تکرار: یک درخواست بد نباید کل IP سازمان را
            # (که ممکن است پشت NAT باشد) قفل کند — محافظت از self-DoS.
            if ev.severity == "high":
                now = time.time()
                dq = self._high_hits[ip]
                while dq and now - dq[0] > 60:
                    dq.popleft()
                dq.append(now)
                if len(dq) >= 3:
                    self.quarantine(ip, duration=120.0)
                    self._high_hits[ip].clear()
        return ev

    def _detect(self, ip: str, text: str, user_agent: str) -> SecurityEvent | None:
        for kind, pat in self.PATTERNS.items():
            if pat.search(text or ""):
                sev = "high" if kind in ("sqlmap", "traversal") else "medium"
                return SecurityEvent(time.time(), ip, kind, f"الگوی {kind} شناسایی شد", sev)
        if not user_agent:
            return SecurityEvent(time.time(), ip, "noise", "user-agent خالی", "low")
        return None

    def _rate_limit(self, ip: str) -> bool:
        now = time.time()
        dq = self._hits[ip]
        while dq and now - dq[0] > self.window:
            dq.popleft()
        dq.append(now)
        return len(dq) <= self.max_requests

    def quarantine(self, ip: str, duration: float = 300.0) -> None:
        self._quarantine[ip] = time.time() + duration
        self.stats["quarantined"] += 1

    def is_quarantined(self, ip: str) -> bool:
        until = self._quarantine.get(ip)
        if until and time.time() < until:
            return True
        if until:
            del self._quarantine[ip]
        return False

    def snapshot(self) -> dict:
        recent = [e.to_dict() for e in self.events[-20:]]
        return {
            "stats": dict(self.stats),
            "quarantined_ips": list(self._quarantine.keys()),
            "events": recent,
        }