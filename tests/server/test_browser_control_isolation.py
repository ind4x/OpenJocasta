"""Regression tests for Issue #30: desktop_control decoupling and opt-outs."""

from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import jocasta.server

pytest.importorskip("fastapi")
pytest.importorskip("httpx")


def test_browser_devtools_preserves_open_tabs_on_relaunch(monkeypatch) -> None:
    """Desktop control off: DevTools via Playwright, tabs restored, no OS input."""
    from jocasta.server import browser_control

    monkeypatch.setattr(browser_control, "_last_f12", 0.0)
    monkeypatch.setenv("JOCASTA_DISABLE_DESKTOP_CONTROL", "1")
    monkeypatch.setitem(sys.modules, "jocasta.server.desktop_control", None)
    monkeypatch.delattr(jocasta.server, "desktop_control", raising=False)

    old_tab_1 = SimpleNamespace(url="https://example.com/1", is_closed=lambda: False)
    old_tab_2 = SimpleNamespace(url="https://example.com/2", is_closed=lambda: False)
    closed_tab = SimpleNamespace(url="https://closed.invalid", is_closed=lambda: True)

    new_tab_1 = MagicMock()
    new_tab_2 = MagicMock()
    old_ctx = SimpleNamespace(pages=[closed_tab, old_tab_1, old_tab_2])
    new_ctx = SimpleNamespace(new_page=MagicMock(return_value=new_tab_2))

    fake_worker = SimpleNamespace(
        _ctx=old_ctx,
        _active=old_tab_1,
        _devtools=False,
    )

    def fake_page(devtools: bool = False):
        assert devtools is True
        fake_worker._ctx = new_ctx
        fake_worker._devtools = True
        return new_tab_1

    fake_worker._page = MagicMock(side_effect=fake_page)

    class _FakeHandle:
        def call(self, fn, timeout=60):
            return fn(fake_worker)

    monkeypatch.setattr(browser_control, "_w", lambda: _FakeHandle())

    result = browser_control.run("browser_devtools", {}, "open devtools")
    assert "Developer tools are open" in result
    fake_worker._page.assert_called_once_with(devtools=True)
    new_tab_1.goto.assert_called_once_with(
        "https://example.com/1", wait_until="domcontentloaded", timeout=30000
    )
    new_ctx.new_page.assert_called_once_with()
    new_tab_2.goto.assert_called_once_with(
        "https://example.com/2", wait_until="domcontentloaded", timeout=30000
    )
    assert fake_worker._active is new_tab_1
    new_tab_1.bring_to_front.assert_called_once_with()


def test_browser_devtools_does_not_reload_when_already_enabled(monkeypatch) -> None:
    """When DevTools mode is already active, browser_devtools avoids reloading tabs."""
    from jocasta.server import browser_control

    monkeypatch.setattr(browser_control, "_last_f12", 0.0)
    monkeypatch.setenv("JOCASTA_DISABLE_DESKTOP_CONTROL", "1")
    monkeypatch.setitem(sys.modules, "jocasta.server.desktop_control", None)
    monkeypatch.delattr(jocasta.server, "desktop_control", raising=False)

    active_page = MagicMock()
    active_page.url = "https://example.com/live"
    active_page.is_closed.return_value = False
    ctx = SimpleNamespace(pages=[active_page], new_page=MagicMock())
    fake_worker = SimpleNamespace(
        _ctx=ctx,
        _active=active_page,
        _devtools=True,
        _page=MagicMock(return_value=active_page),
    )

    class _FakeHandle:
        def call(self, fn, timeout=60):
            return fn(fake_worker)

    monkeypatch.setattr(browser_control, "_w", lambda: _FakeHandle())

    result = browser_control.run("browser_devtools", {}, "open devtools")
    assert "Developer tools are open" in result
    active_page.goto.assert_not_called()
    ctx.new_page.assert_not_called()
    active_page.bring_to_front.assert_called_once_with()


def test_browser_key_f12_routes_without_desktop_control(monkeypatch) -> None:
    """browser_key(f12) delegates to Playwright browser_devtools without OS input."""
    from jocasta.server import browser_control

    monkeypatch.setattr(browser_control, "_last_f12", 0.0)
    monkeypatch.setenv("JOCASTA_DISABLE_DESKTOP_CONTROL", "1")
    monkeypatch.setitem(sys.modules, "jocasta.server.desktop_control", None)
    monkeypatch.delattr(jocasta.server, "desktop_control", raising=False)

    fake_page = MagicMock()
    fake_page.url = "about:blank"
    fake_worker = SimpleNamespace(
        _ctx=None,
        _devtools=False,
        _page=MagicMock(return_value=fake_page),
    )

    class _FakeHandle:
        def call(self, fn, timeout=60):
            return fn(fake_worker)

    monkeypatch.setattr(browser_control, "_w", lambda: _FakeHandle())

    result = browser_control.run("browser_key", {"key": "f12"}, "press f12")
    assert "Developer tools are open" in result
    fake_worker._page.assert_called_once_with(devtools=True)


