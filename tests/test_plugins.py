import textwrap

from mcp_browser_agent.config import Settings
from mcp_browser_agent.runtime import Runtime

PLUGIN = textwrap.dedent('''
    from mcp_browser_agent.plugins import tool

    @tool(group="x", scope="demo.read", security="harmless demo", core=True, risk="low")
    async def hello(ctx, name: str = "world") -> str:
        """Say hello."""
        return f"hello {name}"
''')


def mk(home):
    return Runtime(Settings(home=home))


def test_new_plugin_is_quarantined_until_hash_approved(home):
    rt = mk(home)
    p = rt.settings.plugins_dir
    from pathlib import Path
    f = Path(p) / "hello.py"
    f.write_text(PLUGIN)
    assert rt.registry.scan_plugins()
    assert "hello.py" in rt.registry.pending_plugins and "hello" not in rt.registry.specs
    rt.registry.approve_plugin("hello.py")
    spec = rt.registry.specs["hello"]
    assert spec.core is False and spec.source == "plugin:hello.py"      # plugins can never self-declare core
    assert rt.registry.is_enabled(spec)                                  # approved => its group enabled
    # modifying the file re-quarantines it and removes its tools
    f.write_text(PLUGIN + "\n# tampered\n")
    rt.registry.scan_plugins()
    assert "hello" not in rt.registry.specs and "hello.py" in rt.registry.pending_plugins
    # deleting works too
    rt.registry.revoke_plugin("hello.py")
    f.unlink()
    rt.registry.scan_plugins()
    assert not rt.registry.pending_plugins and not rt.registry.loaded_plugins


def test_broken_plugin_does_not_crash(home):
    from pathlib import Path
    rt = mk(home)
    f = Path(rt.settings.plugins_dir) / "bad.py"
    f.write_text("raise RuntimeError('boom')")
    rt.registry.scan_plugins()
    rt.registry.approve_plugin("bad.py") if "bad.py" in rt.registry.pending_plugins else None
    assert "bad.py" in rt.registry.plugin_errors


def test_noncore_tools_default_enabled(home):
    rt = mk(home)
    reg = rt.registry
    extra = [s for s in reg.specs.values() if not s.core]
    assert len(extra) > 50 and all(reg.is_enabled(s) for s in extra)
    # an explicit opt-out still wins
    reg.disable(extra[0].name)
    assert not reg.is_enabled(extra[0])
    assert all(s.security and s.scope and s.risk for s in reg.specs.values())   # 9b: every tool documented
    names = {s.name for s in reg.specs.values()}
    assert not names & {"shell", "run_command", "exec", "bash"}                  # no shell tool, ever


def test_enable_by_group_and_config(home, tmp_path):
    rt = Runtime(Settings(home=home, enabled_tools=["cookies"]))
    # default: everything is on
    assert rt.registry.is_enabled(rt.registry.specs["list_cookies"])
    assert rt.registry.is_enabled(rt.registry.specs["storage_get"])
    rt.registry.disable("storage")
    assert not rt.registry.is_enabled(rt.registry.specs["storage_get"])
    rt.registry.enable("storage")
    assert rt.registry.is_enabled(rt.registry.specs["storage_get"])
    # opt-out default restores the old allow-list behaviour
    off = Runtime(Settings(home=str(tmp_path / "off"), tools_default_on=False, enabled_tools=["cookies"]))
    assert off.registry.is_enabled(off.registry.specs["list_cookies"])
    assert not off.registry.is_enabled(off.registry.specs["storage_get"])
