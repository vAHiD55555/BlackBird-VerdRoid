"""CryptoShield — امضا، رمزنگاری و اثر انگشت پیام‌های سازمان."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time


class CryptoShield:
    """ابزار رمزنگاری سبک (بدون وابستگی خارجی) برای حفاظت یکپارچگی پیام‌ها."""

    def __init__(self, secret: str | None = None) -> None:
        self._secret = secret or os.environ.get("BLACKBIRD_SECRET", "blackbird-dev-secret")

    def _key(self) -> bytes:
        return self._secret.encode("utf-8")

    # ---------- امضا ----------
    def sign(self, payload: dict) -> str:
        raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        return hmac.new(self._key(), raw, hashlib.sha256).hexdigest()

    def verify(self, payload: dict, signature: str) -> bool:
        expected = self.sign(payload)
        return hmac.compare_digest(expected, signature or "")

    # ---------- رمزنگاری (XOR-cipher + base64) ----------
    def _stream(self, n: int) -> bytes:
        out = bytearray()
        block = hashlib.sha256(self._key()).digest()
        counter = 0
        while len(out) < n:
            out.extend(hashlib.sha256(block + counter.to_bytes(4, "big")).digest())
            counter += 1
        return bytes(out[:n])

    def encrypt(self, plaintext: str) -> str:
        data = plaintext.encode("utf-8")
        ks = self._stream(len(data))
        cipher = bytes(a ^ b for a, b in zip(data, ks))
        return base64.urlsafe_b64encode(cipher).decode("ascii")

    def decrypt(self, token: str) -> str:
        cipher = base64.urlsafe_b64decode(token.encode("ascii"))
        ks = self._stream(len(cipher))
        plain = bytes(a ^ b for a, b in zip(cipher, ks))
        return plain.decode("utf-8", errors="replace")

    # ---------- اثر انگشت ----------
    def hash(self, data: str) -> str:
        return hashlib.sha256(data.encode("utf-8")).hexdigest()

    def fingerprint(self, payload: dict) -> str:
        raw = json.dumps(payload, sort_keys=True, ensure_ascii=False)
        return self.hash(raw)[:16]