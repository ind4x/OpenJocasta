"""Jocasta desktop control: real mouse clicks and key presses in any Windows app.

Jocasta finds *where* to click with Windows UI Automation (the accessibility
tree screen readers use: every button's name and on-screen rectangle), then
moves the real mouse there and clicks, like a person would. That also works on
the browser's own prompts (e.g. Edge's "Open DevTools?") and native apps.

Safety (OWASP LLM06): clicking anything that sounds destructive or outbound
(delete, send, buy, install, ...) and risky key combos (Alt+F4, Shift+Delete,
...) are only *prepared* ({"confirm": ...}) and run after the user's "yes".
Password fields (flagged by Windows itself) are never typed into.

Linux (Fedora GNOME/Wayland, X11): importing this module never touches the Win32
API. Keys, typing and clicks go through ydotool / wtype / xdotool when installed,
screenshots through gnome-screenshot / grim / spectacle; reading an app's controls
(UI Automation) has no Wayland equivalent yet, so those tools explain why instead.
"""

from __future__ import annotations

import ctypes
import functools
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, NamedTuple

import psutil

_WIN = sys.platform == "win32"
if _WIN:
    import ctypes.wintypes as w

    _user32 = ctypes.windll.user32
    _kernel32 = ctypes.windll.kernel32
else:  # no Win32 API here: the Linux section below stands in for it
    w = None  # type: ignore[assignment]
    _user32 = _kernel32 = None

