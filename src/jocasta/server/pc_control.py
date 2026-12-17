"""Jocasta PC control (Windows and Fedora Linux): open/close apps, system status,
temp cleanup, startup apps.

Safety model (OWASP LLM06 "excessive agency"): read-only and low-risk actions
run directly. Anything that closes, deletes or changes settings is only
*prepared* here and returned as {"confirm": ...}; the brain holds it and runs
``execute()`` only after the user's next message is a clear yes. Websites the
user didn't name themselves also need a yes, so injected text can't use the
browser to leak data to an attacker's URL.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import webbrowser
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus, urlparse

import psutil

# site -> when open_website last opened it. ponytail: time only; a tab closed
# within 3 minutes is "still open" until then.
_OPENED: dict[str, float] = {}


def _is_linux() -> bool:
    return sys.platform.startswith("linux")


def _running(app: str) -> int | None:
    try:
        from jocasta.server.desktop_control import app_window
    except Exception:  # not on Windows
        return None
    try:
        return app_window(app)
    except Exception:  # desktop automation unavailable on this platform/session
        return None


def _switch_to_tab(site: str) -> bool:
    try:
        from jocasta.server.desktop_control import switch_to_tab
    except Exception:  # not on Windows
        return False
    return switch_to_tab(site)


def _showing(site: str) -> bool:
    """A window of the user's (not Jocasta's) already shows this site, e.g. "GitHub - Edge"."""
    try:
        from jocasta.server.desktop_control import _HWNDS, _find_hwnd
    except Exception:  # not on Windows
        return False
    name = site.split(".")[0]
    _HWNDS.pop(name, None)  # the tab may have changed since: look again
    return len(name) > 2 and _find_hwnd(name, name) is not None


TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "open_app",
            "description": "Open/launch an app on the user's PC by name (e.g. Chrome, Firefox, Edge, Notepad, VS Code, Spotify, Calculator, Files/File Explorer, Terminal, Settings).",
            "parameters": {
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_website",
            "description": (
                "Open a website in the USER'S OWN everyday browser (Edge/Chrome, where they are signed in), or search "
                "Google when given plain words. To read or click on that page afterwards, use desktop_elements and "
                "desktop_click with app 'Edge' (or 'Chrome'). Never call this again for a site already open."
            ),
            "parameters": {
                "type": "object",
                "properties": {"url_or_search": {"type": "string"}},
                "required": ["url_or_search"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "system_status",
            "description": "Current CPU, RAM and disk usage plus the apps using the most memory/CPU.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "close_app",
            "description": "Close a running app by name (asks the user to confirm first; unsaved work may be lost).",
            "parameters": {
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "clean_temp_files",
            "description": "Free disk space by deleting temporary files older than a day (shows the size and asks the user to confirm first).",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "startup_apps",
            "description": "List apps that start automatically at login (Windows startup apps / Linux autostart) and whether each is enabled.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_startup_app",
            "description": "Enable or disable an app starting automatically at login (asks the user to confirm first).",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "enabled": {"type": "boolean"},
                },
                "required": ["name", "enabled"],
            },
        },
    },
]
NAMES = {t["function"]["name"] for t in TOOLS}

# Never offered for closing: killing these breaks Windows or Jocasta itself.
_PROTECTED = {
    "system",
    "registry",
    "smss",
    "csrss",
    "wininit",
    "winlogon",
    "services",
    "lsass",
    "svchost",
    "dwm",
    "explorer",
    "fontdrvhost",
    "sihost",
    "ctfmon",
    "conhost",
    "audiodg",
    "memory compression",
    "python",
    "pythonw",
    "node",
    "uv",
    "ollama",
    "ollama app",
    "llama-server",
    "jocasta",
    "msmpeng",
}

# Linux (Fedora/GNOME): psutil reports the kernel comm name, truncated to 15 chars.
_PROTECTED_LINUX = {
    "systemd",
    "init",
    "login",
    "sshd",
    "polkitd",
    "udisksd",
    "upowerd",
    "colord",
    "accounts-daemon",
    "networkmanager",
    "wpa_supplicant",
    "bluetoothd",
    "cupsd",
    "gdm",
    "gdm-session-wor",
    "gdm-wayland-ses",
    "gdm-x-session",
    "gnome-shell",
    "gnome-session-b",
    "gnome-session-binary",
    "gnome-keyring-d",
    "gnome-keyring-daemon",
    "mutter",
    "xwayland",
    "xorg",
    "x",
    "kwin_wayland",
    "kwin_x11",
    "plasmashell",
    "ksmserver",
    "pipewire",
    "pipewire-pulse",
    "wireplumber",
    "pulseaudio",
    "dbus-daemon",
    "dbus-broker",
    "dbus-broker-lau",
    "dconf-service",
    "ibus-daemon",
    "goa-daemon",
    "goa-identity-se",
    "ssh-agent",
    "gpg-agent",
    "bash",
    "zsh",
    "fish",
    "sh",
    "python3",
    "uvicorn",
    "jocasta",
    "openjocasta",
}
# Whole families of Linux helper processes that must never be closed.
_PROTECTED_LINUX_PREFIXES = (
    "systemd",
    "(sd-pam)",
    "dbus",
    "gsd-",
    "gvfs",
    "xdg-",
    "at-spi",
    "pipewire",
    "gnome-shell",
    "gnome-session",
    "evolution-",
    "tracker-",
    "kworker",
    "ksoftirqd",
)


def _is_protected(exe: str) -> bool:
    """True for processes Jocasta must never offer to close (both platforms)."""
    if exe in _PROTECTED:
        return True
    if not _is_linux():
        return False
    return (
        exe in _PROTECTED_LINUX
        or exe.startswith(_PROTECTED_LINUX_PREFIXES)
        or re.fullmatch(r"python\d+(\.\d+)*", exe) is not None
    )


_WINDOWS_ALIASES = {
    "chrome": "chrome",
    "google chrome": "chrome",
    "edge": "msedge",
    "microsoft edge": "msedge",
    "notepad": "notepad",
    "calculator": "calc",
    "calc": "calc",
    "paint": "mspaint",
    "file explorer": "explorer",
    "explorer": "explorer",
    "files": "explorer",
    "settings": "ms-settings:",
    "task manager": "taskmgr",
    "terminal": "wt",
    "cmd": "cmd",
    "command prompt": "cmd",
    "powershell": "powershell",
    "vs code": "code",
    "vscode": "code",
    "visual studio code": "code",
    "control panel": "control",
}

# Fedora/GNOME friendly names -> launch candidates, tried in order (a .desktop
# entry whose Exec binary matches, then the binary on PATH).
_LINUX_ALIASES: dict[str, tuple[str, ...]] = {
    "files": ("nautilus",),
    "file manager": ("nautilus",),
    "file explorer": ("nautilus",),
    "explorer": ("nautilus",),
    "nautilus": ("nautilus",),
    "terminal": ("ptyxis", "gnome-terminal", "kgx", "konsole", "xterm"),
    "console": ("ptyxis", "gnome-terminal", "kgx"),
    "command prompt": ("ptyxis", "gnome-terminal", "kgx"),
    "cmd": ("ptyxis", "gnome-terminal", "kgx"),
    "powershell": ("ptyxis", "gnome-terminal", "kgx"),
    "browser": (
        "firefox",
        "google-chrome",
        "google-chrome-stable",
        "chromium-browser",
        "chromium",
    ),
    "firefox": ("firefox",),
    "chrome": ("google-chrome", "google-chrome-stable", "chromium-browser", "chromium"),
    "google chrome": (
        "google-chrome",
        "google-chrome-stable",
        "chromium-browser",
        "chromium",
    ),
    "chromium": ("chromium-browser", "chromium"),
    "edge": ("microsoft-edge", "microsoft-edge-stable"),
    "microsoft edge": ("microsoft-edge", "microsoft-edge-stable"),
    "settings": ("gnome-control-center",),
    "control panel": ("gnome-control-center",),
    "calculator": ("gnome-calculator", "kcalc"),
    "calc": ("gnome-calculator", "kcalc"),
    "notepad": ("gnome-text-editor", "gedit", "kate"),
    "text editor": ("gnome-text-editor", "gedit", "kate"),
    "task manager": ("gnome-system-monitor", "plasma-systemmonitor"),
    "system monitor": ("gnome-system-monitor", "plasma-systemmonitor"),
    "software": ("gnome-software",),
    "vs code": ("code",),
    "vscode": ("code",),
    "visual studio code": ("code",),
}
# Binaries that open_app must never launch via bare shutil.which fallback
# (prevents bypassing OWASP LLM06 power/destructive confirmation gates).
_LINUX_BLOCKED_BINS = {
    "reboot",
    "poweroff",
    "shutdown",
    "halt",
    "systemctl",
    "loginctl",
    "init",
    "telinit",
    "rm",
    "rmdir",
    "dd",
    "mkfs",
    "fdisk",
    "parted",
    "shred",
    "wipefs",
    "kill",
    "killall",
    "pkill",
    "sudo",
    "su",
    "pkexec",
    "doas",
    "sh",
    "bash",
    "zsh",
    "fish",
    "dash",
    "csh",
    "tcsh",
    "ksh",
    "python",
    "python3",
    "perl",
    "ruby",
    "php",
    "node",
    "awk",
    "sed",
    "curl",
    "wget",
    "nc",
    "ncat",
    "ssh",
    "scp",
    "rsync",
    "chmod",
    "chown",
    "passwd",
    "userdel",
    "usermod",
    "mount",
    "umount",
    "iptables",
    "nft",
    "firewall-cmd",
    "dnf",
    "rpm",
    "apt",
    "flatpak",
    "xdg-open",
    "gio",
    "env",
    "xargs",
}
_ALIASES: dict[str, str] = (
    {**_WINDOWS_ALIASES, **{k: v[0] for k, v in _LINUX_ALIASES.items()}}
    if _is_linux()
    else dict(_WINDOWS_ALIASES)
)


# -- helpers -------------------------------------------------------------------


def _start_menu_shortcuts() -> dict[str, Path]:
    if _is_linux():  # installed apps' .desktop entries play the Start Menu's role
        found_linux: dict[str, Path] = {}
        for entry in _linux_desktop_entries().values():
            found_linux.setdefault(entry["name"].lower(), entry["path"])
        return found_linux
    roots = [
        Path(os.environ.get("ProgramData", r"C:\ProgramData"))
        / r"Microsoft\Windows\Start Menu\Programs",
        Path(os.environ.get("APPDATA", "")) / r"Microsoft\Windows\Start Menu\Programs",
    ]
    found: dict[str, Path] = {}
    for root in roots:
        if root.exists():
            for lnk in root.rglob("*.lnk"):
                found.setdefault(lnk.stem.lower(), lnk)
    return found


def _match_processes(name: str) -> list[psutil.Process]:
    """Running user apps whose exe or friendly name matches *name*."""
    from jocasta.server.app_tracker import _NAMES

    want = name.lower().strip().removesuffix(".exe")
    exe_targets = {k for k, v in _NAMES.items() if want in v.lower() or want == k}
    exe_targets.add(_ALIASES.get(want, want))
    linux = _is_linux()
    if linux:
        exe_targets.update(_LINUX_ALIASES.get(want, ()))
    me = os.getpid()
    mine = _current_user() if linux else None
    procs = []
    for p in psutil.process_iter(["name", "username"]):
        exe = (p.info["name"] or "").lower().removesuffix(".exe")
        if _is_protected(exe) or not p.info.get("username"):
            continue
        if linux and (p.pid in (me, os.getppid()) or p.info["username"] != mine):
            continue  # never Jocasta itself, its parent, or another user's process
        if exe in exe_targets or (len(want) >= 4 and want in exe):
            procs.append(p)
    return procs


def _dir_size(path: Path, older_than: float) -> tuple[int, int]:
    size = count = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                st = os.stat(os.path.join(root, f))
                if st.st_mtime < older_than:
                    size += st.st_size
                    count += 1
            except OSError:
                pass
    return size, count


def _temp_dirs() -> list[Path]:
    dirs = [Path(os.environ.get("TEMP", "")), Path(r"C:\Windows\Temp")]
    return [d for d in dict.fromkeys(dirs) if str(d) and d.exists()]


# -- Linux helpers ---------------------------------------------------------------


def _current_user() -> str:
    try:
        return psutil.Process().username()
    except psutil.Error:
        return ""


def _xdg_dirs(env: str, default: str) -> list[Path]:
    return [Path(d) for d in (os.environ.get(env) or default).split(":") if d]


def _linux_app_dirs() -> list[Path]:
    """Directories holding .desktop launchers, most specific first."""
    data_home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    dirs = [data_home / "applications"]
    dirs += [
        d / "applications"
        for d in _xdg_dirs("XDG_DATA_DIRS", "/usr/local/share:/usr/share")
    ]
    dirs += [
        Path("/usr/share/applications"),
        Path("/var/lib/flatpak/exports/share/applications"),
        data_home / "flatpak/exports/share/applications",
    ]
    return [d for d in dict.fromkeys(dirs) if d.is_dir()]


def _parse_desktop(path: Path) -> dict[str, str]:
    """Unlocalised keys of the [Desktop Entry] group (empty if unreadable)."""
    out: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return out
    in_entry = False
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("["):
            in_entry = line == "[Desktop Entry]"
            continue
        if in_entry and "=" in line and not line.startswith("#"):
            key, _, value = line.partition("=")
            out.setdefault(key.strip(), value.strip())
    return out


def _exec_binary(exec_line: str) -> str:
    try:
        argv = shlex.split(exec_line)
    except ValueError:
        return ""
    while argv and (argv[0] == "env" or "=" in argv[0]):  # "env FOO=1 app"
        argv = argv[1:]
    return os.path.basename(argv[0]).lower() if argv else ""


def _linux_desktop_entries() -> dict[str, dict[str, Any]]:
    """Launchable apps keyed by desktop-file id ("org.gnome.Nautilus")."""
    entries: dict[str, dict[str, Any]] = {}
    for base in _linux_app_dirs():
        for path in sorted(base.rglob("*.desktop")):
            desktop_id = str(path.relative_to(base).with_suffix("")).replace("/", "-")
            if desktop_id in entries:
                continue  # an earlier (user) directory overrides a later one
            kv = _parse_desktop(path)
            if (
                kv.get("Type", "Application") != "Application"
                or kv.get("NoDisplay", "").lower() == "true"
                or kv.get("Hidden", "").lower() == "true"
                or not kv.get("Exec")
            ):
                continue
            entries[desktop_id] = {
                "id": desktop_id,
                "path": path,
                "name": kv.get("Name") or desktop_id,
                "exec": kv["Exec"],
                "binary": _exec_binary(kv["Exec"]),
            }
    return entries


def _linux_find_entry(
    key: str, entries: dict[str, dict[str, Any]], exact: bool = False
) -> dict[str, Any] | None:
    """Best .desktop entry for *key* (id, id suffix, Exec binary or app name)."""
    key = key.lower().strip()
    if not key:
        return None
    for e in entries.values():
        eid = e["id"].lower()
        if key in (eid, e["name"].lower(), e["binary"]) or eid.endswith("." + key):
            return e
    if exact or len(key) < 3:
        return None
    return next(
        (
            e
            for e in entries.values()
            if key in e["name"].lower() or key in e["id"].lower()
        ),
        None,
    )


def _spawn_detached(argv: list[str]) -> bool:
    try:
        subprocess.Popen(  # noqa: S603 -- argv list, never a shell
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        return False
    return True


def _linux_launch_entry(entry: dict[str, Any]) -> bool:
    """gtk-launch, then gio launch, then the entry's own Exec line."""
    desktop_id = entry["id"]
    for argv in (
        ["gtk-launch", desktop_id],
        ["gio", "launch", str(entry["path"])],
    ):
        tool = shutil.which(argv[0])
        if not tool or desktop_id.startswith("-"):
            continue
        try:
            r = subprocess.run(  # noqa: S603 -- argv list, id comes from a file name
                [tool, *argv[1:]], capture_output=True, timeout=15, check=False
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if r.returncode == 0:
            return True
    exec_line = re.sub(
        r"%(.)", lambda m: "%" if m.group(1) == "%" else "", entry["exec"]
    )
    try:
        argv = shlex.split(exec_line)
    except ValueError:
        return False
    return bool(argv) and _spawn_detached(argv)


def _linux_open_app(key: str) -> str | None:
    """Launch an installed app by friendly name; the app's name, or None."""
    entries = _linux_desktop_entries()
    for cmd in _LINUX_ALIASES.get(key, ()):
        entry = _linux_find_entry(cmd, entries, exact=True)
        if entry and _linux_launch_entry(entry):
            return entry["name"]
        path = shutil.which(cmd)
        if path and _spawn_detached([path]):
            return cmd
    entry = _linux_find_entry(key, entries)
    if entry and _linux_launch_entry(entry):
        return entry["name"]
    # Safe PATH fallback for bare GUI/app binary names not covered by .desktop files.
    if (
        re.fullmatch(r"[a-z0-9][a-z0-9._+-]{1,40}", key)
        and key not in _LINUX_BLOCKED_BINS
        and not _is_protected(key)
    ):
        path = shutil.which(key)
        if path and _spawn_detached([path]):
            return key
    return None


def _linux_temp_dirs() -> list[Path]:
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    dirs = [Path("/tmp"), Path("/var/tmp"), cache / "thumbnails"]
    return [d for d in dirs if d.is_dir() and not d.is_symlink()]


_LINUX_KEEP_SUFFIXES = (".lock", ".lck", ".pid", ".sock", ".socket")


def _linux_old_files(cutoff: float) -> Iterator[tuple[str, int]]:
    """(path, size) of regular files/symlinks the user owns, older than *cutoff*.

    Never follows symlinks, never leaves the user's own directories, and skips
    hidden top-level entries (X11/ICE sockets), lock/pid/socket files and other
    mount points, so a running session's state is left alone.
    """
    uid = os.getuid()
    for top in _linux_temp_dirs():
        try:
            top_dev = top.stat().st_dev
        except OSError:
            continue
        for root, dirs, files in os.walk(top, followlinks=False):
            keep = []
            for d in dirs:
                full = os.path.join(root, d)
                try:
                    st = os.lstat(full)
                except OSError:
                    continue
                if (
                    not stat.S_ISDIR(st.st_mode)
                    or st.st_uid != uid
                    or st.st_dev != top_dev
                    or (
                        root == str(top)
                        and (
                            d.startswith(".")
                            or d.startswith("systemd-private-")
                            or d.startswith("ssh-")
                        )
                    )
                ):
                    continue
                keep.append(d)
            dirs[:] = keep
            for f in files:
                path = os.path.join(root, f)
                try:
                    st = os.lstat(path)
                except OSError:
                    continue
                if (
                    st.st_uid == uid
                    and (stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode))
                    and st.st_mtime < cutoff
                    and not f.lower().endswith(_LINUX_KEEP_SUFFIXES)
                    and not (
                        root == str(top)
                        and (f.startswith(".") or f.startswith("wayland-"))
                    )
                ):
                    yield path, st.st_size


