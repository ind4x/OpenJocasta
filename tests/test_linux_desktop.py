"""Unit tests for the Fedora Linux (GNOME/Wayland + PipeWire) desktop & voice port."""

from __future__ import annotations

import logging
import os
import shutil
import struct
import subprocess
import sys
import types
import wave
from pathlib import Path

import numpy as np
import pytest


@pytest.fixture(scope="module", autouse=True)
def _isolate_desktop_control_pkg_attr():
    """Keep jocasta.server state clean for tests that only patch sys.modules."""
    import jocasta.server as srv

    had_attr = "desktop_control" in srv.__dict__
    prev_attr = srv.__dict__.get("desktop_control")
    prev_mod = sys.modules.get("jocasta.server.desktop_control")
    yield
    if had_attr:
        setattr(srv, "desktop_control", prev_attr)
    else:
        srv.__dict__.pop("desktop_control", None)
    if prev_mod is not None:
        sys.modules["jocasta.server.desktop_control"] = prev_mod
    else:
        sys.modules.pop("jocasta.server.desktop_control", None)


def _write_pcm16_wav(path: Path, samples: list[int], rate: int = 22050) -> None:
    raw = struct.pack(f"<{len(samples)}h", *samples)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(raw)


# -- 1. Jocasta wake word & STT hints ----------------------------------------------


@pytest.mark.parametrize(
    "utterance,expected_tail",
    [
        ("Jocasta, what's the time?", "what's the time?"),
        ("Hey Jocasta, open Firefox", "open Firefox"),
        ("Hi, Jokasta! Check my calendar.", "Check my calendar."),
        ("He jo casta", ""),
        ("Okay Joe Casta, status report", "status report"),
        ("Hello Jocosta: read notifications", "read notifications"),
        ("yocasta!", ""),
        ("giocasta tell me a joke", "tell me a joke"),
    ],
)
def test_jocasta_wake_word_variants_and_prefix_stripping(
    monkeypatch: pytest.MonkeyPatch, utterance: str, expected_tail: str
) -> None:
    from jocasta import jocasta_desktop as ud

    monkeypatch.delenv("JOCASTA_WAKE_WORD", raising=False)
    prefix, wake_any = ud.wake_patterns()
    assert wake_any.search(utterance), f"wake_any missed {utterance!r}"
    assert prefix.match(utterance), f"wake_prefix missed {utterance!r}"
    assert prefix.sub("", utterance).strip() == expected_tail


@pytest.mark.parametrize(
    "non_wake",
    [
        "Ultraviolet light is invisible",
        "That roller coaster was fast",
        "Castaway on an island",
        "Can you check the forecast?",
    ],
)
def test_jocasta_wake_word_rejects_unrelated_speech(
    monkeypatch: pytest.MonkeyPatch, non_wake: str
) -> None:
    from jocasta import jocasta_desktop as ud

    monkeypatch.delenv("JOCASTA_WAKE_WORD", raising=False)
    prefix, wake_any = ud.wake_patterns()
    assert not wake_any.search(non_wake)
    assert not prefix.match(non_wake)