# Window titles of Jocasta's own HUD (frontend/index.html <title>), never a user app.
_HUD_TITLES = ("Jocasta", "OpenJocasta")

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "desktop_elements",
            "description": "List the buttons, links, menus, fields and section headings visible in a desktop app window "
            "(any app, incl. the browser's own prompts), numbered in page order. Use before desktop_click. The numbers are only ids: "
            "'the first result/video' is the first one under the matching heading, not #1.",
            "parameters": {
                "type": "object",
                "properties": {
                    "app": {
                        "type": "string",
                        "description": "App name, e.g. Edge, File Explorer, Settings, Notepad; empty = the active window",
                    }
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "desktop_click",
            "description": "Really click (with the mouse) an item in a desktop app window: its number "
            "from desktop_elements (id, preferred: exact) or its visible name.",
            "parameters": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "name": {"type": "string"},
                    "app": {"type": "string"},
                    "double": {"type": "boolean"},
                    "right": {"type": "boolean"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "desktop_point",
            "description": "Last resort, by sight: when what you need isn't in desktop_elements (an icon "
            "without a name, a picture, something only visible) or clicks there do nothing, describe "
            "it and Jocasta looks at the window and clicks it.",
            "parameters": {
                "type": "object",
                "properties": {
                    "target": {
                        "type": "string",
                        "description": "What it looks like and where, e.g. 'the heart icon under the video'",
                    },
                    "app": {"type": "string"},
                    "double": {"type": "boolean"},
                    "right": {"type": "boolean"},
                },
                "required": ["target"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "desktop_type",
            "description": "Type text with the real keyboard into a field (its number from desktop_elements "
            "as id, or its name) or the focused field of a desktop app.",
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "id": {"type": "integer"},
                    "field": {"type": "string"},
                    "app": {"type": "string"},
                },
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "desktop_keys",
            "description": "Press a real key or shortcut in a desktop app, e.g. 'f12', 'ctrl+s', 'ctrl+shift+i', 'enter', 'alt+tab'.",
            "parameters": {
                "type": "object",
                "properties": {"keys": {"type": "string"}, "app": {"type": "string"}},
                "required": ["keys"],
            },
        },
    },
]
NAMES = {t["function"]["name"] for t in TOOLS}

_RISKY = re.compile(
    r"\b(delete|remove|erase|format|uninstall|install|send|post|publish|submit|buy|pay|purchase|order|"
    r"transfer|empty recycle|reset|sign out|log ?out|shut ?down|restart|turn off|allow|grant|accept|agree)\b"
    r"|^close( tab| window)?$",  # the browser's own Close shuts every tab
    re.I,
)
_TEXT_BOXES = {"Edit", "Document", "ComboBox"}
_RISKY_KEYS = {
    "alt+f4",
    "ctrl+w",
    "ctrl+shift+w",
    "shift+delete",
    "delete",
    "ctrl+shift+delete",
    "ctrl+alt+delete",
    "ctrl+alt+backspace",
    "ctrl+q",
    "win+l",
    "super+l",  # Linux spelling of win+l (lock screen)
}
_KEY_CANON = {
    "control": "ctrl",
    "del": "delete",
    "return": "enter",
    "escape": "esc",
    "meta": "super",
}


def _is_risky_combo(combo: str) -> bool:
    """True when *combo* matches _RISKY_KEYS even under aliases or reordered modifiers."""
    if combo in _RISKY_KEYS:
        return True
    parts = [_KEY_CANON.get(p, p) for p in combo.split("+") if p]
    if not parts:
        return False
    mods = sorted(p for p in parts if p in {"ctrl", "shift", "alt", "win", "super"})
    keys = [p for p in parts if p not in {"ctrl", "shift", "alt", "win", "super"}]
    norm = "+".join([*mods, *keys])
    if norm in _RISKY_KEYS:
        return True
    # Compare with _RISKY_KEYS normalized the same way
    for rk in _RISKY_KEYS:
        rp = [_KEY_CANON.get(p, p) for p in rk.split("+") if p]
        rm = sorted(p for p in rp if p in {"ctrl", "shift", "alt", "win", "super"})
        rk_rest = [p for p in rp if p not in {"ctrl", "shift", "alt", "win", "super"}]
        if norm == "+".join([*rm, *rk_rest]):
            return True
    return False


_VK = {
    "ctrl": 0x11,
    "control": 0x11,
    "shift": 0x10,
    "alt": 0x12,
    "win": 0x5B,
    "enter": 0x0D,
    "return": 0x0D,
    "esc": 0x1B,
    "escape": 0x1B,
    "tab": 0x09,
    "space": 0x20,
    "backspace": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "pageup": 0x21,
    "pagedown": 0x22,
    "home": 0x24,
    "end": 0x23,
    "insert": 0x2D,
    "printscreen": 0x2C,
}
_VK.update({f"f{i}": 0x6F + i for i in range(1, 13)})


# -- real input --------------------------------------------------------------------


def focus(hwnd: int) -> bool:
    """Bring a window to the foreground reliably.

    Windows only lets the app that owns the foreground take focus. Attaching
    our thread's input to the foreground thread for a moment makes us part of
    that owner, so SetForegroundWindow is honoured (no Alt-key trick needed).
    On Linux there are no window handles to raise (Wayland forbids it): False.
    """
    if not _WIN:
        return False
    if _user32.IsIconic(hwnd):
        _user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    fg = _user32.GetForegroundWindow()
    if fg == hwnd:
        return True
    me = _kernel32.GetCurrentThreadId()
    fg_thread = _user32.GetWindowThreadProcessId(fg, None)
    target_thread = _user32.GetWindowThreadProcessId(hwnd, None)
    for t in {fg_thread, target_thread} - {me}:
        _user32.AttachThreadInput(me, t, True)
    try:
        _user32.BringWindowToTop(hwnd)
        _user32.SetForegroundWindow(hwnd)
        _user32.SetFocus(hwnd)
    finally:
        for t in {fg_thread, target_thread} - {me}:
            _user32.AttachThreadInput(me, t, False)
    time.sleep(0.15)
    if _user32.GetForegroundWindow() != hwnd:  # last resort: the Alt-tap unlock
        _user32.keybd_event(0x12, 0, 0, 0)
        _user32.keybd_event(0x12, 0, 2, 0)
        _user32.SetForegroundWindow(hwnd)
        time.sleep(0.15)
    return _user32.GetForegroundWindow() == hwnd


def press(combo: str) -> None:
    """Press e.g. 'f12', 'ctrl+shift+i' with real key events."""
    if not _WIN:
        _linux_input("keys", keys=combo)
        return
    keys = [k.strip().lower() for k in combo.split("+") if k.strip()]
    vks = []
    for k in keys:
        if k in _VK:
            vks.append(_VK[k])
        elif len(k) == 1 and k.isalnum():
            vks.append(ord(k.upper()))
        else:
            raise ValueError(f"Unknown key: {k}")
    for vk in vks:
        _user32.keybd_event(vk, 0, 0, 0)
    for vk in reversed(vks):
        _user32.keybd_event(vk, 0, 2, 0)


GLIDE = (
    False  # Pilot mode: the pointer flies to its target so the user sees where it acts
)


# Pilot's floating cursor (drawn by pilot_cursor): where it is and what it shows.
CURSOR: dict[str, Any] = {
    "x": 0.0,
    "y": 0.0,
    "state": "idle",
    "verb": "",
    "label": "",
    "step": 0,
    "typed": "",
    "target": None,
    "target_t": 0.0,
    "click_t": 0.0,
    "hidden": False,
    "linger": 0.0,
}


def aim(el: Any) -> None:
    """Pilot: lock the cursor's brackets onto a control before acting on it."""
    if GLIDE and el.w and el.h:
        CURSOR.update(
            target=(el.x - el.w / 2, el.y - el.h / 2, el.x + el.w / 2, el.y + el.h / 2),
            target_t=time.time(),
        )


def _glide(x: int, y: int) -> None:
    """Fly the pointer and Pilot's cursor to (x, y) on a short arc: 250-450 ms."""
    from jocasta.cursor_render import flight

    pt = (ctypes.c_long * 2)()
    _user32.GetCursorPos(pt)
    p0 = (pt[0], pt[1])
    ms = 250 + min(200, math.dist(p0, (x, y)) / 5)
    CURSOR["state"] = "flying"
    steps = 30
    for i in range(1, steps + 1):
        px, py = flight(p0, (x, y), i / steps)
        CURSOR.update(x=px, y=py)
        _user32.SetCursorPos(int(px), int(py))
        time.sleep(ms / 1000 / steps)


def click_at(x: int, y: int, *, double: bool = False, right: bool = False) -> None:
    """Move the real mouse to screen point (x, y) and click."""
    down, up = (0x0008, 0x0010) if right else (0x0002, 0x0004)
    if not _WIN:  # no pointer flight on Linux: the input tool jumps straight there
        if GLIDE:
            CURSOR.update(x=x, y=y, state="click", click_t=time.time())
        _linux_input("click", x=int(x), y=int(y), double=double, right=right)
        return
    if GLIDE:
        _glide(int(x), int(y))
        CURSOR.update(x=x, y=y, state="click", click_t=time.time())
    _user32.SetCursorPos(int(x), int(y))
    time.sleep(0.05)
    for _ in range(2 if double else 1):
        _user32.mouse_event(down, 0, 0, 0, 0)
        _user32.mouse_event(up, 0, 0, 0, 0)
        time.sleep(0.05)


def type_text(text: str) -> None:
    """Type any Unicode text with real key events (no clipboard involved)."""
    if not _WIN:
        if GLIDE:
            CURSOR.update(state="typing", typed=CURSOR["typed"] + text)
        _linux_input("type", text=text)
        return

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", w.WORD),
            ("wScan", w.WORD),
            ("dwFlags", w.DWORD),
            ("time", w.DWORD),
            ("dwExtraInfo", ctypes.POINTER(w.ULONG)),
        ]

    class _U(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("pad", ctypes.c_byte * 32)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", w.DWORD), ("u", _U)]

    for ch in text:
        if GLIDE:  # Pilot's chip shows the text as it goes in
            CURSOR.update(state="typing", typed=CURSOR["typed"] + ch)
        if ch == "\n":
            press("enter")
            continue
        for flags in (0x0004, 0x0004 | 0x0002):  # KEYEVENTF_UNICODE (+ KEYUP)
            inp = INPUT(type=1, u=_U(ki=KEYBDINPUT(0, ord(ch), flags, 0, None)))
            _user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
        time.sleep(0.005)


# -- UI Automation -----------------------------------------------------------------


def _window(app: str) -> Any:
    """Top-level window for *app* (process or title match), or the active one."""
    import uiautomation as auto

    want = (app or "").lower().strip().removesuffix(".exe")
    if not want or want in {"active", "current", "this"}:
        return auto.ControlFromHandle(_front())
    hwnd = _find_hwnd(want, _APPS.get(want, want))
    return auto.ControlFromHandle(hwnd) if hwnd else None


def _ours(hwnd: int) -> bool:
    """Jocasta's own window: the HUD (titled "Jocasta" or "OpenJocasta"), or the orb, pill and cursor
    (this process)."""
    pid = w.DWORD()
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    buf = ctypes.create_unicode_buffer(64)
    _user32.GetWindowTextW(hwnd, buf, 64)
    return buf.value in _HUD_TITLES or pid.value == _kernel32.GetCurrentProcessId()


def _front() -> int:
    """The window in front, skipping Jocasta's own: the user just typed into the HUD,
    but means the page behind it. 0 on Linux (no window handles)."""
    if not _WIN:
        return 0
    fg = _user32.GetForegroundWindow()
    if not _ours(fg):
        return fg
    found: list[int] = []

    @ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    def each(hwnd: int, _lp: int) -> bool:  # top to bottom, in z-order
        if (
            _user32.IsWindowVisible(hwnd)
            and not _user32.IsIconic(hwnd)
            and _user32.GetWindowTextLengthW(hwnd)
            and not _user32.GetWindowLongW(hwnd, -20) & 0x80  # WS_EX_TOOLWINDOW
            and not _ours(hwnd)
        ):
            found.append(hwnd)
            return False
        return True

    _user32.EnumWindows(each, 0)
    return found[0] if found else fg


def app_window(app: str) -> int | None:
    """The app's own window if it is already open (never a browser tab that only
    mentions it), so "open Calculator" can reuse it instead of starting another.
    None on Linux: Wayland doesn't let one app list another's windows."""
    if not _WIN:
        return None
    want = app.lower().strip().removesuffix(".exe")
    return _find_hwnd(want, _APPS.get(want, want), min_rank=2) if want else None


_BROWSERS = {"msedge", "chrome", "firefox", "brave", "opera", "vivaldi"}


def switch_to_tab(site: str) -> bool:
    """Bring forward a browser tab already showing *site* ("github.com" -> a tab named
    "... GitHub"); False if none. ponytail: matches the tab title, not its URL."""
    if not _WIN:
        return False
    name = site.lower().removeprefix("www.").split(".")[0]
    if len(name) < 3:
        return False
    import uiautomation as auto

    for hwnd in _windows(_BROWSERS):
        win = auto.ControlFromHandle(hwnd)
        for e in _snapshot(win, fresh=True):
            if e.type == "TabItem" and name in e.name.lower():
                focus(hwnd)
                click_at(e.x, e.y)
                return True
    return False


_APPS = {
    "edge": "msedge",
    "microsoft edge": "msedge",
    "chrome": "chrome",
    "file explorer": "explorer",
    "explorer": "explorer",
    "settings": "systemsettings",
    "vs code": "code",
    "vscode": "code",
    "calculator": "calculatorapp",
    "notepad": "notepad",
    "terminal": "windowsterminal",
}


# Enumerating windows through UI Automation took ~4 s per call here; the plain
# Win32 window list is milliseconds. Matches remembered per app name.
_HWNDS: dict[str, int] = {}


@functools.lru_cache(maxsize=64)
def _automated(pid: int) -> bool:
    """A browser Jocasta drives itself (Playwright starts it with a debugging pipe)."""
    try:
        return "--remote-debugging-pipe" in " ".join(psutil.Process(pid).cmdline())
    except psutil.Error:
        return False


def _windows(exes: set[str]) -> list[int]:
    """The user's visible, not minimised windows of these programs (not Jocasta's own)."""
    out: list[int] = []
    if not _WIN:
        return out

    @ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    def each(hwnd: int, _lp: int) -> bool:
        if (
            _user32.IsWindowVisible(hwnd)
            and not _user32.IsIconic(hwnd)
            and _user32.GetWindowTextLengthW(hwnd)
        ):
            pid = w.DWORD()
            _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            try:
                exe = psutil.Process(pid.value).name().lower().removesuffix(".exe")
            except psutil.Error:
                return True
            if exe in exes and not _automated(pid.value):
                out.append(hwnd)
        return True

    _user32.EnumWindows(each, 0)
    return out


def _find_hwnd(want: str, alias: str, min_rank: int = 1) -> int | None:
    if not _WIN:
        return None
    cached = _HWNDS.get(want) if min_rank == 1 else None
    if cached and _user32.IsWindow(cached) and _user32.IsWindowVisible(cached):
        return cached
    fg = _user32.GetForegroundWindow()
    exes: dict[int, str] = {}
    best: list[tuple[int, int]] = []  # (rank, hwnd)

    @ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    def each(hwnd: int, _lp: int) -> bool:
        n = _user32.GetWindowTextLengthW(hwnd)
        if not n or not _user32.IsWindowVisible(hwnd):
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        _user32.GetWindowTextW(hwnd, buf, n + 1)
        pid = w.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value not in exes:
            try:
                exes[pid.value] = (
                    psutil.Process(pid.value).name().lower().removesuffix(".exe")
                )
            except psutil.Error:
                exes[pid.value] = ""
        exe = exes[pid.value]
        if buf.value in _HUD_TITLES or _automated(pid.value):
            return True  # Jocasta's own HUD window or its own browser, never "the user's Edge"
        # UWP apps (Calculator, Settings) live in an ApplicationFrameHost window
        # titled with the app's name, so the title match covers them.
        # The app itself beats a window that only mentions it in its title (a browser
        # tab "calculator - Search" is not Calculator), and its main window beats its
        # helpers (Calculator's process also owns a "PopupHost" window). The one in
        # front breaks ties. 4: the process and the title, 3: the exact title,
        # 2: the process only, 1: only the title mentions it.
        title = buf.value.lower()
        exe_hit = exe == alias or bool(alias and alias in exe)
        rank = (
            4
            if exe_hit and want in title
            else 3
            if title == want
            else 2
            if exe_hit
            else 1
            if want in title
            else 0
        )
        if rank >= min_rank and (
            not best or rank > best[0][0] or (rank == best[0][0] and hwnd == fg)
        ):
            best[:] = [(rank, hwnd)]
        return True

    _user32.EnumWindows(each, 0)
    if best:
        if min_rank == 1:
            _HWNDS[want] = best[0][1]
        return best[0][1]
    return None


_CLICKABLE = {
    "ButtonControl",
    "HyperlinkControl",
    "MenuItemControl",
    "TabItemControl",
    "ListItemControl",
    "CheckBoxControl",
    "RadioButtonControl",
    "TreeItemControl",
    "SplitButtonControl",
    "EditControl",
    "ComboBoxControl",
    "DocumentControl",
}


class _El(NamedTuple):
    name: str
    type: str
    x: int  # screen point to click (centre of the control)
    y: int
    password: bool
    w: int = 0  # size, for the numbered tag drawn in its corner
    h: int = 0


# A window is read in ONE cached UI Automation call (only the controls a screen
# reader can reach, only what's on screen) instead of one COM call per node:
# 3.3 s -> 0.1 s on a Facebook page. Reused for 15 s.
# ponytail: positions can go stale if the window moves within those 15 s; a name
# that isn't found, or a numbered item that moved, triggers a fresh read.
_CACHE: dict[int, tuple[float, list[_El]]] = {}
_TTL_S = 15
# Name, ControlType, BoundingRectangle, IsOffscreen, IsPassword, LocalizedControlType
_PROPS = (30005, 30003, 30001, 30022, 30019, 30004)


def _snapshot(win: Any, fresh: bool = False, unnamed: bool = False) -> list[_El]:
    """The window's items, page first. *unnamed* also keeps clickable controls with no
    name (icon buttons) for the marks drawn on a screenshot; that read isn't cached."""
    from uiautomation import uiautomation as U

    hwnd, now = win.NativeWindowHandle, time.monotonic()
    hit = _CACHE.get(hwnd)
    if hit and not fresh and not unnamed and now - hit[0] < _TTL_S:
        return hit[1]
    iu = U._AutomationClient.instance().IUIAutomation
    req = iu.CreateCacheRequest()
    for prop in _PROPS:
        req.AddProperty(prop)
    req.TreeScope = 7  # the element and everything under it
    # Raw view: the control view hides Edge's own address bar and Back/Forward.
    req.TreeFilter = iu.CreateAndCondition(
        iu.RawViewCondition, iu.CreatePropertyCondition(30022, False)
    )
    # Edge calls a long page's far-down links "not offscreen": keep what's in the window.
    box = win.BoundingRectangle
    # A browser's page itself isn't a target: clicking its middle hits whatever is
    # there, and as item #1 a small model took it for "the first result".
    browser = win.ClassName == "Chrome_WidgetWin_1"
    els: list[_El] = []
    web: list[_El] = []  # a browser's web page: its links come before tabs and toolbars
    try:  # a window closing mid-read raises a COM error: keep what was read
        stack = [(win.Element.BuildUpdatedCache(req), False)]
        while stack and len(els) + len(web) < 400:
            e, in_page = stack.pop()
            kind = U.ControlTypeNames.get(e.CachedControlType, "")
            r = e.CachedBoundingRectangle
            on_screen = (
                r.right > r.left
                and r.bottom > r.top
                and box.left <= (r.left + r.right) // 2 <= box.right
                and box.top <= (r.top + r.bottom) // 2 <= box.bottom
            )
            in_page = in_page or (kind == "DocumentControl" and on_screen)
            name, local = e.CachedName or "", e.CachedLocalizedControlType or ""
            if (
                not name
                and kind == "GroupControl"
                and re.search(r"video|audio", local, re.I)
            ):
                # A video has no name; clicking it plays or pauses (Facebook, YouTube).
                name = local[:1].upper() + local[1:]
            # Headings mark the page's sections ("Results", "Comments"), so "the first
            # result" means the first link after the Results heading, not above it.
            heading = kind == "TextControl" and local == "heading"
            into = web if in_page else els
            if (
                (name or (unnamed and kind in _CLICKABLE))
                and on_screen
                and (kind in _CLICKABLE or heading or name != e.CachedName)
                and not (browser and kind == "DocumentControl")
            ):
                el = _El(
                    name,
                    "Heading" if heading else kind.removesuffix("Control"),
                    (r.left + r.right) // 2,
                    (r.top + r.bottom) // 2,
                    kind == "EditControl" and bool(e.CachedIsPassword),
                    r.right - r.left,
                    r.bottom - r.top,
                )
                if not name or not (into and into[-1].name == name):
                    into.append(el)
                elif (
                    not heading
                ):  # a list item or heading, then its own link: keep the link
                    into[-1] = el
            kids = e.GetCachedChildren()
            if kids:  # reversed onto the stack, so children come out in page order
                stack += [
                    (kids.GetElement(i), in_page)
                    for i in range(kids.Length - 1, -1, -1)
                ]
    except Exception:  # noqa: BLE001, S110 - partial is better than nothing
        pass
    els = web + els
    if not unnamed:
        _CACHE[hwnd] = (now, els)
    return els


def _texts(win: Any, limit: int = 15) -> list[str]:
    """Short text the window shows (Calculator's "Display is 42", a dialog's message):
    the controls list only has things to click, so results would be invisible."""
    import uiautomation as auto

    if (
        win.ClassName == "Chrome_WidgetWin_1"
    ):  # a browser page: the browser tools read it
        return []
    out: list[str] = []
    # ponytail: an uncached walk, capped at 400 controls; cache it if big windows lag
    for n, (c, _depth) in enumerate(auto.WalkControl(win, maxDepth=15)):
        if n > 400 or len(out) >= limit:
            break
        name = (c.Name or "").strip()
        if (
            c.ControlTypeName == "TextControl"
            and len(name) <= 120
            and any(ch.isalnum() for ch in name)  # not an icon glyph
            and name not in out
        ):
            out.append(name)
    return out


def _elements(win: Any, limit: int = 120) -> list[_El]:
    return _snapshot(win, fresh=True)[:limit]


# What desktop_elements last showed the model per window: "#12" means this list.
_SHOWN: dict[int, list[_El]] = {}


def _numbered(win: Any, n: Any) -> tuple[_El | None, str]:
    """Item #n as last shown, re-read now: refused (stale) if it moved or went away."""
    shown = _SHOWN.get(win.NativeWindowHandle) or []
    if not isinstance(n, int) or not 1 <= n <= len(shown):
        return (
            None,
            f"There is no item #{n}. Call desktop_elements to see the numbered list.",
        )
    was = shown[n - 1]
    now = next(
        (
            e
            for e in _snapshot(win, fresh=True)
            if (e.name, e.type) == (was.name, was.type)
            and abs(e.x - was.x) <= 12
            and abs(e.y - was.y) <= 12
        ),
        None,
    )
    if now is None:
        return None, (
            f"#{n} “{was.name}” is no longer there: the page changed. "
            "Call desktop_elements again and use the new numbers."
        )
    return now, ""


_POINT = (
    "Small numbered red tags mark the clickable things in this screenshot of a window. "
    'Which tag number is on: "{t}"? Reply with only the number, or NONE if it isn\'t there.'
)


def _locate(win: Any, target: str) -> tuple[int, int] | None:
    """Screen point of a described target, by sight. Free vision models can't place
    pixels (1-3 of 12 hits) but can read a number: so every clickable control Windows
    knows, named or not, gets a numbered tag on the screenshot ("set of marks") and the
    model names the tag. Only this window's picture is sent, never logged."""
    import base64
    import io

    from PIL import ImageDraw, ImageFont

    from jocasta.server import vision_mode

    r = win.BoundingRectangle
    sw, sh = _user32.GetSystemMetrics(0), _user32.GetSystemMetrics(1)
    box = (max(r.left, 0), max(r.top, 0), min(r.right, sw), min(r.bottom, sh))
    marks = [
        e for e in _snapshot(win, fresh=True, unnamed=True) if e.type != "Heading"
    ][:150]
    focus(
        win.NativeWindowHandle
    )  # the picture is of the screen: another app may cover it
    CURSOR["hidden"] = True  # Pilot's cursor must not be in the picture
    time.sleep(0.3)
    try:
        img = grab_screen(bbox=box).convert("RGB")
    finally:
        CURSOR["hidden"] = False
    draw, font = ImageDraw.Draw(img), ImageFont.load_default(size=15)
    for n, e in enumerate(marks, 1):
        # in the control's top-left corner: a tag on its centre hid small icons (the
        # bell became "Account menu" 3/3)
        x, y = e.x - e.w // 2 - box[0], e.y - e.h // 2 - box[1]
        tw = draw.textlength(str(n), font=font)
        draw.rectangle((x, y, x + tw + 4, y + 16), fill=(220, 0, 0))
        draw.text((x + 2, y), str(n), fill="white", font=font)
    k = min(1.0, 1600 / img.width)  # ponytail: 1600 px keeps the tags readable
    if k < 1:
        img = img.resize((round(img.width * k), round(img.height * k)))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    said = vision_mode.look(
        base64.b64encode(buf.getvalue()).decode(),
        target,
        prompt=_POINT.format(t=target),
        local=False,
        prefer="nano-omni",  # read the right tag 9/12 on real pages; Super VL 3/12
    )
    m = re.search(r"\d+", said or "")
    if not m or not 1 <= int(m[0]) <= len(marks):
        return None
    hit = marks[int(m[0]) - 1]
    return hit.x, hit.y


def _point(win: Any, app: str, args: dict[str, Any]) -> Any:
    """Find a described target by sight and click it, like Open Skydive's point command."""
    target = str(args.get("target", "")).strip()[:200]
    if not target:
        return "Say what to click."
    if any(e.password for e in _snapshot(win, fresh=True)):
        return "A password field is on screen, so I won't send a picture of it. Click it yourself."
    at = _locate(win, target)
    if at is None:
        return f"I looked but couldn't see “{target}” in {win.Name}."
    payload = {
        "name": target,
        "app": app,
        "at": list(at),
        "double": bool(args.get("double")),
        "right": bool(args.get("right")),
    }
    if _RISKY.search(target):
        return {
            "confirm": f"I'm about to click “{target}” in {win.Name}. That may delete, send, buy, "
            "install or change something. Say yes to click it, or cancel.",
            "action": "click",
            "args": payload,
        }
    return execute("click", payload)


def _dialogs(win: Any) -> set[str]:
    """Names of the windows open over *win* (a file picker, a prompt)."""
    try:
        return {
            c.Name for c in win.GetChildren() if c.ControlTypeName == "WindowControl"
        }
    except Exception:  # noqa: BLE001 - the window is closing
        return set()


def shown_name(app: str, n: Any) -> str:
    """The name of item #n as last listed for *app* (for logs and tests)."""
    if not _WIN:
        return ""
    import uiautomation as auto

    with auto.UIAutomationInitializerInThread():
        win = _window(app)
        shown = _SHOWN.get(win.NativeWindowHandle, []) if win else []
    return shown[n - 1].name if isinstance(n, int) and 1 <= n <= len(shown) else ""


def _find(win: Any, name: str) -> _El | None:
    want = name.lower().strip()
    for fresh in (False, True):
        exact = partial = None
        for el in _snapshot(win, fresh=fresh):
            label = el.name.lower().strip()
            if label == want:
                exact = el
                break
            if want in label and (partial is None or len(label) < len(partial.name)):
                partial = el  # the tightest match: a link, not the list holding it
        # A partial match only from a fresh read: a saved list from before the last
        # click still says "Unmute" when the user now wants "Mute".
        if exact or (partial and fresh):
            return exact or partial
    return None


# -- tools -------------------------------------------------------------------------


def run(name: str, args: dict[str, Any], said: str) -> Any:
    if not _WIN:
        return _run_linux(name, args, said)
    import uiautomation as auto

    with auto.UIAutomationInitializerInThread():
        app = str(args.get("app", "") or "")
        if name == "desktop_keys":
            combo = str(args.get("keys", "")).strip().lower().replace(" ", "")
            if _is_risky_combo(combo):
                return {
                    "confirm": f"I'm about to press {combo} in {app or 'the active window'}. That can close or delete "
                    "things. Say yes to press it, or cancel.",
                    "action": "keys",
                    "args": {"keys": combo, "app": app},
                }
            return execute("keys", {"keys": combo, "app": app})

        win = _window(app)
        if win is None:
            return f"I can't see a window for {app}. Is it open?"

        if name == "desktop_elements":
            shown = _SHOWN[win.NativeWindowHandle] = _elements(win)
            items = [f"#{i} {e.type} {e.name[:60]}" for i, e in enumerate(shown, 1)]
            page = {"window": win.Name, "elements": items}
            if texts := _texts(win):
                page["text"] = texts
            return {"page": page}  # untrusted, like a web page

        if name == "desktop_click":
            if args.get("id") is not None:
                ctrl, why = _numbered(win, args["id"])
                if ctrl is None:
                    return why
                target = ctrl.name
            else:
                target = str(args.get("name", "")).strip()[:100]
                ctrl = _find(win, target) if target else None
            if ctrl is None:
                return (
                    f"I couldn't find “{target}” in {win.Name}. Try desktop_elements to see "
                    "what's there, or desktop_point to find it by sight."
                )
            payload = {
                "name": ctrl.name,
                "app": app,
                "double": bool(args.get("double")),
                "right": bool(args.get("right")),
            }
            # A text box named "Post body" only takes typing; buttons and links act.
            if ctrl.type not in _TEXT_BOXES and _RISKY.search(ctrl.name or target):
                return {
                    "confirm": f"I'm about to click “{ctrl.name}” in {win.Name}. That may delete, send, buy, install "
                    "or change something. Say yes to click it, or cancel.",
                    "action": "click",
                    "args": payload,
                }
            aim(ctrl)
            return execute("click", {**payload, "at": [ctrl.x, ctrl.y]})  # this one

        if name == "desktop_point":
            return _point(win, app, args)

        if name == "desktop_type":
            text, field = (
                str(args.get("text", ""))[:2000],
                str(args.get("field", "") or "").strip(),
            )
            if re.search(r"pass(word|code)|\bpin\b|otp|cvv|card number", field, re.I):
                return "I don't type passwords, PINs, codes or card numbers. Please type that yourself."
            if args.get("id") is not None:
                ctrl, why = _numbered(win, args["id"])
                if ctrl is None:
                    return why
                field = ctrl.name
            elif field:
                ctrl = _find(win, field)
            if field:
                if ctrl is None:
                    return f"I couldn't find a field called {field} in {win.Name}."
                if ctrl.password:
                    return "That's a password field, so I won't type into it. Please type it yourself."
                focus(win.NativeWindowHandle)
                aim(ctrl)
                click_at(ctrl.x, ctrl.y)
            elif not focus(win.NativeWindowHandle):
                return f"Windows wouldn't let me focus {win.Name}."
            focused = auto.GetFocusedControl()
            if focused is not None and getattr(focused, "IsPassword", False):
                return "The focused field is a password field, so I won't type into it."
            if GLIDE and not field and focused is not None:  # Pilot: fly to the field
                r = focused.BoundingRectangle
                if r.right > r.left:
                    el = _El(
                        "",
                        "",
                        (r.left + r.right) // 2,
                        (r.top + r.bottom) // 2,
                        False,
                        r.right - r.left,
                        r.bottom - r.top,
                    )
                    aim(el)
                    _glide(el.x, el.y)
            type_text(text)
            return f"Typed into {field or win.Name}."

    return f"Unknown desktop tool {name}"


def execute(action: str, args: dict[str, Any]) -> str:
    if not _WIN:
        return _execute_linux(action, args)
    import uiautomation as auto

    with auto.UIAutomationInitializerInThread():
        win = _window(args.get("app", ""))
        if action == "keys":
            if win is not None and not focus(win.NativeWindowHandle):
                return f"Windows wouldn't let me focus {win.Name}."
            press(args["keys"])
            return f"Pressed {args['keys']}" + (
                f" in {win.Name}." if win is not None else "."
            )
        if action == "click":
            if win is None:
                return "That window is gone."
            if args.get("at"):  # just checked: the very item asked for, not a namesake
                ctrl = _El(args["name"], "", *args["at"], False)
            else:  # after a "yes": find it again, it may have moved
                ctrl = _find(win, args["name"])
            if ctrl is None:
                return f"“{args['name']}” is no longer there."
            # Pilot mode (GLIDE) reads the screen again itself: no checking here,
            # which took ~0.8 s a click.
            before = [] if GLIDE else [e.name for e in _snapshot(win)]
            dialogs = _dialogs(win)
            focus(win.NativeWindowHandle)
            click_at(
                ctrl.x,
                ctrl.y,
                double=args.get("double", False),
                right=args.get("right", False),
            )
            # Say whether it worked, so the brain doesn't report "done" on a click
            # that did nothing. Look a few times: GitHub swaps pages after ~1-2 s.
            # ponytail: a page slower than 2.5 s reads as unchanged.
            changed = False
            for _ in range(0 if GLIDE else 5):
                time.sleep(0.5)
                changed = [e.name for e in _snapshot(win, fresh=True)] != before
                if changed:
                    break
            new = _dialogs(win) - dialogs
            if new:  # e.g. Facebook's "Reel" opens Windows' file picker over the page
                return (
                    f"Clicked “{ctrl.name}”; a window “{sorted(new)[0]}” opened over the page. If "
                    "the user didn't ask for that, close it with desktop_keys esc."
                )
            if GLIDE:
                return f"Clicked “{ctrl.name}” in {win.Name}."
            return f"Clicked “{ctrl.name}” in {win.Name}" + (
                "; the page changed. If that was all the user asked, stop and say so."
                if changed
                else ", but nothing on the page changed."
            )
    return f"Unknown desktop action {action}"


# -- Linux (Fedora GNOME/Wayland, X11) ---------------------------------------------
#
# Wayland gives no app a view of other apps' windows, nor a way to inject input into
# them, by design. What does work on Fedora:
# - ydotool: kernel uinput, so every compositor (GNOME included). Needs its daemon:
#   `sudo dnf install ydotool && sudo systemctl enable --now ydotool`.
# - wtype: the virtual-keyboard protocol of wlroots compositors (Sway, Hyprland);
#   GNOME's Mutter doesn't offer it, so it only types, and only there.
# - xdotool: X11 sessions (under Wayland it only reaches XWayland windows: skipped).


class LinuxInputError(RuntimeError):
    """No input tool could do it; the message says what to install or enable."""


class ScreenCaptureError(RuntimeError):
    """No screenshot tool worked; the message lists what was tried."""


_INPUT_HELP = (
    "Wayland doesn't let apps press keys or move the mouse in other apps directly. "
    "Install ydotool and start its service (sudo dnf install ydotool && "
    "systemctl --user enable --now ydotool), or use an X11 session with xdotool."
)
_TREE_HELP = (
    "On Linux I can't read the buttons and fields inside {where} yet: Wayland has no "
    "equivalent of Windows UI Automation for me to use. I can still press keys "
    "(desktop_keys) and type into the field you clicked (desktop_type), or drive web "
    "pages with the browser tools."
)

# Linux input event codes (linux/input-event-codes.h), for ydotool 1.x `key`.
_EVDEV: dict[str, int] = {
    "esc": 1,
    "escape": 1,
    "backspace": 14,
    "tab": 15,
    "enter": 28,
    "return": 28,
    "ctrl": 29,
    "control": 29,
    "shift": 42,
    "alt": 56,
    "space": 57,
    "printscreen": 99,
    "home": 102,
    "up": 103,
    "pageup": 104,
    "left": 105,
    "right": 106,
    "end": 107,
    "down": 108,
    "pagedown": 109,
    "insert": 110,
    "delete": 111,
    "del": 111,
    "win": 125,
    "super": 125,
    "meta": 125,
    "f11": 87,
    "f12": 88,
}
_EVDEV.update({f"f{i}": 58 + i for i in range(1, 11)})
_EVDEV.update({d: 2 + i for i, d in enumerate("1234567890")})
for _row, _first in (("qwertyuiop", 16), ("asdfghjkl", 30), ("zxcvbnm", 44)):
    _EVDEV.update({ch: _first + i for i, ch in enumerate(_row)})

# X keysym names, shared by xdotool and wtype.
_KEYSYM: dict[str, str] = {
    "ctrl": "ctrl",
    "control": "ctrl",
    "shift": "shift",
    "alt": "alt",
    "win": "super",
    "super": "super",
    "meta": "super",
    "enter": "Return",
    "return": "Return",
    "esc": "Escape",
    "escape": "Escape",
    "tab": "Tab",
    "space": "space",
    "backspace": "BackSpace",
    "delete": "Delete",
    "del": "Delete",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "pageup": "Prior",
    "pagedown": "Next",
    "home": "Home",
    "end": "End",
    "insert": "Insert",
    "printscreen": "Print",
}
_KEYSYM.update({f"f{i}": f"F{i}" for i in range(1, 13)})
_MODIFIERS = {"ctrl", "shift", "alt", "super"}
_WTYPE_MOD = {"ctrl": "ctrl", "shift": "shift", "alt": "alt", "super": "logo"}


def _session() -> str:
    """'wayland', 'x11' or 'tty' for the desktop session this process runs in."""
    kind = os.environ.get("XDG_SESSION_TYPE", "").lower()
    if os.environ.get("WAYLAND_DISPLAY") or kind == "wayland":
        return "wayland"
    if os.environ.get("DISPLAY") or kind == "x11":
        return "x11"
    return "tty"


def _input_tools(pointer: bool = False) -> list[str]:
    """Installed input tools that can work in this session, best first."""
    session = _session()
    order = ["ydotool"]
    if session == "wayland" and not pointer:
        order.append("wtype")  # keyboard only, and only on wlroots compositors
    if session == "x11":
        order.append("xdotool")
    return [t for t in order if shutil.which(t)]


def _parse_combo(combo: str) -> list[str]:
    """'Ctrl+Shift+I' -> ['ctrl', 'shift', 'i'], refusing keys we can't name."""
    keys = [k.strip().lower() for k in combo.split("+") if k.strip()]
    if not keys:
        raise ValueError("No key given")
    for k in keys:
        if k not in _EVDEV:  # every named key and a-z / 0-9 have an event code
            raise ValueError(f"Unknown key: {k}")
    return keys


def _key_commands(tool: str, keys: list[str]) -> list[list[str]]:
    if tool == "ydotool":
        codes = [_EVDEV[k] for k in keys]
        return [
            ["ydotool", "key"]
            + [f"{c}:1" for c in codes]
            + [f"{c}:0" for c in reversed(codes)]
        ]
    syms = [_KEYSYM.get(k, k) for k in keys]
    if tool == "xdotool":
        return [["xdotool", "key", "--clearmodifiers", "+".join(syms)]]
    # wtype: modifiers held with -M/-m, the rest pressed with -k
    mods = [s for s in syms[:-1] if s in _MODIFIERS] if len(syms) > 1 else []
    rest = [s for s in syms if s not in mods]
    cmd = ["wtype"]
    for m in mods:
        cmd += ["-M", _WTYPE_MOD[m]]
    for s in rest:
        cmd += ["-k", s]
    for m in reversed(mods):
        cmd += ["-m", _WTYPE_MOD[m]]
    return [cmd]


def _click_commands(
    tool: str, x: int, y: int, double: bool, right: bool
) -> list[list[str]]:
    if tool == "ydotool":
        # 0xC0 / 0xC1: left / right button, down then up
        button = "0xC1" if right else "0xC0"
        return [["ydotool", "mousemove", "--absolute", "-x", str(x), "-y", str(y)]] + [
            ["ydotool", "click", button]
        ] * (2 if double else 1)
    return [
        ["xdotool", "mousemove", str(x), str(y), "click"]
        + (["--repeat", "2"] if double else [])
        + ["3" if right else "1"]
    ]


def _type_commands(tool: str) -> list[str]:
    """The text goes in on stdin, so it never shows up in the process list."""
    return {
        "ydotool": ["ydotool", "type", "--file", "-"],
        "wtype": ["wtype", "-"],
        "xdotool": ["xdotool", "type", "--delay", "5", "--file", "-"],
    }[tool]


def _tool_env(tool: str) -> dict[str, str] | None:
    """Pass YDOTOOL_SOCKET when ydotoold uses XDG_RUNTIME_DIR instead of /tmp."""
    if tool != "ydotool" or os.environ.get("YDOTOOL_SOCKET"):
        return None
    xdg_sock = Path(os.environ.get("XDG_RUNTIME_DIR", "")) / ".ydotool_socket"
    if not Path("/tmp/.ydotool_socket").exists() and xdg_sock.exists():
        return {**os.environ, "YDOTOOL_SOCKET": str(xdg_sock)}
    return None


def _linux_input(
    kind: str,
    *,
    keys: str = "",
    text: str = "",
    x: int = 0,
    y: int = 0,
    double: bool = False,
    right: bool = False,
) -> str:
    """Press keys / click / type with the first input tool that works; returns its
    name. Raises ValueError for an unknown key, LinuxInputError when none works."""
    parsed = _parse_combo(keys) if kind == "keys" else []
    tools = _input_tools(pointer=kind == "click")
    errors: list[str] = []
    for tool in tools:
        if kind == "keys":
            steps = [(cmd, None) for cmd in _key_commands(tool, parsed)]
        elif kind == "click":
            steps = [(cmd, None) for cmd in _click_commands(tool, x, y, double, right)]
        else:
            steps = [(_type_commands(tool), text)]
        env = _tool_env(tool)
        try:
            for cmd, stdin in steps:
                r = subprocess.run(  # fixed argv, no shell
                    cmd,
                    input=stdin,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    env=env,
                )
                if r.returncode:
                    raise OSError(
                        (r.stderr or r.stdout).strip()[:200] or f"exit {r.returncode}"
                    )
            return tool
        except (OSError, subprocess.TimeoutExpired) as exc:
            errors.append(f"{tool}: {exc}")
    tried = f" Tried {'; '.join(errors)}." if errors else ""
    raise LinuxInputError(
        f"I couldn't {'click' if kind == 'click' else 'press keys' if kind == 'keys' else 'type'} on this desktop.{tried} {_INPUT_HELP}"
    )


def _capture_commands(path: Path) -> list[list[str]]:
    return [
        ["gnome-screenshot", "-f", str(path)],  # GNOME
        ["grim", str(path)],  # wlroots compositors (Sway, Hyprland)
        ["spectacle", "-b", "-n", "-f", "-o", str(path)],  # KDE Plasma
    ]


def capture_screen_file(path: Path) -> str:
    """Save a full-screen PNG to *path* on Linux using gnome-screenshot, grim or
    spectacle, returning the tool name. Raises ScreenCaptureError if none works."""
    errors: list[str] = []
    for cmd in _capture_commands(path):
        if not shutil.which(cmd[0]):
            continue
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.TimeoutExpired) as exc:
            errors.append(f"{cmd[0]}: {exc}")
            continue
        if r.returncode == 0 and path.is_file() and path.stat().st_size > 0:
            return cmd[0]
        errors.append(f"{cmd[0]}: {(r.stderr or '').strip()[:120] or 'no image'}")
    raise ScreenCaptureError(
        "I couldn't take a screenshot. Install gnome-screenshot (GNOME), grim "
        "(Sway/Hyprland) or spectacle (KDE). Tried: "
        + ("; ".join(errors) or "nothing installed")
    )


