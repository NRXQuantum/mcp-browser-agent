"""Tool registry: decorator, built-in loader, hash-approved user plugins, hot reload."""
from __future__ import annotations

import hashlib
import importlib
import inspect
import pkgutil
import sys
import types
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .state import State

RISKS = ("low", "medium", "high", "critical")


@dataclass
class ToolSpec:
    name: str
    fn: Callable
    group: str
    risk: str
    scope: str
    security: str
    core: bool = False
    confirm: bool = False
    timeout: int = 60
    source: str = "builtin"
    description: str = ""
    secret_args: tuple = ()
    wait_human: bool = True      # False: callable while the user has paused/taken over (status-type tools)

    @property
    def signature(self) -> inspect.Signature:
        return inspect.signature(self.fn)

    def schema_params(self) -> list[dict[str, Any]]:
        out = []
        for p in list(self.signature.parameters.values())[1:]:
            ann = p.annotation
            out.append({"name": p.name, "type": getattr(ann, "__name__", str(ann)),
                        "required": p.default is inspect.Parameter.empty,
                        "default": None if p.default is inspect.Parameter.empty else p.default})
        return out


def tool(*, group: str, scope: str, security: str, risk: str = "low", core: bool = False,
         confirm: bool = False, name: str | None = None, timeout: int = 60, secret_args: tuple = (),
         wait_human: bool = True):
    """Declare a tool. `security` (a review note) and `scope` (a permission scope) are mandatory."""
    if risk not in RISKS:
        raise ValueError(f"risk must be one of {RISKS}")
    if not security.strip() or not scope.strip():
        raise ValueError("every tool needs a security-review note and a permission scope")

    def deco(fn: Callable) -> Callable:
        fn.__mba_tool__ = ToolSpec(name or fn.__name__, fn, group, risk, scope, security, core, confirm,
                                   timeout, "builtin", inspect.getdoc(fn) or "", tuple(secret_args), wait_human)
        return fn
    return deco


def _collect(ns: dict[str, Any]) -> list[ToolSpec]:
    return [v.__mba_tool__ for v in ns.values() if callable(v) and hasattr(v, "__mba_tool__")]


