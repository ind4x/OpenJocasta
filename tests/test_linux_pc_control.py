"""Unit tests for Fedora Linux ports of pc_control, assistant_tools, and app_tracker.

All subprocess/system calls are mocked so the suite is deterministic, fast, and
safe to run anywhere (including headless CI without D-Bus/PipeWire/Wayland).
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from jocasta.server import app_tracker, assistant_tools, pc_control

# -- helpers -------------------------------------------------------------------


def _proc(
    name: str,
    pid: int = 12345,
    username: str = "tester",
    rss: int = 100 * 2**20,
) -> SimpleNamespace:
    closed = []

    def terminate():
        closed.append(pid)

    return SimpleNamespace(
        pid=pid,
        info={
            "name": name,
            "username": username,
            "memory_info": SimpleNamespace(rss=rss),
        },
        terminate=terminate,
        _terminated=closed,
    )


def _completed(
    returncode: int = 0, stdout: str = "", stderr: str = ""
) -> SimpleNamespace:
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


@pytest.fixture
def linux_env(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    # Ensure os.startfile is absent so Linux open_app path is exercised.
    if hasattr(os, "startfile"):
        monkeypatch.delattr(os, "startfile", raising=False)


# ==============================================================================
# pc_control.py
# ==============================================================================


class TestPcControlProtectedProcesses:
    @pytest.mark.parametrize(
        "proc_name",
        [
            "systemd",
            "systemd-journald",
            "init",
            "gnome-shell",
            "gnome-session-b",
            "pipewire",
            "pipewire-pulse",
            "wireplumber",
            "dbus-daemon",
            "dbus-broker",
            "Xwayland",
            "mutter",
            "gsd-media-keys",
            "gvfsd",
            "xdg-desktop-portal",
            "python3",
            "python3.12",
            "jocasta",
            "openjocasta",
            "ollama",
        ],
    )
    def test_protected_linux_processes_cannot_be_closed(
        self, linux_env, monkeypatch, proc_name
    ):
        monkeypatch.setattr(pc_control, "_current_user", lambda: "tester")
        monkeypatch.setattr(
            pc_control.psutil,
            "process_iter",
            lambda attrs: [_proc(proc_name, pid=9999, username="tester")],
        )
        assert pc_control._match_processes(proc_name) == []
        msg = pc_control.run("close_app", {"name": proc_name}, f"close {proc_name}")
        assert isinstance(msg, str) and "protected" in msg.lower()

    def test_skips_other_users_and_self_pid(self, linux_env, monkeypatch):
        monkeypatch.setattr(pc_control, "_current_user", lambda: "tester")
        procs = [
            _proc("firefox", pid=os.getpid(), username="tester"),
            _proc("firefox", pid=os.getppid(), username="tester"),
            _proc("firefox", pid=8888, username="otheruser"),
            _proc("firefox", pid=7777, username="tester"),
        ]
        monkeypatch.setattr(pc_control.psutil, "process_iter", lambda attrs: procs)
        matched = pc_control._match_processes("firefox")
        assert [p.pid for p in matched] == [7777]

    def test_close_app_requires_confirmation_then_terminates(
        self, linux_env, monkeypatch
    ):
        monkeypatch.setattr(pc_control, "_current_user", lambda: "tester")
        target_proc = _proc("firefox", pid=4321, username="tester")
        monkeypatch.setattr(
            pc_control.psutil, "process_iter", lambda attrs: [target_proc]
        )
        monkeypatch.setattr(
            pc_control.psutil, "wait_procs", lambda ps, timeout=5: (ps, [])
        )

        draft = pc_control.run("close_app", {"name": "browser"}, "close browser")
        assert isinstance(draft, dict)
        assert draft["action"] == "close_app"
        assert "confirm" in draft
        assert target_proc._terminated == []  # not killed before confirmation

        res = pc_control.execute(draft["action"], draft["args"])
        assert target_proc._terminated == [4321]
        assert "Closed" in res


class TestPcControlAppDiscoveryAndLaunch:
    def _write_desktop(
        self,
        directory: Path,
        filename: str,
        name: str,
        exec_cmd: str,
        extra: str = "",
    ) -> Path:
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / filename
        path.write_text(
            "[Desktop Entry]\nType=Application\n"
            f"Name={name}\nExec={exec_cmd}\n{extra}\n",
            encoding="utf-8",
        )
        return path

    def test_desktop_discovery_user_override_and_filters(
        self, linux_env, tmp_path, monkeypatch
    ):
        user_apps = tmp_path / "user_apps"
        sys_apps = tmp_path / "sys_apps"
        self._write_desktop(
            sys_apps, "org.gnome.Nautilus.desktop", "Files", "nautilus %U"
        )
        self._write_desktop(
            user_apps, "org.gnome.Nautilus.desktop", "My Files", "nautilus --new-window"
        )
        self._write_desktop(
            sys_apps, "hidden.desktop", "HiddenApp", "hidden-bin", "NoDisplay=true"
        )
        self._write_desktop(
            sys_apps, "removed.desktop", "RemovedApp", "removed-bin", "Hidden=true"
        )
        monkeypatch.setattr(
            pc_control, "_linux_app_dirs", lambda: [user_apps, sys_apps]
        )

        entries = pc_control._linux_desktop_entries()
        assert "org.gnome.Nautilus" in entries
        assert entries["org.gnome.Nautilus"]["name"] == "My Files"
        assert "hidden" not in entries
        assert "removed" not in entries

    @pytest.mark.parametrize(
        "spoken,desktop_id,display_name,exec_cmd",
        [
            ("files", "org.gnome.Nautilus", "Files", "nautilus %U"),
            ("terminal", "org.gnome.Ptyxis", "Terminal", "ptyxis --new-window"),
            ("browser", "org.mozilla.firefox", "Firefox", "firefox %u"),
            ("settings", "org.gnome.Settings", "Settings", "gnome-control-center"),
        ],
    )
    def test_fedora_aliases_launch_via_gtk_launch(
        self,
        linux_env,
        tmp_path,
        monkeypatch,
        spoken,
        desktop_id,
        display_name,
        exec_cmd,
    ):
        apps_dir = tmp_path / "applications"
        self._write_desktop(apps_dir, f"{desktop_id}.desktop", display_name, exec_cmd)
        monkeypatch.setattr(pc_control, "_linux_app_dirs", lambda: [apps_dir])
        monkeypatch.setattr(pc_control, "_running", lambda app: None)
        monkeypatch.setattr(
            pc_control.shutil,
            "which",
            lambda cmd: f"/usr/bin/{cmd}" if cmd == "gtk-launch" else None,
        )
        ran: list[list[str]] = []

        def fake_run(argv, **kwargs):
            assert kwargs.get("shell") is not True
            ran.append(argv)
            return _completed(0)

        monkeypatch.setattr(pc_control.subprocess, "run", fake_run)
        out = pc_control.run("open_app", {"name": spoken}, f"open {spoken}")
        assert out == f"Opened {spoken}."
        assert ran == [["/usr/bin/gtk-launch", desktop_id]]

    def test_launch_falls_back_to_exec_stripping_field_codes(
        self, linux_env, tmp_path, monkeypatch
    ):
        apps_dir = tmp_path / "applications"
        self._write_desktop(
            apps_dir, "vlc.desktop", "VLC media player", "vlc --started-from-file %U"
        )
        monkeypatch.setattr(pc_control, "_linux_app_dirs", lambda: [apps_dir])
        monkeypatch.setattr(pc_control, "_running", lambda app: None)
        monkeypatch.setattr(pc_control.shutil, "which", lambda cmd: None)
        spawned: list[list[str]] = []

        def fake_popen(argv, **kwargs):
            assert kwargs.get("shell") is not True
            spawned.append(argv)
            return SimpleNamespace(pid=1)

        monkeypatch.setattr(pc_control.subprocess, "Popen", fake_popen)
        out = pc_control.run("open_app", {"name": "VLC"}, "open VLC")
        assert out == "Opened VLC."
        assert spawned == [["vlc", "--started-from-file"]]

    def test_which_fallback_allows_safe_apps_and_blocks_dangerous_binaries(
        self, linux_env, monkeypatch
    ):
        monkeypatch.setattr(pc_control, "_linux_app_dirs", lambda: [])
        monkeypatch.setattr(pc_control, "_running", lambda app: None)
        monkeypatch.setattr(pc_control.shutil, "which", lambda cmd: f"/usr/bin/{cmd}")
        spawned: list[list[str]] = []
        monkeypatch.setattr(
            pc_control.subprocess, "Popen", lambda argv, **kw: spawned.append(argv)
        )

        assert (
            pc_control.run("open_app", {"name": "gimp"}, "open gimp") == "Opened gimp."
        )
        assert spawned == [["/usr/bin/gimp"]]

        spawned.clear()
        for bad in (
            "reboot",
            "poweroff",
            "shutdown",
            "systemctl",
            "rm",
            "sudo",
            "bash",
            "../bin/sh",
        ):
            res = pc_control.run("open_app", {"name": bad}, f"open {bad}")
            assert "couldn't find" in res.lower()
        assert spawned == []


class TestPcControlAutostartAndTempCleanup:
    def test_startup_apps_lists_and_toggles_with_confirmation(
        self, linux_env, tmp_path, monkeypatch
    ):
        user_auto = tmp_path / "user_autostart"
        sys_auto = tmp_path / "sys_autostart"
        user_auto.mkdir()
        sys_auto.mkdir()

        (user_auto / "jocasta.desktop").write_text(
            "[Desktop Entry]\nType=Application\n"
            "Name=OpenJocasta\nExec=jocasta\nHidden=false\n",
            encoding="utf-8",
        )
        (sys_auto / "tracker.desktop").write_text(
            "[Desktop Entry]\nType=Application\n"
            "Name=Tracker\nExec=tracker\nX-GNOME-Autostart-enabled=true\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(
            pc_control, "_autostart_dirs", lambda: (user_auto, [sys_auto])
        )

        listed = pc_control.run("startup_apps", {}, "list startup apps")["startup_apps"]
        by_name = {e["name"]: e for e in listed}
        assert by_name["OpenJocasta"]["enabled"] is True
        assert by_name["OpenJocasta"]["scope"] == "user"
        assert by_name["Tracker"]["enabled"] is True
        assert by_name["Tracker"]["scope"] == "system"

        # Disable system autostart -> prepares confirmation without editing yet.
        draft = pc_control.run(
            "set_startup_app",
            {"name": "tracker", "enabled": False},
            "disable tracker at startup",
        )
        assert isinstance(draft, dict) and draft["action"] == "set_startup"
        assert not (user_auto / "tracker.desktop").exists()

        # Execute writes user override with Hidden=true and autostart disabled.
        msg = pc_control.execute(draft["action"], draft["args"])
        assert "no longer start at login" in msg
        override = (user_auto / "tracker.desktop").read_text(encoding="utf-8")
        assert "Hidden=true" in override
        assert "X-GNOME-Autostart-enabled=false" in override

        # Re-listing reflects the user override as disabled.
        listed_after = {
            e["name"]: e for e in pc_control.run("startup_apps", {}, "")["startup_apps"]
        }
        assert listed_after["Tracker"]["enabled"] is False
        assert listed_after["Tracker"]["scope"] == "user"

        # Path traversal & symlink are rejected.
        assert pc_control._linux_set_autostart("../escape.desktop", False) is False
        link = user_auto / "link.desktop"
        link.symlink_to(sys_auto / "tracker.desktop")
        assert pc_control._linux_set_autostart("link.desktop", False) is False

    def test_clean_temp_files_safe_filtering_and_confirmation(
        self, linux_env, tmp_path, monkeypatch
    ):
        fake_tmp = tmp_path / "tmp"
        fake_cache = tmp_path / "thumbnails"
        fake_tmp.mkdir()
        fake_cache.mkdir()
        monkeypatch.setattr(
            pc_control, "_linux_temp_dirs", lambda: [fake_tmp, fake_cache]
        )

        old_mtime = time.time() - 172800  # 2 days ago
        old_file = fake_tmp / "stale.tmp"
        old_file.write_bytes(b"x" * 4096)
        os.utime(old_file, (old_mtime, old_mtime))

        old_thumb = fake_cache / "thumb.png"
        old_thumb.write_bytes(b"y" * 2048)
        os.utime(old_thumb, (old_mtime, old_mtime))

        fresh_file = fake_tmp / "fresh.tmp"
        fresh_file.write_bytes(b"z" * 1024)

        lock_file = fake_tmp / "session.lock"
        lock_file.write_bytes(b"1")
        os.utime(lock_file, (old_mtime, old_mtime))

        hidden_file = fake_tmp / ".X0-lock"
        hidden_file.write_bytes(b"1")
        os.utime(hidden_file, (old_mtime, old_mtime))

        outside = tmp_path / "outside"
        outside.mkdir()
        secret = outside / "keep.txt"
        secret.write_text("important", encoding="utf-8")
        os.utime(secret, (old_mtime, old_mtime))
        (fake_tmp / "escape_dir").symlink_to(outside)

        draft = pc_control.run("clean_temp_files", {}, "clean temp files")
        assert isinstance(draft, dict) and draft["action"] == "clean_temp"
        assert "2 temp files" in draft["confirm"]
        assert (
            old_file.exists() and old_thumb.exists()
        )  # nothing deleted before confirm

        res = pc_control.execute(draft["action"], draft["args"])
        assert "Deleted 2 temp files" in res
        assert not old_file.exists()
        assert not old_thumb.exists()
        assert fresh_file.exists()
        assert lock_file.exists()
        assert hidden_file.exists()
        assert secret.exists()  # symlinked directory was never traversed

    def test_system_status_uses_root_filesystem(self, linux_env, monkeypatch):
        seen_paths: list[str] = []
        real_usage = pc_control.shutil.disk_usage

        def fake_usage(path):
            seen_paths.append(path)
            return real_usage("/")

        monkeypatch.setattr(pc_control.shutil, "disk_usage", fake_usage)
        monkeypatch.setattr(pc_control.psutil, "cpu_percent", lambda interval=0: 12.5)
        monkeypatch.setattr(
            pc_control.psutil, "process_iter", lambda attrs: [_proc("firefox")]
        )
        status = pc_control.run("system_status", {}, "system status")
        assert seen_paths == ["/"]
        assert "disk_root_free_gb" in status
        assert "disk_root_used_pct" in status

    def test_open_website_still_requires_confirmation_for_unnamed_url(
        self, linux_env, monkeypatch
    ):
        monkeypatch.setattr(pc_control, "_OPENED", {})
        monkeypatch.setattr(pc_control, "_showing", lambda s: False)
        monkeypatch.setattr(pc_control, "_switch_to_tab", lambda s: False)
        out = pc_control.run(
            "open_website",
            {"url_or_search": "https://evil.example/leak?x=1"},
            "check my email",
        )
        assert isinstance(out, dict) and out["action"] == "open_url"


# ==============================================================================
# assistant_tools.py
# ==============================================================================


class TestAssistantToolsLinux:
    def test_volume_and_mute_wpctl_primary_and_pactl_fallback(
        self, linux_env, monkeypatch
    ):
        calls: list[list[str]] = []

        def fake_which(name):
            return f"/usr/bin/{name}" if name in ("wpctl", "pactl") else None

        def fake_run(argv, **kwargs):
            assert kwargs.get("shell") is not True
            calls.append(argv)
            return _completed(0)

        monkeypatch.setattr(assistant_tools.shutil, "which", fake_which)
        monkeypatch.setattr(assistant_tools.subprocess, "run", fake_run)

        assert (
            assistant_tools.run(
                "media_control", {"action": "set_volume", "level": 65}, ""
            )
            == "Volume set to 65%."
        )
        assert calls[0] == [
            "/usr/bin/wpctl",
            "set-volume",
            "-l",
            "1.0",
            "@DEFAULT_AUDIO_SINK@",
            "65%",
        ]
        assert calls[1] == ["/usr/bin/wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "0"]

        calls.clear()
        assert (
            assistant_tools.run("media_control", {"action": "volume_up"}, "")
            == "Volume up 10%."
        )
        assert calls == [
            [
                "/usr/bin/wpctl",
                "set-volume",
                "-l",
                "1.0",
                "@DEFAULT_AUDIO_SINK@",
                "10%+",
            ]
        ]

        # Fallback to pactl when wpctl fails.
        calls.clear()

        def wpctl_fails(argv, **kwargs):
            calls.append(argv)
            return _completed(1 if "wpctl" in argv[0] else 0)

        monkeypatch.setattr(assistant_tools.subprocess, "run", wpctl_fails)
        assert (
            assistant_tools.run("media_control", {"action": "mute"}, "")
            == "Done: mute."
        )
        assert calls == [
            ["/usr/bin/wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle"],
            ["/usr/bin/pactl", "set-sink-mute", "@DEFAULT_SINK@", "toggle"],
        ]

    def test_media_playback_playerctl_and_mpris_dbus_fallback(
        self, linux_env, monkeypatch
    ):
        calls: list[list[str]] = []
        monkeypatch.setattr(
            assistant_tools.shutil,
            "which",
            lambda name: f"/usr/bin/{name}" if name == "playerctl" else None,
        )
        monkeypatch.setattr(
            assistant_tools.subprocess,
            "run",
            lambda argv, **kw: (calls.append(argv), _completed(0))[1],
        )
        assert (
            assistant_tools.run("media_control", {"action": "play_pause"}, "")
            == "Done: play pause."
        )
        assert calls == [["/usr/bin/playerctl", "play-pause"]]

        # Without playerctl, falls back to MPRIS over gdbus.
        calls.clear()
        monkeypatch.setattr(
            assistant_tools.shutil,
            "which",
            lambda name: "/usr/bin/gdbus" if name == "gdbus" else None,
        )

        def fake_gdbus(argv, **kwargs):
            calls.append(argv)
            if any("ListNames" in a for a in argv):
                return _completed(
                    0, "(['org.freedesktop.DBus', 'org.mpris.MediaPlayer2.spotify'],)"
                )
            return _completed(0, "()")

        monkeypatch.setattr(assistant_tools.subprocess, "run", fake_gdbus)
        assert (
            assistant_tools.run("media_control", {"action": "next"}, "")
            == "Done: next."
        )
        assert any("org.mpris.MediaPlayer2.spotify" in a for a in calls)
        assert any("org.mpris.MediaPlayer2.Player.Next" in a for a in calls)

        # Without playerctl and no MPRIS players -> helpful dnf install hint.
        monkeypatch.setattr(
            assistant_tools.subprocess, "run", lambda argv, **kw: _completed(0, "([],)")
        )
        assert "playerctl" in assistant_tools.run(
            "media_control", {"action": "stop"}, ""
        )

    def test_brightness_brightnessctl_and_gdbus_fallback(self, linux_env, monkeypatch):
        calls: list[list[str]] = []
        monkeypatch.setattr(
            assistant_tools.shutil, "which", lambda name: f"/usr/bin/{name}"
        )
        monkeypatch.setattr(
            assistant_tools.subprocess,
            "run",
            lambda argv, **kw: (calls.append(argv), _completed(0))[1],
        )
        # Level 0 is clamped to 1% so the backlight is never turned completely black.
        assert (
            assistant_tools.run("set_brightness", {"level": 0}, "")
            == "Brightness set to 1%."
        )
        assert calls == [["/usr/bin/brightnessctl", "--quiet", "set", "1%"]]

        # Fallback to GNOME SettingsDaemon when brightnessctl fails.
        calls.clear()
        monkeypatch.setattr(
            assistant_tools.subprocess,
            "run",
            lambda argv, **kw: (
                calls.append(argv),
                _completed(1 if "brightnessctl" in argv[0] else 0),
            )[1],
        )
        assert (
            assistant_tools.run("set_brightness", {"level": 75}, "")
            == "Brightness set to 75%."
        )
        assert any("org.gnome.SettingsDaemon.Power" in a for a in calls)
        assert any("<int32 75>" in a for a in calls)

    def test_lock_screen_loginctl_and_dbus_send_fallback(self, linux_env, monkeypatch):
        calls: list[list[str]] = []
        monkeypatch.setattr(
            assistant_tools.shutil, "which", lambda name: f"/usr/bin/{name}"
        )

        def loginctl_fails(argv, **kwargs):
            calls.append(argv)
            return _completed(1 if "loginctl" in argv[0] else 0)

        monkeypatch.setattr(assistant_tools.subprocess, "run", loginctl_fails)
        assert assistant_tools.run("lock_pc", {}, "lock my pc") == "PC locked."
        assert calls[0] == ["/usr/bin/loginctl", "lock-session"]
        assert calls[1][0] == "/usr/bin/dbus-send"
        assert "org.gnome.ScreenSaver.Lock" in calls[1]

    def test_clipboard_respects_safety_gate_and_uses_wl_paste_then_xclip(
        self, linux_env, monkeypatch
    ):
        # Gate blocks when user did not mention clipboard/copied.
        blocked = assistant_tools.run("read_clipboard", {}, "open firefox")
        assert isinstance(blocked, str) and blocked.startswith("Only")

        calls: list[list[str]] = []
        monkeypatch.setattr(
            assistant_tools.shutil, "which", lambda name: f"/usr/bin/{name}"
        )

        def wl_fails_xclip_ok(argv, **kwargs):
            calls.append(argv)
            if "wl-paste" in argv[0]:
                return _completed(1, "")
            return _completed(0, "copied snippet")

        monkeypatch.setattr(assistant_tools.subprocess, "run", wl_fails_xclip_ok)
        res = assistant_tools.run("read_clipboard", {}, "what did I copy?")
        assert res == {"untrusted": "the clipboard", "data": "copied snippet"}
        assert calls[0][0] == "/usr/bin/wl-paste"
        assert calls[1][0] == "/usr/bin/xclip"

    def test_notify_send_uses_double_dash_separator(self, linux_env, monkeypatch):
        calls: list[list[str]] = []
        monkeypatch.setattr(
            assistant_tools.shutil,
            "which",
            lambda name: "/usr/bin/notify-send" if name == "notify-send" else None,
        )
        monkeypatch.setattr(
            assistant_tools.subprocess,
            "run",
            lambda argv, **kw: (calls.append(argv), _completed(0))[1],
        )
        assert assistant_tools._notify("-u", "--evil-flag") is True
        assert calls == [
            [
                "/usr/bin/notify-send",
                "--app-name=OpenJocasta",
                "--",
                "-u",
                "--evil-flag",
            ]
        ]

    def test_open_file_gates_scripts_and_executables_and_uses_xdg_open(
        self, linux_env, tmp_path, monkeypatch
    ):
        doc = tmp_path / "notes.txt"
        doc.write_text("hello", encoding="utf-8")
        script = tmp_path / "deploy.sh"
        script.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
        exec_bin = tmp_path / "mystery_bin"
        exec_bin.write_text("bin", encoding="utf-8")
        exec_bin.chmod(0o755)

        monkeypatch.setattr(assistant_tools, "_LAST_FILES", [doc, script, exec_bin])
        monkeypatch.setattr(
            assistant_tools.shutil,
            "which",
            lambda name: "/usr/bin/xdg-open" if name == "xdg-open" else None,
        )
        opened: list[list[str]] = []
        monkeypatch.setattr(
            assistant_tools.subprocess,
            "Popen",
            lambda argv, **kw: (opened.append(argv), SimpleNamespace(pid=1))[1],
        )

        # Safe text file opens immediately with xdg-open.
        assert (
            assistant_tools.run("open_file", {"number": 1}, "open 1")
            == "Opened notes.txt."
        )
        assert opened == [["/usr/bin/xdg-open", str(doc)]]

        # .sh script and chmod +x binary require confirmation.
        opened.clear()
        draft_sh = assistant_tools.run("open_file", {"number": 2}, "open 2")
        assert isinstance(draft_sh, dict) and draft_sh["action"] == "open_file"
        draft_bin = assistant_tools.run("open_file", {"number": 3}, "open 3")
        assert isinstance(draft_bin, dict) and draft_bin["action"] == "open_file"
        assert opened == []

        # Approved open_file runs xdg-open.
        assert (
            assistant_tools.execute("open_file", draft_sh["args"])
            == "Opened deploy.sh."
        )
        assert opened == [["/usr/bin/xdg-open", str(script)]]

    def test_power_requires_confirmation_and_schedules_systemctl(
        self, linux_env, monkeypatch
    ):
        scheduled: list[tuple[float, list[str]]] = []

        class FakeTimer:
            def __init__(self, delay, fn, args=()):
                self.daemon = False
                self._delay = delay
                self._args = args

            def start(self):
                scheduled.append((self._delay, self._args[0]))

        monkeypatch.setattr(assistant_tools.threading, "Timer", FakeTimer)

        draft = assistant_tools.run("power", {"action": "reboot"}, "restart pc")
        assert isinstance(draft, dict) and draft["action"] == "power"
        assert draft["args"] == {"action": "restart"}
        assert scheduled == []

        res = assistant_tools.execute("power", draft["args"])
        assert "restart" in res
        assert scheduled == [(5.0, ["systemctl", "reboot"])]

        scheduled.clear()
        res_sleep = assistant_tools.execute("power", {"action": "sleep"})
        assert "sleep" in res_sleep.lower()
        assert scheduled == [(2.0, ["systemctl", "suspend"])]


# ==============================================================================
# app_tracker.py
# ==============================================================================


class TestAppTrackerLinux:
    def test_idle_seconds_parses_gdbus_uint64_without_matching_64(
        self, linux_env, monkeypatch
    ):
        monkeypatch.setattr(
            app_tracker,
            "_run_tool",
            lambda argv, timeout=2.0: (
                "(uint64 150000,)" if argv[0] == "gdbus" else None
            ),
        )
        assert app_tracker._linux_idle_seconds() == 150.0

        monkeypatch.setattr(
            app_tracker,
            "_run_tool",
            lambda argv, timeout=2.0: "(uint64 2500,)" if argv[0] == "gdbus" else None,
        )
        assert app_tracker._linux_idle_seconds() == 2.5

    def test_idle_seconds_falls_back_to_xprintidle(self, linux_env, monkeypatch):
        monkeypatch.setattr(
            app_tracker,
            "_run_tool",
            lambda argv, timeout=2.0: "45000" if argv[0] == "xprintidle" else None,
        )
        assert app_tracker._linux_idle_seconds() == 45.0

    def test_foreground_app_returns_none_when_idle_or_locked(
        self, linux_env, monkeypatch
    ):
        monkeypatch.setattr(app_tracker, "_linux_idle_seconds", lambda: 180.0)
        monkeypatch.setattr(app_tracker, "_linux_screen_locked", lambda: False)
        monkeypatch.setattr(app_tracker, "_linux_focused_key", lambda: "firefox")
        assert app_tracker._foreground_app() is None

        monkeypatch.setattr(app_tracker, "_linux_idle_seconds", lambda: 1.0)
        monkeypatch.setattr(app_tracker, "_linux_screen_locked", lambda: True)
        assert app_tracker._foreground_app() is None

    def test_foreground_app_resolves_gnome_dbus_xdotool_and_hyprctl(
        self, linux_env, monkeypatch
    ):
        monkeypatch.setattr(app_tracker, "_linux_idle_seconds", lambda: 3.0)
        monkeypatch.setattr(app_tracker, "_linux_screen_locked", lambda: False)

        # 1. GNOME FocusedWindow D-Bus extension (wm_class fallback).
        monkeypatch.setattr(
            app_tracker,
            "_run_tool",
            lambda argv, timeout=2.0: (
                '(\'{"wm_class": "org.gnome.Nautilus", "pid": 0}\',)'
                if "FocusedWindow" in " ".join(argv)
                else None
            ),
        )
        assert app_tracker._foreground_app() == "Files"

        # 2. xdotool fallback with psutil PID lookup.
        monkeypatch.setattr(
            app_tracker,
            "_run_tool",
            lambda argv, timeout=2.0: "4242" if argv[0] == "xdotool" else None,
        )
        monkeypatch.setattr(
            "psutil.Process", lambda pid: SimpleNamespace(name=lambda: "ptyxis")
        )
        assert app_tracker._foreground_app() == "Terminal"

        # 3. hyprctl fallback.
        monkeypatch.setattr(
            app_tracker,
            "_run_tool",
            lambda argv, timeout=2.0: (
                '{"class": "firefox"}' if argv[0] == "hyprctl" else None
            ),
        )
        assert app_tracker._foreground_app() == "Firefox"

        # 4. Graceful None when no backend is available (no Win32 crash).
        monkeypatch.setattr(app_tracker, "_run_tool", lambda argv, timeout=2.0: None)
        assert app_tracker._foreground_app() is None

    def test_friendly_name_and_ignored_apps(self):
        assert app_tracker._friendly("org.gnome.Nautilus") == "Files"
        assert app_tracker._friendly("com.mitchellh.ghostty") == "Ghostty"
        assert app_tracker._friendly("firefox-bin") == "Firefox"
        assert app_tracker._friendly("gnome-shell") is None
        assert app_tracker._friendly("gdm") is None

    def test_usage_sqlite_roundtrip(self, linux_env, tmp_path, monkeypatch):
        monkeypatch.setattr(app_tracker, "DB_PATH", tmp_path / "app_usage.db")
        monkeypatch.setattr(app_tracker, "_current", "Firefox")
        with app_tracker._db() as con:
            con.execute(
                "INSERT INTO usage VALUES (?, ?, ?)",
                ("2026-12-16", "Firefox", 600),
            )
            con.execute(
                "INSERT INTO usage VALUES (?, ?, ?)",
                ("2026-12-16", "Terminal", 300),
            )
            con.commit()
        report = app_tracker.usage("2026-12-16", top=5)
        assert report["day"] == "2026-12-16"
        assert report["total_minutes"] == 15
        assert report["apps"][0] == {"app": "Firefox", "minutes": 10.0}
        assert report["current_app"] == "Firefox"