def grab_screen(bbox: tuple[int, int, int, int] | None = None) -> Any:
    """A screenshot (PIL image) of the whole screen, or of *bbox* (left, top, right,
    bottom). Windows: ImageGrab. Linux: gnome-screenshot, grim or spectacle, then
    Pillow's own grabber (X11). Raises ScreenCaptureError if nothing works."""
    try:
        from PIL import Image, ImageGrab
    except ImportError as exc:
        raise ScreenCaptureError(
            "Pillow (PIL) is required for image screenshots; install with `uv sync --extra jocasta-desktop`."
        ) from exc

    if _WIN:
        return ImageGrab.grab(bbox=bbox)
    shot_err: ScreenCaptureError | None = None
    with tempfile.TemporaryDirectory(prefix="jocasta-shot-") as tmp:
        path = Path(tmp) / "screen.png"
        try:
            capture_screen_file(path)
            with Image.open(path) as im:
                img = im.convert("RGB")
            return img.crop(bbox) if bbox else img
        except ScreenCaptureError as exc:
            shot_err = exc
    try:
        return ImageGrab.grab(bbox=bbox)
    except Exception as exc:  # noqa: BLE001 - Pillow raises OSError or others per backend
        base = str(shot_err) if shot_err else "I couldn't take a screenshot."
        raise ScreenCaptureError(f"{base}; Pillow: {exc}") from exc