def test_jocasta_wake_word_env_override_and_stt_hints(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jocasta import jocasta_desktop as ud

    monkeypatch.delenv("JOCASTA_WAKE_WORD", raising=False)
    ud.refresh_wake_word()
    assert ud.wake_words()[1] == "Jocasta"
    assert ud._STT_HINTS.startswith("Jocasta,")

    monkeypatch.setenv("JOCASTA_WAKE_WORD", "Friday, Fry day")
    ud.refresh_wake_word()
    group, hotword = ud.wake_words()
    assert hotword == "Friday"
    assert "friday" in group
    prefix, wake_any = ud.wake_patterns()
    assert wake_any.search("Hey Friday, run diagnostics")
    assert wake_any.search("Fryday please")
    assert prefix.sub("", "Hey Friday, run diagnostics").strip() == "run diagnostics"
    assert not wake_any.search("Jocasta, run diagnostics")
    assert ud.stt_hints().startswith("Friday, Jocasta,")

    # Ears.burst_text forwards the active hotword to faster-whisper
    seen_kwargs: dict[str, object] = {}

    class _FakeWakeModel:
        def transcribe(self, audio, **kwargs):
            seen_kwargs.update(kwargs)
            return [types.SimpleNamespace(text="Hey Friday")], None

    heard = ud.Ears.burst_text(_FakeWakeModel(), np.zeros(1600, dtype=np.float32))
    assert heard == "Hey Friday"
    assert seen_kwargs["hotwords"] == "Friday"

    monkeypatch.delenv("JOCASTA_WAKE_WORD", raising=False)
    ud.refresh_wake_word()


# -- 2. Linux environment, PATH guard, and PipeWire/ALSA mic selection --------------


def test_load_env_does_not_pollute_linux_path_with_windows_espeak(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from jocasta import jocasta_desktop as ud

    keys_file = tmp_path / "cloud-keys.env"
    keys_file.write_text("# comment\nCUSTOM_JOCASTA_TEST=ok\n", encoding="utf-8")
    monkeypatch.setattr(ud, "KEYS", keys_file)
    monkeypatch.setattr(ud, "_WIN", False)
    monkeypatch.setenv("PATH", "/usr/local/bin:/usr/bin")
    monkeypatch.delenv("CUSTOM_JOCASTA_TEST", raising=False)

    ud.load_env()

    assert r"C:\Program Files\eSpeak NG" not in os.environ["PATH"]
    assert os.environ["CUSTOM_JOCASTA_TEST"] == "ok"
    assert ud._venv_exe("python") == ud.ROOT / ".venv" / "bin" / "python"


def test_linux_mic_discovery_prefers_pipewire_without_mme(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jocasta import jocasta_desktop as ud

    # A stand-in module: CI has no PortAudio/sounddevice, and every call is faked.
    sd = types.ModuleType("sounddevice")
    monkeypatch.setitem(sys.modules, "sounddevice", sd)
    fake_apis = [{"name": "ALSA"}, {"name": "PipeWire"}]
    fake_devs = [
        {"name": "hw:0,0 ALC285", "max_input_channels": 2, "hostapi": 0},
        {"name": "PipeWire Built-in Mic", "max_input_channels": 2, "hostapi": 1},
        {"name": "Virtual Sink Monitor", "max_input_channels": 2, "hostapi": 1},
        {"name": "HDMI Output", "max_input_channels": 0, "hostapi": 1},
    ]
    monkeypatch.setattr(ud, "_WIN", False)
    sd.query_hostapis = lambda: fake_apis
    sd.query_devices = lambda idx=None: fake_devs if idx is None else fake_devs[idx]
    sd.default = types.SimpleNamespace(device=(1, 3), hostapi=1)

    assert ud.list_mics() == ["PipeWire Built-in Mic"]
    assert ud.pick_mic("") == 1
    assert ud.pick_mic("built-in") == 1


# -- 3. Linux XDG autostart (.desktop) read/write ----------------------------------


def test_linux_autostart_desktop_entry_lifecycle(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from jocasta import jocasta_desktop as ud

    monkeypatch.setattr(ud, "_WIN", False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))

    desktop_file = tmp_path / "config" / "autostart" / "openjocasta.desktop"
    assert not ud.autostart_on()
    assert not desktop_file.exists()

    ud.set_autostart(True)
    assert desktop_file.is_file()
    content = desktop_file.read_text(encoding="utf-8")
    assert "[Desktop Entry]" in content
    assert "Name=OpenJocasta" in content
    assert "-m jocasta.jocasta_desktop" in content
    assert "X-GNOME-Autostart-enabled=true" in content
    assert ud.autostart_on() is True

    # Respect GNOME Tweaks / user overrides disabling the entry without deleting it
    desktop_file.write_text(
        content.replace("Hidden=false", "Hidden=true"), encoding="utf-8"
    )
    assert ud.autostart_on() is False

    desktop_file.write_text(
        content.replace(
            "X-GNOME-Autostart-enabled=true", "X-GNOME-Autostart-enabled=false"
        ),
        encoding="utf-8",
    )
    assert ud.autostart_on() is False

    # Re-enable and then remove cleanly
    ud.set_autostart(True)
    assert ud.autostart_on() is True
    ud.set_autostart(False)
    assert not desktop_file.exists()
    assert ud.autostart_on() is False


def test_desktop_quote_handles_spaces_and_percent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from jocasta import jocasta_desktop as ud

    spaced_py = tmp_path / "My Apps" / "100%Python" / "python"
    spaced_py.parent.mkdir(parents=True)
    spaced_py.write_text("", encoding="utf-8")
    monkeypatch.setattr(ud, "_venv_exe", lambda _name: spaced_py)

    entry = ud.autostart_entry()
    exec_line = next(line for line in entry.splitlines() if line.startswith("Exec="))
    assert '"/' in exec_line
    assert "100%%Python" in exec_line


# -- 4. Single-instance lock (fcntl.flock) -----------------------------------------


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX fcntl.flock test")
def test_single_instance_flock_blocks_second_process_and_releases(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from jocasta import jocasta_desktop as ud

    monkeypatch.setattr(ud, "_WIN", False)
    monkeypatch.setattr(ud, "_INSTANCE", None)
    lock_path = tmp_path / "desktop.lock"

    assert ud.single_instance(lock_path) is True
    assert lock_path.is_file()
    assert lock_path.read_text(encoding="utf-8").strip() == str(os.getpid())

    probe = (
        "import sys; from pathlib import Path; "
        "from jocasta.jocasta_desktop import single_instance; "
        f"sys.exit(0 if single_instance(Path({str(lock_path)!r})) else 7)"
    )
    contended = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, timeout=15
    )
    assert contended.returncode == 7, contended.stderr

    # Releasing the file handle drops the kernel flock so a fresh copy can start
    ud._INSTANCE.close()  # type: ignore[union-attr]
    ud._INSTANCE = None

    acquired = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, timeout=15
    )
    assert acquired.returncode == 0, acquired.stderr


# -- 5. Linux offline TTS selection & WAV synthesis --------------------------------


def test_linux_offline_tts_priority_piper_espeak_spdsay_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from jocasta import jocasta_desktop as ud

    model = tmp_path / "en_US-lessac-medium.onnx"
    model.write_bytes(b"onnx")
    monkeypatch.setattr(ud, "_WIN", False)
    monkeypatch.setattr(ud, "_venv_exe", lambda name: tmp_path / "nope" / name)

    # 1. /usr/bin/piper (Fedora libratbag mouse GUI) is ignored unless pinned
    monkeypatch.setenv("JOCASTA_PIPER_MODEL", str(model))
    monkeypatch.delenv("JOCASTA_PIPER_BIN", raising=False)
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: {
            "piper": "/usr/bin/piper",
            "espeak-ng": "/usr/bin/espeak-ng",
        }.get(name),
    )
    engine, argv = ud.linux_offline_tts()  # type: ignore[misc]
    assert engine == "espeak-ng"
    assert argv == ["/usr/bin/espeak-ng", "--stdin", "-w"]

    # 2. Real piper-tts (or opt-in piper path) wins when voice model exists
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: {
            "piper-tts": "/usr/local/bin/piper-tts",
            "espeak-ng": "/usr/bin/espeak-ng",
        }.get(name),
    )
    engine, argv = ud.linux_offline_tts()  # type: ignore[misc]
    assert engine == "piper"
    assert argv == [
        "/usr/local/bin/piper-tts",
        "--model",
        str(model),
        "--output_file",
    ]

    # 3. Missing model falls back to espeak-ng
    monkeypatch.setenv("JOCASTA_PIPER_MODEL", str(tmp_path / "missing.onnx"))
    engine, argv = ud.linux_offline_tts()  # type: ignore[misc]
    assert engine == "espeak-ng"

    # 4. Without piper or espeak-ng, falls back to speech-dispatcher's spd-say
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: "/usr/bin/spd-say" if name == "spd-say" else None,
    )
    engine, argv = ud.linux_offline_tts()  # type: ignore[misc]
    assert engine == "spd-say"
    assert argv == ["/usr/bin/spd-say", "--wait", "--"]

    # 5. Nothing installed -> None, and Mouth._local_linux logs once without crashing
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    assert ud.linux_offline_tts() is None

    dummy_mouth = ud.Mouth.__new__(ud.Mouth)
    dummy_mouth.gen = 1
    dummy_mouth._proc = None
    dummy_mouth._warned = False
    with caplog.at_level(logging.WARNING, logger="jocasta.desktop"):
        dummy_mouth._local_linux("Jocasta online.", 1)
        dummy_mouth._local_linux("Second sentence.", 1)
    warnings = [r for r in caplog.records if "No offline voice" in r.message]
    assert len(warnings) == 1


