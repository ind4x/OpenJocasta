"""Windows 10/11 compatibility tests, runnable on any OS.

Each test pretends to be on Windows (``sys.platform = "win32"``) with fake
``winreg``, ``ctypes.windll`` and ``subprocess`` stand-ins, then drives the
Windows branches of pc_control, assistant_tools, app_tracker, desktop_control
and jocasta_desktop. Nothing touches the real registry, desktop or processes.
"""

from __future__ import annotations

import contextlib
import ctypes
import ctypes.wintypes
import importlib.util
import os
import sys
import time
import types
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest

from jocasta import jocasta_desktop as ud
from jocasta.server import app_tracker, assistant_tools, pc_control

REPO = Path(__file__).resolve().parents[1]

# -- fakes -----------------------------------------------------------------------


class _Recorder:
    """Win32 DLL stand-in: records calls; ``returns`` maps names to values/callables."""

    def __init__(self, **returns):
        self.calls: list[tuple[str, tuple]] = []
        self._returns = returns

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)

        def fn(*args):
            self.calls.append((name, args))
            r = self._returns.get(name)
            return r(*args) if callable(r) else r

        return fn

    def named(self, name: str) -> list[tuple]:
        return [a for n, a in self.calls if n == name]


class _Key:
    def __init__(self, values: dict):
        self.values = values

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeWinreg(types.ModuleType):
    """Just enough of ``winreg`` for the Run / StartupApproved keys."""

    HKEY_CURRENT_USER = "HKCU"
    HKEY_LOCAL_MACHINE = "HKLM"
    REG_SZ = 1
    REG_BINARY = 3

    def __init__(self):
        super().__init__("winreg")
        self.store: dict[tuple[str, str], dict[str, tuple]] = {}

    def seed(self, hive: str, path: str, **values: tuple) -> None:
        self.store.setdefault((hive, path), {}).update(values)

    def OpenKey(self, hive, path):  # noqa: N802 - winreg API name
        if (hive, path) not in self.store:
            raise FileNotFoundError(path)
        return _Key(self.store[(hive, path)])

    def CreateKey(self, hive, path):  # noqa: N802
        return _Key(self.store.setdefault((hive, path), {}))

    def EnumValue(self, key, i):  # noqa: N802
        items = list(key.values.items())
        if i >= len(items):
            raise OSError("no more data")
        name, (value, kind) = items[i]
        return name, value, kind

    def QueryValueEx(self, key, name):  # noqa: N802
        if name not in key.values:
            raise FileNotFoundError(name)
        return key.values[name]

    def SetValueEx(self, key, name, _reserved, kind, value):  # noqa: N802
        key.values[name] = (value, kind)

    def DeleteValue(self, key, name):  # noqa: N802
        if name not in key.values:
            raise FileNotFoundError(name)
        del key.values[name]


class _SyncThread:
    """threading.Thread stand-in that runs its target inline on start()."""

    def __init__(self, target=None, daemon=None, name=None, args=()):
        self.target, self.name, self.args = target, name, args

    def start(self):
        self.target(*self.args)


def _proc(name: str, pid: int, username: str = "PC\\me", rss: int = 100 * 2**20):
    done: list[int] = []
    return SimpleNamespace(
        pid=pid,
        info={
            "name": name,
            "username": username,
            "memory_info": SimpleNamespace(rss=rss),
        },
        terminate=lambda: done.append(pid),
        terminated=done,
    )


@pytest.fixture
def win(monkeypatch):
    """Pretend to be Windows: sys.platform, a fake registry and a fake ctypes.windll."""
    monkeypatch.setattr(sys, "platform", "win32")
    reg = FakeWinreg()
    monkeypatch.setitem(sys.modules, "winreg", reg)
    windll = SimpleNamespace(
        user32=_Recorder(), kernel32=_Recorder(), shcore=_Recorder()
    )
    monkeypatch.setattr(ctypes, "windll", windll, raising=False)
    return SimpleNamespace(reg=reg, windll=windll)


# ==============================================================================
# Import safety
# ==============================================================================