def _run_linux(name: str, args: dict[str, Any], said: str) -> Any:
    """The desktop tools on Linux: keys and typing work, control reading doesn't."""
    app = str(args.get("app", "") or "")
    if name == "desktop_keys":
        combo = str(args.get("keys", "")).strip().lower().replace(" ", "")
        if _is_risky_combo(combo):
            return {
                "confirm": f"I'm about to press {combo} in the active window. That can close or delete "
                "things. Say yes to press it, or cancel.",
                "action": "keys",
                "args": {"keys": combo, "app": app},
            }
        return _execute_linux("keys", {"keys": combo, "app": app})
    if name == "desktop_type":
        text = str(args.get("text", ""))[:2000]
        field = str(args.get("field", "") or "").strip()
        if re.search(r"pass(word|code)|\bpin\b|otp|cvv|card number", field, re.I):
            return "I don't type passwords, PINs, codes or card numbers. Please type that yourself."
        if args.get("id") is not None or field:
            return _TREE_HELP.format(where=app or "that window") + (
                " Click into the field yourself, then ask me to type."
            )
        # Windows refuses a focused password box; Linux can't tell, so ask first.
        return {
            "confirm": f"I'm about to type “{text[:80]}” into whatever field has focus. On Linux "
            "I can't check whether it's a password field. Say yes to type it, or cancel.",
            "action": "type",
            "args": {"text": text, "app": app},
        }
    if name in ("desktop_elements", "desktop_click", "desktop_point"):
        return _TREE_HELP.format(where=app or "the active window")
    return f"Unknown desktop tool {name}"