def test_linux_offline_synth_decodes_wav_cleanly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jocasta import jocasta_desktop as ud

    monkeypatch.setattr(
        ud,
        "linux_offline_tts",
        lambda: ("espeak-ng", ["/usr/bin/espeak-ng", "--stdin", "-w"]),
    )

    def fake_run(cmd, input=None, capture_output=True, timeout=60):
        assert input == b"Jocasta online."
        out_path = Path(cmd[-1])
        _write_pcm16_wav(out_path, [0, 16384, -16384, 32767], rate=22050)
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr(subprocess, "run", fake_run)
    result = ud.linux_offline_synth("Jocasta online.")
    assert result is not None
    samples, rate = result
    assert rate == 22050
    assert samples.dtype == np.float32
    assert samples.shape == (4,)
    assert np.isclose(samples[1], 0.5, atol=1e-4)


@pytest.mark.skipif(not shutil.which("espeak-ng"), reason="espeak-ng not installed")
def test_linux_offline_synth_live_espeak_ng(monkeypatch: pytest.MonkeyPatch) -> None:
    from jocasta import jocasta_desktop as ud

    monkeypatch.delenv("JOCASTA_PIPER_MODEL", raising=False)
    monkeypatch.delenv("PIPER_MODEL", raising=False)
    result = ud.linux_offline_synth("Jocasta online.")
    assert result is not None
    samples, rate = result
    assert rate > 0
    assert samples.ndim == 1 and len(samples) > 100