@pytest.mark.parametrize(
    "rel",
    [
        "src/jocasta/jocasta_desktop.py",
        "src/jocasta/server/pc_control.py",
        "src/jocasta/server/assistant_tools.py",
        "src/jocasta/server/app_tracker.py",
        "src/jocasta/server/desktop_control.py",
    ],
)
def test_modules_import_on_windows_without_posix_only_modules(win, monkeypatch, rel):
    # fcntl/termios don't exist on Windows: a top-level import would crash there.
    monkeypatch.setitem(sys.modules, "fcntl", None)
    monkeypatch.setitem(sys.modules, "termios", None)
    name = "_wincompat_" + Path(rel).stem
    spec = importlib.util.spec_from_file_location(name, REPO / rel)
    mod = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, mod)
    spec.loader.exec_module(mod)

    if rel.endswith("desktop_control.py"):
        assert mod._WIN is True
        assert mod._user32 is win.windll.user32
        assert mod.w is ctypes.wintypes
    if rel.endswith("jocasta_desktop.py"):
        assert mod._WIN is True
        assert mod.HUD.endswith("/jocasta")
        assert mod.RUN_KEY == r"Software\Microsoft\Windows\CurrentVersion\Run"


# ==============================================================================
# pc_control.py
# ==============================================================================


def test_pc_open_app_uses_windows_allow_list(win, monkeypatch):
    started: list[str] = []
    monkeypatch.setattr(os, "startfile", started.append, raising=False)
    monkeypatch.setattr(pc_control, "_running", lambda key: None)

    assert pc_control.run("open_app", {"name": "the Calculator app"}, "open calc") == (
        "Opened the Calculator app."
    )
    assert (
        pc_control.run("open_app", {"name": "Settings"}, "open settings")
        == "Opened Settings."
    )
    assert started == ["calc", "ms-settings:"]


