"""`mcp-browser-agent update`: revision comparison, confirmation and installer hand-off."""
from __future__ import annotations

import argparse
import io
import json
import urllib.error
from pathlib import Path

import pytest

from mcp_browser_agent import update

OLD = "a" * 40
NEW = "b" * 40


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _args(**kw):
    base = {"check": False, "yes": False}
    base.update(kw)
    return argparse.Namespace(**base)


def _no_install(*_a, **_k):  # pragma: no cover - only trips when a test is wrong
    raise AssertionError("the installer must not run here")


def test_remote_rev_uses_the_api_sha(monkeypatch):
    seen = {}

    def fake_urlopen(req, timeout):
        seen["url"] = req.full_url
        return _Resp(json.dumps({"sha": NEW}).encode())

    monkeypatch.setattr(update.urllib.request, "urlopen", fake_urlopen)
    assert update.remote_rev("owner/repo", "main") == NEW
    assert seen["url"] == "https://api.github.com/repos/owner/repo/commits/main"


def test_remote_rev_explains_rate_limits(monkeypatch):
    def boom(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 403, "rate limited", {}, None)

    monkeypatch.setattr(update.urllib.request, "urlopen", boom)
    with pytest.raises(update.UpdateError, match="rate limit"):
        update.remote_rev()


def test_update_reports_up_to_date(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(update, "install_root", lambda: tmp_path)
    monkeypatch.setattr(update, "local_rev", lambda root=None: OLD)
    monkeypatch.setattr(update, "remote_rev", lambda repo=None, branch=None: OLD)
    monkeypatch.setattr(update, "run_installer", _no_install)
    assert update.cmd_update(_args()) == 0
    out = capsys.readouterr().out
    assert "No update available" in out
    assert OLD[:10] in out


def test_update_check_reports_available_without_installing(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(update, "install_root", lambda: tmp_path)
    monkeypatch.setattr(update, "local_rev", lambda root=None: OLD)
    monkeypatch.setattr(update, "remote_rev", lambda repo=None, branch=None: NEW)
    monkeypatch.setattr(update, "run_installer", _no_install)
    assert update.cmd_update(_args(check=True)) == update.RC_AVAILABLE
    out = capsys.readouterr().out
    assert f"{OLD[:10]} -> {NEW[:10]}" in out


def test_update_yes_installs_and_records_the_new_revision(tmp_path, monkeypatch, capsys):
    calls = []
    source = tmp_path / "source"
    source.mkdir()
    monkeypatch.setattr(update, "install_root", lambda: tmp_path)
    monkeypatch.setattr(update, "local_rev", lambda root=None: OLD)
    monkeypatch.setattr(update, "remote_rev", lambda repo=None, branch=None: NEW)
    monkeypatch.setattr(update, "_download_source", lambda dest: source)
    monkeypatch.setattr(update, "run_installer", lambda src, root: calls.append((src, root)))
    assert update.cmd_update(_args(yes=True)) == 0
    assert calls == [(source, tmp_path)]
    assert (tmp_path / ".mba-rev").read_text("utf-8").strip() == NEW
    assert "Updated" in capsys.readouterr().out


def test_update_does_not_install_without_confirmation(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(update, "install_root", lambda: tmp_path)
    monkeypatch.setattr(update, "local_rev", lambda root=None: OLD)
    monkeypatch.setattr(update, "remote_rev", lambda repo=None, branch=None: NEW)
    monkeypatch.setattr(update, "run_installer", _no_install)
    monkeypatch.setattr(update, "_ask", lambda: False)
    monkeypatch.setattr(update, "_tty", lambda: False)
    assert update.cmd_update(_args()) == update.RC_AVAILABLE
    assert "re-run with --yes" in capsys.readouterr().out


def test_update_declined_interactively_is_not_an_error(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(update, "install_root", lambda: tmp_path)
    monkeypatch.setattr(update, "local_rev", lambda root=None: OLD)
    monkeypatch.setattr(update, "remote_rev", lambda repo=None, branch=None: NEW)
    monkeypatch.setattr(update, "run_installer", _no_install)
    monkeypatch.setattr(update, "_ask", lambda: False)
    monkeypatch.setattr(update, "_tty", lambda: True)
    assert update.cmd_update(_args()) == 0
    assert "Cancelled" in capsys.readouterr().out


def test_local_rev_prefers_a_valid_stamp(tmp_path):
    (tmp_path / ".mba-rev").write_text(NEW + "\n", "utf-8")
    assert update.local_rev(tmp_path) == NEW
    (tmp_path / ".mba-rev").write_text("not-a-revision", "utf-8")
    assert update.local_rev(tmp_path) is None


def test_update_failure_keeps_the_old_install(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(update, "install_root", lambda: tmp_path)
    monkeypatch.setattr(update, "local_rev", lambda root=None: OLD)
    monkeypatch.setattr(update, "remote_rev", lambda repo=None, branch=None: NEW)
    monkeypatch.setattr(update, "_download_source", lambda dest: (_ for _ in ()).throw(update.UpdateError("network down")))

    def fail(src, root):
        raise update.UpdateError("installer exited with status 1")

    monkeypatch.setattr(update, "run_installer", fail)
    assert update.cmd_update(_args(yes=True)) == 1
    assert "network down" in capsys.readouterr().out
    assert not (tmp_path / ".mba-rev").exists()