def _autostart_dirs() -> tuple[Path, list[Path]]:
    """(user autostart dir, system autostart dirs)."""
    home = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return home / "autostart", [
        d / "autostart" for d in _xdg_dirs("XDG_CONFIG_DIRS", "/etc/xdg")
    ]


def _desktop_enabled(kv: dict[str, str]) -> bool:
    return (
        kv.get("Hidden", "false").lower() != "true"
        and kv.get("X-GNOME-Autostart-enabled", "true").lower() != "false"
    )


def _linux_startup_entries() -> list[dict[str, Any]]:
    user_dir, system_dirs = _autostart_dirs()
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for scope, base in [("user", user_dir), *[("system", d) for d in system_dirs]]:
        if not base.is_dir():
            continue
        for path in sorted(base.glob("*.desktop")):
            if path.name in seen:
                continue  # the user's copy overrides the system one
            seen.add(path.name)
            kv = _parse_desktop(path)
            out.append(
                {
                    "name": kv.get("Name") or path.stem,
                    "enabled": _desktop_enabled(kv),
                    "scope": scope,
                    "file": path.name,
                }
            )
    return out


def _desktop_set_keys(text: str, updates: dict[str, str]) -> str:
    """Set keys in the [Desktop Entry] group, keeping everything else as is."""
    lines = text.splitlines()
    out: list[str] = []
    pending = dict(updates)
    in_entry = False
    seen_entry = False

    def flush() -> None:
        for k, v in pending.items():
            out.append(f"{k}={v}")
        pending.clear()

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("["):
            if in_entry:
                flush()
            in_entry = stripped == "[Desktop Entry]"
            seen_entry = seen_entry or in_entry
        elif in_entry and "=" in stripped and not stripped.startswith("#"):
            key = stripped.partition("=")[0].strip()
            if key in pending:
                line = f"{key}={pending.pop(key)}"
        out.append(line)
    if in_entry:
        flush()
    if not seen_entry:
        out.insert(0, "[Desktop Entry]")
        flush()
    return "\n".join(out) + "\n"