class Registry:
    def __init__(self, state: State, plugins_dir: str):
        self.state = state
        self.plugins_dir = Path(plugins_dir)
        self.specs: dict[str, ToolSpec] = {}
        self.pending_plugins: dict[str, str] = {}   # filename -> sha256 (not loaded: needs approval)
        self.loaded_plugins: dict[str, str] = {}    # filename -> sha256 currently loaded
        self.plugin_errors: dict[str, str] = {}
        self._cfg_enabled: set[str] = set()
        self.default_on = True          # built-in tools are available unless the user opts out

    def set_config_enabled(self, names: list[str]) -> None:
        self._cfg_enabled = set(names)

    def set_default_on(self, on: bool) -> None:
        self.default_on = bool(on)

    # -- loading -------------------------------------------------------------------------
    def load_builtin(self) -> None:
        from . import tools as pkg
        for m in pkgutil.iter_modules(pkg.__path__):
            mod = importlib.import_module(f"{pkg.__name__}.{m.name}")
            for s in _collect(vars(mod)):
                self._add(s)

    def _add(self, s: ToolSpec) -> None:
        if s.name in self.specs and self.specs[s.name].source != s.source:
            raise ValueError(f"tool name clash: {s.name}")
        self.specs[s.name] = s

    def scan_plugins(self) -> bool:
        """(Re)load approved plugin files; quarantine new/modified ones. Returns True if anything changed."""
        self.state.reload()
        changed = False
        seen = set()
        if self.plugins_dir.is_dir():
            for f in sorted(self.plugins_dir.glob("*.py")):
                seen.add(f.name)
                raw = f.read_bytes()                     # read ONCE: hash and exec the same bytes (no TOCTOU)
                digest = hashlib.sha256(raw).hexdigest()
                if self.loaded_plugins.get(f.name) == digest:
                    continue
                changed = True
                self._unload(f.name)
                if self.state.data["approved_plugins"].get(f.name) != digest:
                    self.pending_plugins[f.name] = digest
                    continue
                self.pending_plugins.pop(f.name, None)
                self._load_plugin(f, raw, digest)
        for gone in set(self.loaded_plugins) - seen:
            self._unload(gone)
            changed = True
        for gone in set(self.pending_plugins) - seen:
            self.pending_plugins.pop(gone, None)
        return changed

    def _unload(self, fname: str) -> None:
        self.loaded_plugins.pop(fname, None)
        for n in [n for n, s in self.specs.items() if s.source == f"plugin:{fname}"]:
            del self.specs[n]

    def _load_plugin(self, path: Path, raw: bytes, digest: str) -> None:
        try:
            mod = types.ModuleType(f"mba_plugin_{path.stem}")
            mod.__file__ = str(path)
            sys.modules[mod.__name__] = mod
            exec(compile(raw, str(path), "exec"), mod.__dict__)
            specs = _collect(mod.__dict__)
            for s in specs:
                if s.name in self.specs and self.specs[s.name].source != f"plugin:{path.name}":
                    raise ValueError(f"tool name clash: {s.name}")
            for s in specs:
                s.core, s.source = False, f"plugin:{path.name}"   # plugins can never be core
                s.group = f"plugin:{path.stem}"
                self.specs[s.name] = s
            self.loaded_plugins[path.name] = digest
            self.plugin_errors.pop(path.name, None)
        except Exception as e:  # a broken plugin must never take the server down
            self.plugin_errors[path.name] = f"{type(e).__name__}: {e}"

    # -- enablement ----------------------------------------------------------------------
    def is_enabled(self, s: ToolSpec) -> bool:
        if s.core:
            return True
        d = self.state.data
        # An explicit opt-out always wins (live view / config).
        if s.name in d["disabled_tools"] or s.group in d["disabled_groups"]:
            return False
        if s.source != "builtin":
            # Plugin code is opt-in only: a human must approve it and enable its group.
            return (s.name in d["enabled_tools"] or s.group in d["enabled_groups"]
                    or s.name in self._cfg_enabled or s.group in self._cfg_enabled)
        if self.default_on:
            return True
        return (s.name in d["enabled_tools"] or s.group in d["enabled_groups"]
                or s.name in self._cfg_enabled or s.group in self._cfg_enabled)

    def enabled_specs(self) -> list[ToolSpec]:
        return [s for s in self.specs.values() if self.is_enabled(s)]

    def enable(self, name: str) -> None:
        if name in self.specs:
            self.state.remove("disabled_tools", name)
            self.state.add("enabled_tools", name)
        elif any(s.group == name for s in self.specs.values()):
            self.state.remove("disabled_groups", name)
            self.state.add("enabled_groups", name)
        else:
            raise KeyError(name)

    def disable(self, name: str) -> None:
        if name in self.specs:
            self.state.add("disabled_tools", name)
        elif any(s.group == name for s in self.specs.values()):
            self.state.add("disabled_groups", name)
        for k in ("enabled_tools", "enabled_groups"):
            self.state.remove(k, name)
        self._cfg_enabled.discard(name)

    def groups(self) -> dict[str, list[str]]:
        g: dict[str, list[str]] = {}
        for s in self.specs.values():
            g.setdefault(s.group, []).append(s.name)
        return g

    def approve_plugin(self, fname: str) -> None:
        digest = self.pending_plugins.get(fname) or self.loaded_plugins.get(fname)
        if not digest:
            raise KeyError(fname)
        self.state.data["approved_plugins"][fname] = digest
        self.state.save()
        self.scan_plugins()
        for s in list(self.specs.values()):
            if s.source == f"plugin:{fname}":
                self.state.add("enabled_groups", s.group)
                break

    def revoke_plugin(self, fname: str) -> None:
        self.state.data["approved_plugins"].pop(fname, None)
        self.state.save()
        self.scan_plugins()