def test_jocasta_brain_can_disable_desktop_control_and_bugbounty(monkeypatch) -> None:
    """Env flags de-wire desktop_control and bugbounty."""
    from jocasta.server import jocasta_brain

    assert not hasattr(jocasta_brain, "_GUARD")

    monkeypatch.setenv("JOCASTA_DISABLE_DESKTOP_CONTROL", "1")
    monkeypatch.setenv("JOCASTA_DISABLE_BUGBOUNTY", "1")
    monkeypatch.setitem(sys.modules, "jocasta.server.desktop_control", None)
    monkeypatch.delattr(jocasta.server, "desktop_control", raising=False)
    monkeypatch.setitem(sys.modules, "jocasta.server.bugbounty", None)

    modules = jocasta_brain._modules()
    module_names = {m.__name__ for m in modules}
    assert "jocasta.server.desktop_control" not in module_names
    assert "jocasta.server.bugbounty" not in module_names

    tool_names = {t["function"]["name"] for t in jocasta_brain._tools()}
    assert "desktop_click" not in tool_names
    assert "desktop_elements" not in tool_names
    assert "bugbounty_scope" not in tool_names
    assert "bugbounty_recon" not in tool_names

    guard = jocasta_brain._guard_prompt()
    assert "desktop_click" not in guard
    assert "bugbounty_scope" not in guard

    # Even if a pending approval draft targeted desktop_control, _approved refuses it.
    denied = jocasta_brain._approved(
        "conv-1",
        {
            "kind": "pc",
            "mod": "jocasta.server.desktop_control",
            "action": "desktop_click",
            "args": {"name": "OK"},
            "say": "Click OK?",
        },
        "yes",
    )
    assert denied == "That action is disabled."


def test_jocasta_bugbounty_route_respects_disable_flag(monkeypatch) -> None:
    """GET /v1/jocasta/bugbounty returns disabled state when opted out."""
    from jocasta.server import jocasta_brain

    monkeypatch.setenv("JOCASTA_DISABLE_BUGBOUNTY", "1")
    monkeypatch.setitem(sys.modules, "jocasta.server.bugbounty", None)
    fake_request = SimpleNamespace(
        headers={"host": "127.0.0.1:8000", "origin": "http://localhost:5173"}
    )
    payload = jocasta_brain.jocasta_bugbounty(fake_request)
    assert payload == {"active": None, "disabled": True}


def test_jocasta_brain_default_wiring_includes_optional_modules(monkeypatch) -> None:
    """Default configuration retains desktop_control and bugbounty."""
    from jocasta.server import jocasta_brain

    monkeypatch.delenv("JOCASTA_DISABLE_DESKTOP_CONTROL", raising=False)
    monkeypatch.delenv("JOCASTA_DISABLE_BUGBOUNTY", raising=False)
    monkeypatch.setattr(sys, "platform", "win32")  # desktop control is Windows-only

    fake_desktop = SimpleNamespace(
        __name__="jocasta.server.desktop_control",
        TOOLS=[{"type": "function", "function": {"name": "desktop_click"}}],
        NAMES={"desktop_click"},
    )
    monkeypatch.setitem(sys.modules, "jocasta.server.desktop_control", fake_desktop)
    # `from jocasta.server import desktop_control` reads the package attribute
    # first, so a real module imported by an earlier test must be masked too.
    monkeypatch.setattr(jocasta.server, "desktop_control", fake_desktop, raising=False)

    module_names = {m.__name__ for m in jocasta_brain._modules()}
    assert "jocasta.server.desktop_control" in module_names
    assert "jocasta.server.bugbounty" in module_names
    assert "desktop_click" in jocasta_brain._guard_prompt()
    assert "bugbounty_scope" in jocasta_brain._guard_prompt()


def test_browser_devtools_presses_real_f12_when_desktop_control_on(monkeypatch) -> None:
    """Default: a real F12 in the Jocasta Edge (keeps the page), no relaunch."""
    from jocasta.server import browser_control

    monkeypatch.setattr(browser_control, "_last_f12", 0.0)
    monkeypatch.delenv("JOCASTA_DISABLE_DESKTOP_CONTROL", raising=False)
    monkeypatch.setattr(sys, "platform", "win32")  # desktop control is Windows-only
    pressed: list[str] = []
    fake_desktop = SimpleNamespace(focus=lambda hwnd: True, press=pressed.append)
    monkeypatch.setitem(sys.modules, "jocasta.server.desktop_control", fake_desktop)
    # `from jocasta.server import desktop_control` reads the package attribute
    # first, so a real module imported by an earlier test must be masked too.
    monkeypatch.setattr(jocasta.server, "desktop_control", fake_desktop, raising=False)
    monkeypatch.setattr(browser_control, "_jocasta_edge_hwnd", lambda: 42)
    monkeypatch.setattr(browser_control, "_confirm_f12_prompt", lambda: None)
    fake_worker = SimpleNamespace(_page=MagicMock())

    class _FakeHandle:
        def call(self, fn, timeout=60):
            return fn(fake_worker)

    monkeypatch.setattr(browser_control, "_w", lambda: _FakeHandle())

    result = browser_control.run("browser_devtools", {}, "open devtools")
    assert result.startswith("Pressed F12")
    assert pressed == ["f12"]
    fake_worker._page.assert_called_once_with()  # brought to front, not relaunched
