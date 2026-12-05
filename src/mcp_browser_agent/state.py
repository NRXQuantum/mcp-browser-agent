"""Persistent user decisions (enabled tools, approved plugin hashes, domain lists).

Only the human (CLI / authenticated live view) writes this file; the agent has no tool that can.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

_DEFAULT: dict[str, Any] = {
    "enabled_tools": [], "enabled_groups": [],
    "disabled_tools": [], "disabled_groups": [],   # explicit opt-outs (built-in tools are ON by default)
    "approved_plugins": {},          # filename -> sha256
    "allow_domains": [], "deny_domains": [],
    "addons": {},                    # name -> {"installed_at": ts, "by": "live_view"|"cli"}
    "prefs": {},                     # human UI/behaviour toggles, e.g. {"human_verification": false}
}


class State:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._mtime = 0.0
        self.data: dict[str, Any] = json.loads(json.dumps(_DEFAULT))
        self.reload(force=True)

    def reload(self, force: bool = False) -> bool:
        with self._lock:
            try:
                m = self.path.stat().st_mtime
            except FileNotFoundError:
                return False
            if not force and m == self._mtime:
                return False
            try:
                loaded = json.loads(self.path.read_text("utf-8"))
            except (OSError, ValueError):
                return False  # fail safe: keep the last good in-memory state
            for k, v in _DEFAULT.items():
                self.data[k] = loaded.get(k, json.loads(json.dumps(v)))
            self._mtime = m
            return True

    def save(self) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".state-")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self.data, fh, indent=2, sort_keys=True)
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, self.path)
            self._mtime = self.path.stat().st_mtime

    def add(self, key: str, value: str) -> None:
        with self._lock:
            if value not in self.data[key]:
                self.data[key].append(value)
            self.save()

    def remove(self, key: str, value: str) -> None:
        with self._lock:
            if value in self.data[key]:
                self.data[key].remove(value)
            self.save()