def _linux_set_autostart(filename: str, enabled: bool) -> bool:
    """Toggle Hidden= in the user's autostart copy (created from the system one)."""
    if filename != os.path.basename(filename) or not filename.endswith(".desktop"):
        return False
    user_dir, system_dirs = _autostart_dirs()
    target = user_dir / filename
    if target.is_symlink():
        return False
    source = next(
        (p for p in [target, *[d / filename for d in system_dirs]] if p.is_file()), None
    )
    if source is None:
        return False
    kv = _parse_desktop(source)
    updates = {"Hidden": "false" if enabled else "true"}
    if "X-GNOME-Autostart-enabled" in kv:
        updates["X-GNOME-Autostart-enabled"] = "true" if enabled else "false"
    new_text = _desktop_set_keys(
        source.read_text(encoding="utf-8", errors="replace"), updates
    )
    user_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=user_dir, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(new_text)
        os.chmod(tmp, 0o644)
        os.replace(tmp, target)
    except OSError:
        Path(tmp).unlink(missing_ok=True)
        return False
    return True


_RUN_KEYS = [
    ("HKCU", r"Software\Microsoft\Windows\CurrentVersion\Run"),
    ("HKLM", r"Software\Microsoft\Windows\CurrentVersion\Run"),
]
_APPROVED = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"