def _execute_linux(action: str, args: dict[str, Any]) -> str:
    where = " in the active window"  # Wayland can't bring a named app forward
    try:
        if action == "keys":
            press(args["keys"])
            return f"Pressed {args['keys']}{where}."
        if action == "type":
            type_text(str(args.get("text", ""))[:2000])
            return f"Typed{where}."
        if action == "click":
            if not args.get("at"):
                return _TREE_HELP.format(where=args.get("app") or "the active window")
            x, y = args["at"][:2]
            click_at(
                int(x),
                int(y),
                double=bool(args.get("double")),
                right=bool(args.get("right")),
            )
            return f"Clicked at {int(x)}, {int(y)}."
    except ValueError as exc:  # an unknown key name
        return str(exc)
    except LinuxInputError as exc:
        return str(exc)
    return f"Unknown desktop action {action}"


if __name__ == "__main__":  # read-only self-check: what's in the active window?
    if not _WIN:
        print("session:", _session(), "input tools:", _input_tools())
        print(
            "press parse:",
            _parse_combo("ctrl+shift+i"),
            "risky alt+f4:",
            "alt+f4" in _RISKY_KEYS,
        )
        sys.exit(0)
    import uiautomation as auto

    with auto.UIAutomationInitializerInThread():
        win = _window("")
        print("active window:", win.Name if win else None)
        print([e.name for e in _elements(win, 15)] if win else [])
        print(
            "press parse:",
            [k for k in ("f12", "ctrl+shift+i", "alt+f4")],
            "risky alt+f4:",
            "alt+f4" in _RISKY_KEYS,
        )