# -- 6. Linux HUD window & launcher guards -----------------------------------------


def test_linux_hud_guards_and_browser_selection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jocasta import jocasta_desktop as ud

    monkeypatch.setattr(ud, "_WIN", False)
    monkeypatch.delenv("JOCASTA_HUD_BROWSER", raising=False)

    # _hud_window and float_hud never touch ctypes.windll on Linux
    assert ud._hud_window() == 0
    ud.float_hud(True)
    ud.float_hud(False)

    url = "http://localhost:5173/jocasta?app=1"

    # Chromium app mode preferred when installed
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: "/usr/bin/chromium" if name == "chromium" else None,
    )
    assert ud._linux_hud_command(url) == [
        "/usr/bin/chromium",
        f"--app={url}",
        "--window-size=1280,820",
    ]

    # Firefox --new-window when Chromium isn't installed
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: "/usr/bin/firefox" if name == "firefox" else None,
    )
    assert ud._linux_hud_command(url) == ["/usr/bin/firefox", "--new-window", url]

    # xdg-open fallback (e.g. Fedora Flatpak default browser)
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: "/usr/bin/xdg-open" if name == "xdg-open" else None,
    )
    assert ud._linux_hud_command(url) == ["/usr/bin/xdg-open", url]


# -- 7. desktop_control.py safe Linux import, automation & screen capture ----------


def test_desktop_control_imports_and_win32_stubs_are_safe_on_linux(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jocasta.server import desktop_control as dc

    monkeypatch.setattr(dc, "_WIN", False)
    assert "desktop_keys" in dc.NAMES
    assert "desktop_click" in dc.NAMES
    assert isinstance(dc.CURSOR, dict)
    assert dc.focus(12345) is False
    assert dc.app_window("firefox") is None
    assert dc.switch_to_tab("github.com") is False
    assert dc.shown_name("firefox", 1) == ""
    assert dc._front() == 0
    assert dc._windows({"firefox"}) == []
    assert dc._find_hwnd("firefox", "firefox") is None


def test_desktop_control_linux_owasp_llm06_confirmation_gates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jocasta.server import desktop_control as dc

    monkeypatch.setattr(dc, "_WIN", False)

    for risky in (
        "alt+f4",
        "ctrl+w",
        "Control + W",
        "f4+alt",
        "del",
        "ctrl+q",
        "super+l",
        "win+l",
    ):
        res = dc.run("desktop_keys", {"keys": risky, "app": "Firefox"}, "close it")
        assert isinstance(res, dict) and "confirm" in res, f"ungated risky key: {risky}"
        assert res["action"] == "keys"

    # Password / PIN / OTP / CVV fields are unconditionally refused
    refused = dc.run(
        "desktop_type",
        {"text": "hunter2", "field": "Password"},
        "enter my password",
    )
    assert "don't type passwords" in refused

    # Focused-field typing on Linux requires confirmation since Wayland hides IsPassword
    draft = dc.run("desktop_type", {"text": "hello world"}, "type hello world")
    assert isinstance(draft, dict) and draft["action"] == "type"
    assert "password field" in draft["confirm"]

    # Control-tree tools explain Wayland limitations gracefully
    for tool_name, payload in (
        ("desktop_elements", {"app": "Files"}),
        ("desktop_click", {"name": "Submit"}),
        ("desktop_point", {"target": "the gear icon"}),
    ):
        msg = dc.run(tool_name, payload, "do it")
        assert isinstance(msg, str) and "Wayland" in msg


def test_desktop_control_wayland_and_x11_input_fallbacks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jocasta.server import desktop_control as dc

    monkeypatch.setattr(dc, "_WIN", False)
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.delenv("DISPLAY", raising=False)

    # Wayland: ydotool fails -> keyboard falls back to wtype; xdotool is ignored
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: (
            f"/usr/bin/{name}" if name in ("ydotool", "wtype", "xdotool") else None
        ),
    )
    calls: list[tuple[list[str], str | None]] = []

    def wayland_run(
        cmd, input=None, capture_output=True, text=True, timeout=30, env=None
    ):
        calls.append((cmd, input))
        if cmd[0] == "ydotool":
            return subprocess.CompletedProcess(
                cmd, 1, "", "ydotoold socket unavailable"
            )
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", wayland_run)
    out = dc.run("desktop_keys", {"keys": "ctrl+shift+i"}, "open inspector")
    assert out == "Pressed ctrl+shift+i in the active window."
    assert calls[0][0][0] == "ydotool"
    assert calls[1][0] == [
        "wtype",
        "-M",
        "ctrl",
        "-M",
        "shift",
        "-k",
        "i",
        "-m",
        "shift",
        "-m",
        "ctrl",
    ]

    # Wayland typing passes text on stdin, never on argv
    calls.clear()
    typed_res = dc.execute("type", {"text": "secret-free note"})
    assert typed_res == "Typed in the active window."
    assert calls[-1] == (["wtype", "-"], "secret-free note")

    # Wayland pointer: wtype & xdotool cannot move Wayland cursor -> clear error
    calls.clear()
    click_err = dc.execute("click", {"at": [320, 240]})
    assert "Wayland" in click_err and "ydotool" in click_err
    assert all(cmd[0] == "ydotool" for cmd, _ in calls)

    # When ydotoold works, click_at dispatches absolute mousemove + left/right click
    calls.clear()
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda cmd, input=None, **kw: (
            calls.append((cmd, input)) or subprocess.CompletedProcess(cmd, 0, "", "")
        ),
    )
    assert (
        dc.execute("click", {"at": [400, 300], "right": True}) == "Clicked at 400, 300."
    )
    assert calls == [
        (["ydotool", "mousemove", "--absolute", "-x", "400", "-y", "300"], None),
        (["ydotool", "click", "0xC1"], None),
    ]

    # X11 session: xdotool works for keys, clicks, and stdin typing
    calls.clear()
    monkeypatch.setenv("XDG_SESSION_TYPE", "x11")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(
        shutil, "which", lambda name: "/usr/bin/xdotool" if name == "xdotool" else None
    )
    dc.press("f12")
    dc.click_at(100, 200, double=True)
    dc.type_text("hello")
    assert calls == [
        (["xdotool", "key", "--clearmodifiers", "F12"], None),
        (["xdotool", "mousemove", "100", "200", "click", "--repeat", "2", "1"], None),
        (["xdotool", "type", "--delay", "5", "--file", "-"], "hello"),
    ]

    # Unknown key rejected cleanly
    assert "Unknown key" in dc.execute("keys", {"keys": "hyper+bogus"})


