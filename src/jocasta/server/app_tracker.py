"""App-usage tracker for Jocasta ("what apps did I use today?"): Windows and Fedora Linux.

Every 5 s, records which app is in the foreground, unless the user has been
idle for 2+ minutes. Only app names are stored (never window titles: they can
hold email subjects or document names that would then reach the cloud model).
Data stays in ~/.openjarvis/app_usage.db as seconds per app per day.

Linux: idle time comes from GNOME Mutter's IdleMonitor (gdbus), falling back to
``xprintidle``. The foreground app comes from the GNOME "Focused Window D-Bus"
extension, ``xdotool`` (X11/XWayland windows), or ``hyprctl``; where none is
available nothing is recorded (Wayland deliberately hides other apps' windows).
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import date, timedelta
from typing import Any

from jocasta.core.paths import get_config_dir

logger = logging.getLogger(__name__)

DB_PATH = get_config_dir() / "app_usage.db"
INTERVAL_S = 5
IDLE_LIMIT_S = 120

# Friendly names for common executables; anything else is title-cased.
_NAMES = {
    "msedge": "Microsoft Edge",
    "chrome": "Google Chrome",
    "firefox": "Firefox",
    "brave": "Brave",
    "code": "VS Code",
    "cursor": "Cursor",
    "devenv": "Visual Studio",
    "idea64": "IntelliJ IDEA",
    "pycharm64": "PyCharm",
    "windowsterminal": "Windows Terminal",
    "cmd": "Command Prompt",
    "powershell": "PowerShell",
    "pwsh": "PowerShell",
    "explorer": "File Explorer",
    "claude": "Claude",
    "winword": "Word",
    "excel": "Excel",
    "powerpnt": "PowerPoint",
    "outlook": "Outlook",
    "olk": "Outlook",
    "onenote": "OneNote",
    "teams": "Microsoft Teams",
    "ms-teams": "Microsoft Teams",
    "telegram": "Telegram",
    "whatsapp": "WhatsApp",
    "spotify": "Spotify",
    "vlc": "VLC",
    "notepad": "Notepad",
    "unity": "Unity",
    "slack": "Slack",
    "discord": "Discord",
    "zoom": "Zoom",
    "obs64": "OBS Studio",
    "photoshop": "Photoshop",
    "afterfx": "After Effects",
    "premiere": "Premiere Pro",
    # Linux (process names / WM classes, lower-cased)
    "google-chrome": "Google Chrome",
    "google-chrome-stable": "Google Chrome",
    "chromium": "Chromium",
    "chromium-browser": "Chromium",
    "firefox-bin": "Firefox",
    "microsoft-edge": "Microsoft Edge",
    "nautilus": "Files",
    "ptyxis": "Terminal",
    "gnome-terminal-server": "Terminal",
    "gnome-terminal-": "Terminal",
    "kgx": "Console",
    "konsole": "Konsole",
    "kitty": "Kitty",
    "alacritty": "Alacritty",
    "gnome-text-editor": "Text Editor",
    "gnome-control-center": "Settings",
    "gnome-calculator": "Calculator",
    "gnome-system-monitor": "System Monitor",
    "gnome-software": "Software",
    "soffice.bin": "LibreOffice",
    "libreoffice": "LibreOffice",
    "thunderbird": "Thunderbird",
    "signal-desktop": "Signal",
    "obs": "OBS Studio",
}
_IGNORE = {
    "lockapp",
    "searchhost",
    "shellexperiencehost",
    "startmenuexperiencehost",
    "applicationframehost",
    "gnome-shell",
    "gdm",
    "gnome-screensaver",
}

_started = False
_lock = threading.Lock()
_current = ""


def _db() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.execute(
        "CREATE TABLE IF NOT EXISTS usage (day TEXT, app TEXT, seconds INTEGER, PRIMARY KEY (day, app))"
    )
    return con


def _friendly(key: str) -> str | None:
    """Friendly app name for an executable / WM class key (None = ignore)."""
    key = key.strip().lower().removesuffix(".exe")
    if not key or key in _IGNORE:
        return None
    if key in _NAMES:
        return _NAMES[key]
    # Reverse-DNS app ids ("org.gnome.Nautilus", "com.mitchellh.ghostty").
    if re.match(r"^(org|com|io|net|app|dev)\.", key):
        key = key.rsplit(".", 1)[-1]
        if key in _IGNORE:
            return None
        if key in _NAMES:
            return _NAMES[key]
    return key.replace("_", " ").replace("-", " ").title()


def _run_tool(argv: list[str], timeout: float = 2.0) -> str | None:
    """stdout of a short helper command, or None if missing/failed (never a shell)."""
    exe = shutil.which(argv[0])
    if not exe:
        return None
    try:
        r = subprocess.run(  # noqa: S603 -- fixed argv, no shell
            [exe, *argv[1:]],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


_GDBUS_IDLE = [
    "gdbus",
    "call",
    "--session",
    "--dest",
    "org.gnome.Mutter.IdleMonitor",
    "--object-path",
    "/org/gnome/Mutter/IdleMonitor/Core",
    "--method",
    "org.gnome.Mutter.IdleMonitor.GetIdletime",
]
_GDBUS_LOCKED = [
    "gdbus",
    "call",
    "--session",
    "--dest",
    "org.gnome.ScreenSaver",
    "--object-path",
    "/org/gnome/ScreenSaver",
    "--method",
    "org.gnome.ScreenSaver.GetActive",
]
_GDBUS_FOCUSED = [
    "gdbus",
    "call",
    "--session",
    "--dest",
    "org.gnome.Shell",
    "--object-path",
    "/org/gnome/shell/extensions/FocusedWindow",
    "--method",
    "org.gnome.shell.extensions.FocusedWindow.Get",
]


def _linux_idle_seconds() -> float | None:
    """Seconds since the last keyboard/mouse input, or None if it can't be told."""
    out = _run_tool(_GDBUS_IDLE)  # "(uint64 12345,)" in milliseconds
    if out:
        m = re.search(r"(?:^|[\s(])(\d+)(?:\s*,?\s*\)|$)", out)
        if m:
            return int(m.group(1)) / 1000
    out = _run_tool(["xprintidle"])
    if out and out.isdigit():
        return int(out) / 1000
    return None