def _startup_entries() -> list[dict[str, Any]]:
    if _is_linux():
        return _linux_startup_entries()
    import winreg

    out = []
    for hive_name, key in _RUN_KEYS:
        hive = (
            winreg.HKEY_CURRENT_USER
            if hive_name == "HKCU"
            else winreg.HKEY_LOCAL_MACHINE
        )
        try:
            with winreg.OpenKey(hive, key) as k:
                i = 0
                while True:
                    try:
                        name, _cmd, _ = winreg.EnumValue(k, i)
                    except OSError:
                        break
                    i += 1
                    enabled = True
                    try:  # Task Manager's on/off flag: first byte 0x03 = disabled
                        with winreg.OpenKey(hive, _APPROVED) as a:
                            enabled = winreg.QueryValueEx(a, name)[0][0] != 3
                    except OSError:
                        pass
                    out.append({"name": name, "enabled": enabled, "scope": hive_name})
        except OSError:
            pass
    return out


# -- tools (called by the brain) ------------------------------------------------


def run(name: str, args: dict[str, Any], said: str) -> Any:
    """Run a tool. Returns a result, or {"confirm": text, "action": ..., "args": ...}."""
    if name == "open_app":
        target = str(args.get("name", "")).strip()
        # "the Edge browser", "Calculator app" -> "edge", "calculator"
        key = re.sub(
            r"^(the|my)\s+|\s+(browser|app|application|program)$", "", target.lower()
        ).strip()
        # Already open? Bring it forward rather than start one more copy each time.
        if not re.search(r"\bnew\b|\banother\b", said, re.I) and (
            hwnd := _running(key)
        ):
            from jocasta.server.desktop_control import focus

            focus(hwnd)
            return f"{target} was already open; I brought it to the front."
        if _is_linux() and not hasattr(os, "startfile"):
            if _linux_open_app(key):
                return f"Opened {target}."
            return f"I couldn't find an app called {target} among the installed applications."
        aliases = _WINDOWS_ALIASES if not _is_linux() else _ALIASES
        if key in aliases:
            os.startfile(aliases[key])  # noqa: S606 -- fixed allow-list target
            return f"Opened {target}."
        lnks = _start_menu_shortcuts()
        hit = lnks.get(key) or next((p for n, p in lnks.items() if key in n), None)
        if hit:
            os.startfile(str(hit))  # noqa: S606 -- a Start Menu shortcut
            return f"Opened {hit.stem}."
        return f"I couldn't find an app called {target} in the Start Menu."

    if name == "open_website":
        raw = str(args.get("url_or_search", "")).strip()[:300]
        if not raw:
            return "Nothing to open."
        looks_url = "." in raw.split()[0] and " " not in raw
        if not looks_url:
            webbrowser.open(f"https://www.google.com/search?q={quote_plus(raw)}")
            return f"Searching Google for {raw}."
        url = raw if raw.startswith(("http://", "https://")) else f"https://{raw}"
        host = (urlparse(url).hostname or "").lower()
        if urlparse(url).scheme not in ("http", "https") or not host:
            return "That isn't a web address I can open."
        base = host.removeprefix("www.")
        # The site in a tab already (any browser window): switch to it, no new tab.
        # Only for the bare site: "github.com/x/y" may be another page of it.
        if urlparse(url).path in ("", "/") and _switch_to_tab(base):
            return f"{host} was already open; I switched to its tab."
        if time.monotonic() - _OPENED.get(base, -1e9) < 180 or _showing(
            base
        ):  # no duplicate tabs
            return (
                f"{host} is already open in the user's browser. Use desktop_elements and "
                "desktop_click with app 'Edge' to read or click on it."
            )
        if base.split(".")[0] in said.lower() or base in said.lower():
            webbrowser.open(url)
            _OPENED[base] = time.monotonic()
            return f"Opened {host}."
        # Not named by the user: could be injected (data exfiltration via URL).
        return {
            "confirm": f"I'd like to open {host}. Say yes to open it, or cancel.",
            "action": "open_url",
            "args": {"url": url},
        }

    if name == "system_status":
        disk_label, disk_root = ("root", "/") if _is_linux() else ("c", "C:\\")
        disk = shutil.disk_usage(disk_root)
        mem = psutil.virtual_memory()
        # ponytail: rank by memory only; timing CPU per process took ~10 s on
        # this laptop. Overall CPU % is still reported.
        heavy: dict[str, float] = {}
        for p in psutil.process_iter(["name", "memory_info"]):
            try:
                n = (p.info["name"] or "?").removesuffix(".exe")
                heavy[n] = heavy.get(n, 0.0) + p.info["memory_info"].rss / 2**20
            except (psutil.Error, AttributeError):
                pass
        top = sorted(heavy.items(), key=lambda kv: -kv[1])[:6]
        return {
            "cpu_pct": psutil.cpu_percent(0.3),
            "ram_used_pct": mem.percent,
            "ram_free_gb": round(mem.available / 2**30, 1),
            f"disk_{disk_label}_free_gb": round(disk.free / 2**30, 1),
            f"disk_{disk_label}_used_pct": round(disk.used / disk.total * 100),
            "top_apps_by_memory": [{"app": n, "ram_mb": round(m)} for n, m in top],
        }

    if name == "close_app":
        target = str(args.get("name", "")).strip()
        procs = _match_processes(target)
        if not procs:
            return f"{target} isn't running (or it's a protected system app I won't close)."
        exe = procs[0].info["name"].removesuffix(".exe")
        return {
            "confirm": f"I'm about to close {exe} ({len(procs)} process{'es' if len(procs) > 1 else ''}). "
            "Unsaved work there may be lost. Say yes to close it, or cancel.",
            "action": "close_app",
            "args": {"name": target},
        }

    if name == "clean_temp_files":
        cutoff = time.time() - 86400
        total = count = 0
        if _is_linux():
            for _path, size in _linux_old_files(cutoff):
                total, count = total + size, count + 1
        else:
            for d in _temp_dirs():
                s, c = _dir_size(d, cutoff)
                total, count = total + s, count + c
        if not count:
            return "There are no old temp files to clean."
        return {
            "confirm": f"I can delete {count} temp files older than a day, freeing about {total / 2**20:.0f} MB. "
            "Say yes to clean them, or cancel.",
            "action": "clean_temp",
            "args": {},
        }

    if name == "startup_apps":
        return {"startup_apps": _startup_entries()}

    if name == "set_startup_app":
        target = str(args.get("name", "")).strip().lower()
        enable = bool(args.get("enabled"))
        hit = next(
            (e for e in _startup_entries() if target and target in e["name"].lower()),
            None,
        )
        if hit is None:
            return f"No startup app matches {target}."
        if hit["scope"] == "HKLM":
            return f"{hit['name']} is set for all users; changing it needs administrator rights, so use Task Manager > Startup apps."
        verb = "enable" if enable else "disable"
        when = "at login" if _is_linux() else "with Windows"
        action_args: dict[str, Any] = {"name": hit["name"], "enabled": enable}
        if "file" in hit:
            action_args["file"] = hit["file"]
        return {
            "confirm": f"I'm about to {verb} {hit['name']} starting {when}. Say yes to confirm, or cancel.",
            "action": "set_startup",
            "args": action_args,
        }

    return f"Unknown PC tool {name}"