def test_desktop_control_linux_screen_capture_fallbacks_and_crop(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from jocasta.server import desktop_control as dc

    monkeypatch.setattr(dc, "_WIN", False)

    # 1. gnome-screenshot missing, grim fails on Mutter -> falls back to spectacle
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: f"/usr/bin/{name}" if name in ("grim", "spectacle") else None,
    )
    tried: list[str] = []

    def fake_shot(cmd, capture_output=True, text=True, timeout=20):
        tried.append(cmd[0])
        if cmd[0] == "grim":
            return subprocess.CompletedProcess(
                cmd, 1, "", "compositor doesn't support wlr-screencopy-unstable-v1"
            )
        Path(cmd[-1]).write_bytes(b"\x89PNG\r\n\x1a\nfake")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_shot)
    shot_file = tmp_path / "out.png"
    winner = dc.capture_screen_file(shot_file)
    assert winner == "spectacle"
    assert tried == ["grim", "spectacle"]
    assert shot_file.is_file()

    # 2. grab_screen loads image and crops bbox (with a lightweight PIL stub)
    class _FakeImg:
        def __init__(self, size=(800, 600)):
            self.size = size
            self.cropped_to = None

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def convert(self, mode: str):
            assert mode == "RGB"
            return self

        def crop(self, bbox):
            self.cropped_to = bbox
            return self

    fake_pil = types.ModuleType("PIL")
    fake_pil.Image = types.SimpleNamespace(open=lambda _p: _FakeImg())  # type: ignore[attr-defined]
    fake_pil.ImageGrab = types.SimpleNamespace(  # type: ignore[attr-defined]
        grab=lambda bbox=None: (_ for _ in ()).throw(OSError("no X11 display"))
    )
    monkeypatch.setitem(sys.modules, "PIL", fake_pil)

    img = dc.grab_screen(bbox=(10, 20, 300, 200))
    assert img.cropped_to == (10, 20, 300, 200)

    # 3. When all capture tools fail, ScreenCaptureError lists what was tried
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    with pytest.raises(dc.ScreenCaptureError, match="gnome-screenshot"):
        dc.grab_screen()
