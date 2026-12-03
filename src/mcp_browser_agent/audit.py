"""Tamper-evident (hash-chained) JSONL audit log with secret redaction."""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

_SECRET_KEY = re.compile(r"pass|pwd|token|secret|cookie|authorization|auth|credential|cvv|card|otp|session|api[_-]?key", re.I)
_SECRET_QS = re.compile(r"token|key|pass|secret|code|session|auth|sig|jwt|otp", re.I)
MAX_STR = 300


def redact_url(url: str) -> str:
    try:
        p = urlsplit(url)
        if not p.query and not p.username:
            return url
        q = [(k, "***" if _SECRET_QS.search(k) else v) for k, v in parse_qsl(p.query, keep_blank_values=True)]
        host = p.hostname or ""
        if p.port:
            host += f":{p.port}"
        return urlunsplit((p.scheme, host, p.path, urlencode(q), ""))
    except ValueError:
        return "<unparseable-url>"


def redact(obj: Any, key: str = "") -> Any:
    if _SECRET_KEY.search(key) and obj not in (None, "", False):
        return "***"
    if isinstance(obj, dict):
        return {str(k): redact(v, str(k)) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact(v, key) for v in list(obj)[:50]]
    if isinstance(obj, str):
        if obj.startswith(("http://", "https://")):
            obj = redact_url(obj)
        return obj if len(obj) <= MAX_STR else obj[:MAX_STR] + f"…[+{len(obj) - MAX_STR} chars]"
    if isinstance(obj, bytes):
        return f"<{len(obj)} bytes>"
    return obj


class AuditLog:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._seq, self._prev = 0, "0" * 64
        if self.path.exists():
            self._resume()
        else:
            self.path.touch(mode=0o600)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def _resume(self) -> None:
        last = None
        with self.path.open("rb") as fh:
            for line in fh:
                if line.strip():
                    last = line
        if last:
            try:
                rec = json.loads(last)
                self._seq, self._prev = rec["seq"], rec["hash"]
            except (ValueError, KeyError):
                pass

    def write(self, event: str, **fields: Any) -> dict[str, Any]:
        with self._lock:
            self._seq += 1
            rec = {"seq": self._seq, "ts": round(time.time(), 3), "event": event, **redact(fields), "prev": self._prev}
            body = json.dumps(rec, sort_keys=True, separators=(",", ":"), default=str)
            rec["hash"] = hashlib.sha256(body.encode()).hexdigest()
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, sort_keys=True, separators=(",", ":"), default=str) + "\n")
            self._prev = rec["hash"]
            return rec

    def tail(self, n: int = 100) -> list[dict[str, Any]]:
        try:
            lines = self.path.read_text("utf-8").splitlines()[-n:]
        except OSError:
            return []
        out = []
        for ln in lines:
            try:
                out.append(json.loads(ln))
            except ValueError:
                pass
        return out


def verify(path: str | Path) -> tuple[bool, str]:
    prev = "0" * 64
    n = 0
    for i, line in enumerate(Path(path).read_text("utf-8").splitlines(), 1):
        if not line.strip():
            continue
        rec = json.loads(line)
        h = rec.pop("hash", None)
        if rec.get("prev") != prev:
            return False, f"chain broken at line {i}"
        body = json.dumps(rec, sort_keys=True, separators=(",", ":"), default=str)
        if hashlib.sha256(body.encode()).hexdigest() != h:
            return False, f"entry modified at line {i}"
        prev, n = h, n + 1
    return True, f"{n} entries verified"