def test_pc_open_app_falls_back_to_start_menu_shortcuts(tmp_path, win, monkeypatch):
    menu = tmp_path / "pd" / r"Microsoft\Windows\Start Menu\Programs"
    menu.mkdir(parents=True)
    lnk = menu / "Spotify.lnk"
    lnk.write_bytes(b"")
    monkeypatch.setenv("ProgramData", str(tmp_path / "pd"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    started: list[str] = []
    monkeypatch.setattr(os, "startfile", started.append, raising=False)
    monkeypatch.setattr(pc_control, "_running", lambda key: None)

    assert (
        pc_control.run("open_app", {"name": "Spotify"}, "open spotify")
        == "Opened Spotify."
    )
    assert started == [str(lnk)]
    assert "Start Menu" in pc_control.run("open_app", {"name": "Nope"}, "open nope")


def test_pc_protected_processes_and_close_app_confirmation(win, monkeypatch):
    assert pc_control._is_protected("explorer")
    assert pc_control._is_protected("svchost")
    # Linux-only protections must not hide ordinary Windows apps
    assert not pc_control._is_protected("python3")

    chrome = _proc("chrome.exe", 10)
    explorer = _proc("explorer.exe", 11)
    monkeypatch.setattr(
        psutil, "process_iter", lambda attrs=None: iter([chrome, explorer])
    )

    prepared = pc_control.run("close_app", {"name": "chrome"}, "close chrome")
    assert prepared["action"] == "close_app"  # OWASP LLM06: never closes without a yes
    assert "Say yes" in prepared["confirm"]
    assert chrome.terminated == []

    monkeypatch.setattr(psutil, "wait_procs", lambda procs, timeout: ([], []))
    assert pc_control.execute("close_app", prepared["args"]) == "Closed chrome."
    assert chrome.terminated == [10]
    assert explorer.terminated == []


def test_pc_system_status_reports_c_drive(win, monkeypatch):
    roots: list[str] = []

    def disk_usage(root):
        roots.append(root)
        return SimpleNamespace(total=100 * 2**30, used=40 * 2**30, free=60 * 2**30)

    monkeypatch.setattr(pc_control.shutil, "disk_usage", disk_usage)
    monkeypatch.setattr(
        psutil,
        "virtual_memory",
        lambda: SimpleNamespace(percent=50.0, available=8 * 2**30),
    )
    monkeypatch.setattr(psutil, "cpu_percent", lambda interval=None: 12.0)
    monkeypatch.setattr(
        psutil, "process_iter", lambda attrs=None: iter([_proc("chrome.exe", 1)])
    )

    status = pc_control.run("system_status", {}, "")
    assert roots == ["C:\\"]
    assert status["disk_c_free_gb"] == 60.0
    assert status["disk_c_used_pct"] == 40
    assert status["top_apps_by_memory"][0]["app"] == "chrome"


def test_pc_clean_temp_uses_windows_temp_dir_and_confirms(tmp_path, win, monkeypatch):
    temp = tmp_path / "Temp"
    temp.mkdir()
    old, new = temp / "old.tmp", temp / "new.tmp"
    old.write_bytes(b"x" * 1024)
    new.write_bytes(b"y")
    two_days_ago = time.time() - 2 * 86400
    os.utime(old, (two_days_ago, two_days_ago))
    monkeypatch.setenv("TEMP", str(temp))

    prepared = pc_control.run("clean_temp_files", {}, "clean temp")
    assert prepared["action"] == "clean_temp"
    assert "1 temp files" in prepared["confirm"]
    assert old.exists()  # nothing deleted before the yes

    assert pc_control.execute("clean_temp", {}).startswith("Done. Deleted 1 temp files")
    assert not old.exists() and new.exists()


def test_pc_startup_apps_registry_read_and_toggle(win):
    run_key = r"Software\Microsoft\Windows\CurrentVersion\Run"
    win.reg.seed("HKCU", run_key, Discord=("discord.exe", 1))
    win.reg.seed("HKLM", run_key, SecurityHealth=("health.exe", 1))
    win.reg.seed("HKCU", pc_control._APPROVED, Discord=(b"\x03" + b"\x00" * 11, 3))

    assert pc_control.run("startup_apps", {}, "")["startup_apps"] == [
        {"name": "Discord", "enabled": False, "scope": "HKCU"},
        {"name": "SecurityHealth", "enabled": True, "scope": "HKLM"},
    ]

    prepared = pc_control.run(
        "set_startup_app", {"name": "discord", "enabled": True}, ""
    )
    assert prepared["action"] == "set_startup"
    assert "with Windows" in prepared["confirm"]
    assert "administrator" in pc_control.run(
        "set_startup_app", {"name": "securityhealth", "enabled": False}, ""
    )

    msg = pc_control.execute("set_startup", prepared["args"])
    assert msg == "Discord will now start with Windows."
    assert win.reg.store[("HKCU", pc_control._APPROVED)]["Discord"] == (
        b"\x02" + b"\x00" * 11,
        3,
    )


# ==============================================================================
# assistant_tools.py
# ==============================================================================


def test_assistant_lock_and_media_keys_use_user32(win):
    user32 = win.windll.user32
    assert assistant_tools.run("lock_pc", {}, "lock my pc") == "PC locked."
    assert user32.named("LockWorkStation") == [()]

    vk = assistant_tools._VK["volume_up"]
    assert (
        assistant_tools.run("media_control", {"action": "volume up"}, "")
        == "Volume up 10%."
    )
    assert user32.named("keybd_event") == [(vk, 0, 0, 0), (vk, 0, 2, 0)] * 5

    user32.calls.clear()
    assert (
        assistant_tools.run("media_control", {"action": "set_volume", "level": 40}, "")
        == "Volume set to about 40%."
    )
    assert len(user32.named("keybd_event")) == (50 + 20) * 2


def test_assistant_brightness_and_clipboard_use_powershell(win, monkeypatch):
    seen: list[list[str]] = []

    def fake_run(argv, **kwargs):
        seen.append(argv)
        return SimpleNamespace(returncode=0, stdout="copied text\n", stderr="")

    monkeypatch.setattr(assistant_tools.subprocess, "run", fake_run)

    assert (
        assistant_tools.run("set_brightness", {"level": 40}, "")
        == "Brightness set to 40%."
    )
    assert seen[-1][0] == "powershell" and "Brightness=40" in seen[-1][-1]

    out = assistant_tools.run("read_clipboard", {}, "what did I copy?")
    assert "copied text" in str(out)
    assert "Get-Clipboard" in seen[-1][-1]
    assert "Only read the clipboard" in assistant_tools.run(
        "read_clipboard", {}, "hello"
    )


@pytest.mark.parametrize(
    "action,argv",
    [
        ("restart", ["shutdown", "/r", "/t", "5"]),
        ("shut down", ["shutdown", "/s", "/t", "5"]),
        ("sleep", ["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"]),
    ],
)
def test_assistant_power_is_gated_then_uses_windows_commands(
    win, monkeypatch, action, argv
):
    prepared = assistant_tools.run("power", {"action": action}, action)
    assert prepared["action"] == "power" and "Say yes" in prepared["confirm"]

    launched: list[list[str]] = []
    monkeypatch.setattr(
        assistant_tools.subprocess, "Popen", lambda cmd, **kw: launched.append(cmd)
    )
    assistant_tools.execute("power", prepared["args"])
    assert launched == [argv]


def test_assistant_open_path_risky_files_and_notify(tmp_path, win, monkeypatch):
    opened: list[str] = []
    monkeypatch.setattr(os, "startfile", opened.append, raising=False)
    assistant_tools._open_path("C:\\Users\\me\\Documents\\report.pdf")
    assert opened == ["C:\\Users\\me\\Documents\\report.pdf"]

    assert assistant_tools._is_risky(Path("setup.exe"))
    assert assistant_tools._is_risky(Path("script.ps1"))
    note = tmp_path / "notes.txt"
    note.write_text("hi")
    note.chmod(0o755)  # an execute bit means nothing on Windows
    assert not assistant_tools._is_risky(note)
    assert assistant_tools._notify("hello") is False


# ==============================================================================
# app_tracker.py
# ==============================================================================


def _tracker_dlls(win, idle_ms: int, pid: int = 777) -> None:
    win.windll.user32 = _Recorder(
        GetLastInputInfo=1,
        GetForegroundWindow=4242,
        GetWindowThreadProcessId=lambda hwnd, ref: setattr(ref._obj, "value", pid),
    )
    win.windll.kernel32 = _Recorder(GetTickCount=idle_ms)


def test_app_tracker_foreground_app_on_windows(win, monkeypatch):
    names = {777: "chrome.exe", 778: "LockApp.exe"}

    def fake_process(pid):
        return SimpleNamespace(name=lambda: names[pid])

    monkeypatch.setattr(psutil, "Process", fake_process)

    _tracker_dlls(win, idle_ms=1000)
    assert app_tracker._foreground_app() == "Google Chrome"

    _tracker_dlls(win, idle_ms=(app_tracker.IDLE_LIMIT_S + 5) * 1000)
    assert app_tracker._foreground_app() is None  # idle

    _tracker_dlls(win, idle_ms=1000, pid=778)
    assert app_tracker._foreground_app() is None  # the lock screen is ignored


def test_app_tracker_starts_once_on_windows(win, monkeypatch):
    threads: list[_SyncThread] = []

    class _NoStart(_SyncThread):
        def start(self):
            threads.append(self)

    monkeypatch.setattr(app_tracker, "_started", False)
    monkeypatch.setattr(app_tracker, "threading", SimpleNamespace(Thread=_NoStart))
    app_tracker.start()
    app_tracker.start()
    assert [t.name for t in threads] == ["jocasta-app-tracker"]


# ==============================================================================
# desktop_control.py
# ==============================================================================


@pytest.fixture
def dc_win(win, monkeypatch):
    """desktop_control with fake user32/kernel32, imported here rather than at
    module level: `from jocasta.server import desktop_control` reads the package
    attribute first, so a lingering real module would defeat other tests that
    fake it through sys.modules. Teardown restores the previous import state."""
    import jocasta.server as srv

    had_attr = "desktop_control" in vars(srv)
    had_mod = "jocasta.server.desktop_control" in sys.modules
    import jocasta.server.desktop_control as dc

    user32 = _Recorder(GetForegroundWindow=99, IsIconic=0)
    kernel32 = _Recorder(GetCurrentProcessId=2, GetCurrentThreadId=1)
    monkeypatch.setattr(dc, "_WIN", True)
    monkeypatch.setattr(dc, "_user32", user32)
    monkeypatch.setattr(dc, "_kernel32", kernel32)
    monkeypatch.setattr(dc, "w", ctypes.wintypes)
    yield SimpleNamespace(mod=dc, user32=user32, kernel32=kernel32)
    if not had_attr:
        vars(srv).pop("desktop_control", None)
    if not had_mod:
        sys.modules.pop("jocasta.server.desktop_control", None)


def test_desktop_control_press_and_focus_on_windows(dc_win):
    dc = dc_win.mod
    dc.press("ctrl+shift+i")
    assert dc_win.user32.named("keybd_event") == [
        (0x11, 0, 0, 0),
        (0x10, 0, 0, 0),
        (ord("I"), 0, 0, 0),
        (ord("I"), 0, 2, 0),
        (0x10, 0, 2, 0),
        (0x11, 0, 2, 0),
    ]
    with pytest.raises(ValueError):
        dc.press("hyper+x")
    assert dc.focus(99) is True  # already in front


def test_desktop_control_risky_keys_need_confirmation_on_windows(dc_win, monkeypatch):
    dc = dc_win.mod
    fake_auto = types.ModuleType("uiautomation")
    fake_auto.UIAutomationInitializerInThread = contextlib.nullcontext
    monkeypatch.setitem(sys.modules, "uiautomation", fake_auto)

    prepared = dc.run("desktop_keys", {"keys": "Alt+F4", "app": "notepad"}, "")
    assert prepared["action"] == "keys" and "Say yes" in prepared["confirm"]

    pressed: list[str] = []
    monkeypatch.setattr(dc, "_window", lambda app: None)
    monkeypatch.setattr(dc, "press", pressed.append)
    assert dc.run("desktop_keys", {"keys": "ctrl+s"}, "") == "Pressed ctrl+s."
    assert pressed == ["ctrl+s"]


@pytest.mark.parametrize(
    "title,ours",
    [("OpenJocasta", True), ("Jocasta", True), ("Untitled - Notepad", False)],
)
def test_desktop_control_recognizes_renamed_hud_window(
    dc_win, monkeypatch, title, ours
):
    dc = dc_win.mod
    dc_win.user32._returns.update(
        GetWindowThreadProcessId=lambda hwnd, ref: setattr(ref._obj, "value", 5),
        GetWindowTextW=lambda hwnd, buf, n: setattr(buf, "value", title),
    )
    assert dc._ours(1234) is ours


# ==============================================================================
# jocasta_desktop.py
# ==============================================================================


def test_desktop_autostart_uses_registry_run_key(win, monkeypatch):
    monkeypatch.setattr(ud, "_WIN", True)
    assert ud.autostart_on() is False

    ud.set_autostart(True)
    value, kind = win.reg.store[("HKCU", ud.RUN_KEY)]["Jocasta"]
    assert kind == win.reg.REG_SZ
    assert value.endswith('pythonw.exe" -m jocasta.jocasta_desktop')
    assert ud.autostart_on() is True

    ud.set_autostart(False)
    assert "Jocasta" not in win.reg.store[("HKCU", ud.RUN_KEY)]
    assert ud.autostart_on() is False
    ud.set_autostart(False)  # already off: no error


def test_desktop_single_instance_uses_named_mutex(win, monkeypatch):
    monkeypatch.setitem(sys.modules, "fcntl", None)  # the Windows path never needs it
    monkeypatch.setattr(ud, "_WIN", True)
    monkeypatch.setattr(ud, "_INSTANCE", None)

    win.windll.kernel32 = _Recorder(CreateMutexW=1234, GetLastError=0)
    assert ud.single_instance() is True
    assert win.windll.kernel32.named("CreateMutexW") == [
        (None, False, "Local\\JocastaDesktop")
    ]

    win.windll.kernel32 = _Recorder(CreateMutexW=1235, GetLastError=183)
    assert ud.single_instance() is False  # ERROR_ALREADY_EXISTS


def test_desktop_windows_paths_and_environment(tmp_path, win, monkeypatch):
    monkeypatch.setattr(ud, "_WIN", True)
    assert ud._venv_exe("python") == ud.ROOT / ".venv" / "Scripts" / "python.exe"
    monkeypatch.setenv("APPDATA", str(tmp_path))
    assert ud._omniroute_cmd() == tmp_path / "npm" / "omniroute.cmd"

    keys = tmp_path / "cloud-keys.env"
    keys.write_text("JOCASTA_WIN_TEST=ok\n", encoding="utf-8")
    monkeypatch.setattr(ud, "KEYS", keys)
    for var in (
        "OMNIROUTE_SERVER_HOST",
        "JOCASTA_NUM_CTX",
        "JOCASTA_NUM_GPU",
        "UV_NO_SYNC",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.delenv("JOCASTA_WIN_TEST", raising=False)
    monkeypatch.setenv("PATH", r"C:\Windows\System32")
    ud.load_env()
    assert os.environ["PATH"].endswith(r"C:\Program Files\eSpeak NG")
    assert os.environ["JOCASTA_WIN_TEST"] == "ok"


def test_desktop_hud_window_matches_renamed_titles(win, monkeypatch):
    monkeypatch.setattr(ud, "_WIN", True)
    monkeypatch.setattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE, raising=False)
    windows = {
        10: ("Untitled - Notepad", "Notepad"),
        20: ("OpenJocasta", "Chrome_WidgetWin_1"),
    }

    def enum(proc, _lparam):
        for hwnd in windows:
            proc(hwnd, 0)

    win.windll.user32 = _Recorder(
        EnumWindows=enum,
        GetWindowTextW=lambda h, buf, n: setattr(buf, "value", windows[h][0]),
        GetClassNameW=lambda h, buf, n: setattr(buf, "value", windows[h][1]),
    )
    assert ud._hud_window() == 20


def test_desktop_open_hud_launches_edge_app_window(win, monkeypatch):
    edge = Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe")
    monkeypatch.setattr(ud, "_WIN", True)
    monkeypatch.setattr(ud, "EDGE", edge)
    monkeypatch.setattr(ud, "_hud_window", lambda: 0)
    monkeypatch.setattr(ud, "_is_hud", lambda port: port == 5173)
    monkeypatch.setattr(ud, "threading", SimpleNamespace(Thread=_SyncThread))
    monkeypatch.delenv("JOCASTA_HUD_PORT", raising=False)
    launched: list[tuple] = []
    monkeypatch.setattr(
        ud.subprocess, "Popen", lambda argv, **kw: launched.append((argv, kw))
    )

    ud.open_hud()
    assert launched == [
        (
            [
                str(edge),
                "--app=http://localhost:5173/jocasta?app=1",
                "--window-size=1280,820",
            ],
            {"creationflags": ud.NOWIN},
        )
    ]


def test_desktop_open_hud_raises_existing_window(win, monkeypatch):
    monkeypatch.setattr(ud, "_WIN", True)
    monkeypatch.setattr(ud, "_hud_window", lambda: 77)
    ud.open_hud()
    user32 = win.windll.user32
    assert user32.named("ShowWindow") == [(77, 9)]
    assert user32.named("SetForegroundWindow") == [(77,)]


def test_desktop_presence_route_uses_jocasta_api(win, monkeypatch):
    posted: list[str] = []
    monkeypatch.setattr(ud, "threading", SimpleNamespace(Thread=_SyncThread))
    monkeypatch.setattr(ud.httpx, "post", lambda url, **kw: posted.append(url))
    ud.report_state("listening")
    assert posted == [f"{ud.API}/v1/jocasta/presence"]
    assert ud.wake_words("")[1] == "Jocasta"


# ==============================================================================
# Windows launcher and deployment scripts
# ==============================================================================


def test_windows_launcher_and_deploy_scripts_use_jocasta():
    launcher = REPO / "Start Jocasta.cmd"
    raw = launcher.read_bytes()
    assert b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b"")  # CRLF only
    text = raw.decode("ascii")
    assert r".venv\Scripts\python.exe" in text
    assert "-m jocasta.cli serve" in text
    assert "/jocasta" in text
    assert not (REPO / "Start Ultron.cmd").exists()

    deploy = REPO / "deploy" / "windows"
    assert (deploy / "jocasta-service.ps1").is_file()
    assert not (deploy / "ultron-service.ps1").exists()
    for name in ("install.ps1", "jocasta-service.ps1", "README.md"):
        assert "ultron" not in (deploy / name).read_text(encoding="utf-8").lower(), name