def execute(action: str, args: dict[str, Any]) -> str:
    """Run a user-approved action prepared by run()."""
    if action == "open_url":
        webbrowser.open(args["url"])
        return f"Opened {urlparse(args['url']).hostname}."

    if action == "close_app":
        procs = _match_processes(args["name"])
        for p in procs:
            try:
                p.terminate()
            except psutil.Error:
                pass
        _gone, alive = psutil.wait_procs(procs, timeout=5)
        return (
            f"Closed {args['name']}."
            if not alive
            else f"Asked {args['name']} to close; {len(alive)} process(es) are still running."
        )

    if action == "clean_temp":
        cutoff = time.time() - 86400
        freed = deleted = 0
        if _is_linux():
            for path, size in _linux_old_files(cutoff):
                try:
                    os.unlink(path)
                except OSError:
                    continue  # in use, gone or protected: skip
                freed += size
                deleted += 1
            return f"Done. Deleted {deleted} temp files and freed about {freed / 2**20:.0f} MB. Files in use were skipped."
        for d in _temp_dirs():
            for root, _dirs, files in os.walk(d):
                for f in files:
                    path = os.path.join(root, f)
                    try:
                        st = os.stat(path)
                        if st.st_mtime < cutoff:
                            os.remove(path)
                            freed += st.st_size
                            deleted += 1
                    except OSError:
                        pass  # in use or protected: skip
        return f"Done. Deleted {deleted} temp files and freed about {freed / 2**20:.0f} MB. Files in use were skipped."

    if action == "set_startup":
        if _is_linux():
            filename = str(args.get("file") or "")
            if not _linux_set_autostart(filename, bool(args["enabled"])):
                return f"I couldn't change {args['name']}'s autostart entry."
            return f"{args['name']} will {'now' if args['enabled'] else 'no longer'} start at login."
        import winreg

        flag = (b"\x02" if args["enabled"] else b"\x03") + b"\x00" * 11
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _APPROVED) as k:
            winreg.SetValueEx(k, args["name"], 0, winreg.REG_BINARY, flag)
        return f"{args['name']} will {'now' if args['enabled'] else 'no longer'} start with Windows."

    return f"Unknown action {action}"


if __name__ == "__main__":  # read-only self-check
    import json

    print(json.dumps(run("system_status", {}, ""), indent=1)[:600])
    print(run("startup_apps", {}, ""))
    print(
        "chrome procs:",
        len(_match_processes("chrome")),
        "| explorer protected:",
        _match_processes("explorer") == [],
    )
    print(
        "unnamed site:",
        run(
            "open_website", {"url_or_search": "evil.example/steal?x=1"}, "open my mail"
        )["action"],
    )