def _linux_screen_locked() -> bool:
    out = _run_tool(_GDBUS_LOCKED)  # "(true,)"
    return bool(out and "true" in out.lower())


def _linux_focused_key() -> str | None:
    """Executable/WM-class key of the focused window, best backend available."""
    import psutil

    out = _run_tool(_GDBUS_FOCUSED)  # "('{\"wm_class\": ..., \"pid\": ...}',)"
    if out:
        m = re.search(r"\{.*\}", out)
        if m:
            try:
                data = json.loads(m.group(0).replace("\\'", "'"))
            except ValueError:
                data = {}
            if data.get("pid"):
                try:
                    return psutil.Process(int(data["pid"])).name()
                except (psutil.Error, ValueError, TypeError):
                    pass
            if data.get("wm_class"):
                return str(data["wm_class"])
    pid = _run_tool(["xdotool", "getactivewindow", "getwindowpid"])
    if pid and pid.isdigit():
        try:
            return psutil.Process(int(pid)).name()
        except psutil.Error:
            return None
    out = _run_tool(["hyprctl", "activewindow", "-j"])
    if out:
        try:
            return str(json.loads(out).get("class") or "") or None
        except ValueError:
            return None
    return None


def _linux_foreground_app() -> str | None:
    idle = _linux_idle_seconds()
    if idle is not None and idle > IDLE_LIMIT_S:
        return None
    if _linux_screen_locked():
        return None
    key = _linux_focused_key()
    return _friendly(key) if key else None


def _foreground_app() -> str | None:
    """Friendly name of the foreground app, or None if idle/locked/unknown."""
    if sys.platform.startswith("linux"):
        return _linux_foreground_app()
    if sys.platform != "win32":
        return None
    import ctypes
    import ctypes.wintypes as w

    import psutil

    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32

    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", w.UINT), ("dwTime", w.DWORD)]

    info = LASTINPUTINFO(cbSize=ctypes.sizeof(LASTINPUTINFO))
    if user32.GetLastInputInfo(ctypes.byref(info)):
        if (kernel32.GetTickCount() - info.dwTime) / 1000 > IDLE_LIMIT_S:
            return None
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    pid = w.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    try:
        exe = psutil.Process(pid.value).name()
    except (psutil.Error, ValueError):
        return None
    key = exe.lower().removesuffix(".exe")
    if key in _IGNORE:
        return None
    return _NAMES.get(key, key.replace("_", " ").title())


def _loop() -> None:
    global _current
    con = _db()
    while True:
        try:
            app = _foreground_app()
            _current = app or ""
            if app:
                con.execute(
                    "INSERT INTO usage VALUES (?, ?, ?) ON CONFLICT(day, app) DO UPDATE SET seconds = seconds + ?",
                    (date.today().isoformat(), app, INTERVAL_S, INTERVAL_S),
                )
                con.commit()
        except Exception:
            logger.debug("App tracker sample failed", exc_info=True)
        time.sleep(INTERVAL_S)


def start() -> None:
    """Start the background sampler once (Windows and Linux)."""
    global _started
    with _lock:
        if _started or not (
            sys.platform == "win32" or sys.platform.startswith("linux")
        ):
            return
        _started = True
    threading.Thread(target=_loop, name="jocasta-app-tracker", daemon=True).start()


def usage(day: str = "today", top: int = 10) -> dict[str, Any]:
    """Minutes per app for 'today', 'yesterday' or an ISO date (YYYY-MM-DD)."""
    d = {"today": date.today(), "yesterday": date.today() - timedelta(days=1)}.get(
        str(day).lower().strip()
    )
    if d is None:
        try:
            d = date.fromisoformat(str(day).strip())
        except ValueError:
            d = date.today()
    with _db() as con:
        rows = con.execute(
            "SELECT app, seconds FROM usage WHERE day = ? ORDER BY seconds DESC LIMIT ?",
            (d.isoformat(), max(1, min(int(top or 10), 30))),
        ).fetchall()
    return {
        "day": d.isoformat(),
        "total_minutes": round(sum(s for _, s in rows) / 60),
        "apps": [{"app": a, "minutes": round(s / 60, 1)} for a, s in rows],
        "current_app": _current or None,
    }


if __name__ == "__main__":  # self-check: one sample, then today's totals
    print("foreground now:", _foreground_app())
    print(usage("today", 5))
