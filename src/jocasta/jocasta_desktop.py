"""Jocasta desktop app: a tray icon that keeps Jocasta running in the background
and always listening for its wake word, "Jocasta" (JOCASTA_WAKE_WORD overrides it).

Run:  .venv\\Scripts\\pythonw.exe -m jocasta.jocasta_desktop   (Windows)
      .venv/bin/python -m jocasta.jocasta_desktop             (Linux)
(the tray menu can also make it start with Windows / at login on Linux).

Privacy by design:
- Microphone audio never leaves this PC. The wake word (openWakeWord) and
  speech-to-text (faster-whisper) both run locally. Only the sentence you say
  after "Jocasta" is sent, as text, to the Jocasta server on 127.0.0.1.
- After a reply Jocasta listens for a follow-up for a few seconds only, so
  nearby conversation isn't transcribed and sent to the cloud.
- "Private voice" in the tray speaks with the offline Windows voice (Linux: piper,
  espeak-ng or speech-dispatcher), so reply text isn't sent to Microsoft's online
  neural voice either.
- The mic pauses while the HUD page is listening (no double answers), and
  "Listening" in the tray turns it off completely.
"""

from __future__ import annotations

import collections
import ctypes
import json
import logging
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path
from urllib.parse import urlparse

import httpx
import numpy as np

from jocasta import voice_id
from jocasta.core.paths import get_config_dir

ROOT = Path(__file__).resolve().parents[2]
HOME_DIR = get_config_dir()
KEYS = HOME_DIR / "cloud-keys.env"
SETTINGS = HOME_DIR / "desktop.json"
API = "http://127.0.0.1:8000"
HUD_PORT = 5173  # ensure_services moves API/HUD to free ports if other apps hold these
HUD = "http://localhost:5173/jocasta"  # vite binds IPv6 localhost; 127.0.0.1 gives a network error
SR = 16000
CHUNK = 1280  # 80 ms, openWakeWord's frame size
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_WIN = sys.platform == "win32"
LOCK_FILE = HOME_DIR / "desktop.lock"  # Linux single-instance lock (flock)
AUTOSTART_NAME = "openjocasta.desktop"  # ~/.config/autostart entry on Linux

log = logging.getLogger("jocasta.desktop")

_DEFAULTS = {
    "listening": True,
    "private_voice": False,
    "mic": "",
    "voice": "",  # "" = Jocasta voice
    "wake_threshold": 0.5,
    "follow_up_s": 8,
    "pause_s": 1.1,
}
_HALLUCINATION = re.compile(
    r"^\W*(thank you|thanks for watching|you|bye|\.+|okay)\W*$", re.I
)
_STOP = re.compile(
    r"^\W*(stop|wait|enough|quiet|shut up|cancel|arrête|arrete|attends|silence|annule)\b\W*$", re.I
)
# ponytail: speech-to-text spellings of "Jocasta"; add more here if it misses you.
_JOCASTA = (
    r"(jocasta|jocastas|jokasta|jo ?casta|joe ?casta|jocosta|jokosta|"
    r"jo ?costa|joe ?costa|iocasta|yocasta|jacasta|giocasta)"
)


def wake_words(env: str | None = None) -> tuple[str, str]:
    """(regex group, Whisper hotword) for the wake word. JOCASTA_WAKE_WORD (comma
    separated, e.g. "Friday" or "Jocasta, Altron") replaces "Jocasta" when set."""
    raw = os.environ.get("JOCASTA_WAKE_WORD", "") if env is None else env
    words = [w.strip() for w in raw.split(",") if w.strip()]
    if not words:
        return _JOCASTA, "Jocasta"
    # a space in the word may or may not survive speech-to-text: "jo casta" / "jocasta"
    alts = [r" ?".join(re.escape(p) for p in w.lower().split()) for w in words]
    return "(" + "|".join(alts) + ")", words[0]


def wake_patterns(env: str | None = None) -> tuple[re.Pattern, re.Pattern]:
    """(prefix to strip from a request, detector for anywhere in a burst)."""
    group, _ = wake_words(env)
    prefix = re.compile(
        r"^\W*(?:(?:hey|hi|hello|he|okay|ok|yo)\W+)?" + group + r"\b\W*", re.I
    )
    return prefix, re.compile(r"\b" + group + r"\b", re.I)


def stt_hints(env: str | None = None) -> str:
    """Whisper initial_prompt hints, biasing recognition toward the active wake word."""
    _, hotword = wake_words(env)
    lead = f"{hotword}, Jocasta" if hotword.lower() != "jocasta" else "Jocasta"
    return (
        f"{lead}, bug bounty, recon, scope, findings, Telegram, Gmail, "
        "calendar, reminder, YouTube, Firefox, Chrome."
    )


_WAKE_PREFIX, _WAKE_ANY = wake_patterns()
_WAKE_HOTWORD = wake_words()[1]
_STT_HINTS = stt_hints()


def refresh_wake_word() -> None:
    """Recompile module-level wake regexes and STT hints after env changes."""
    global _WAKE_PREFIX, _WAKE_ANY, _WAKE_HOTWORD, _STT_HINTS
    _WAKE_PREFIX, _WAKE_ANY = wake_patterns()
    _WAKE_HOTWORD = wake_words()[1]
    _STT_HINTS = stt_hints()


_VIRTUAL = re.compile(
    r"virtual|oculus|vad|stereo mix|sound mapper|hands-free|cable|voicemeeter", re.I
)


# -- settings / environment --------------------------------------------------------


def load_settings() -> dict:
    try:
        s = {**_DEFAULTS, **json.loads(SETTINGS.read_text(encoding="utf-8"))}
        if s["voice"] == "en-GB-RyanNeural":  # the old Jarvis voice -> Jocasta's default
            s["voice"] = ""
        return s
    except (OSError, ValueError):
        return dict(_DEFAULTS)


def save_settings(s: dict) -> None:
    SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS.write_text(json.dumps(s, indent=1), encoding="utf-8")


def load_env() -> None:
    """Same environment as 'Start Jocasta.cmd' (keys stay in memory, never logged)."""
    for k, v in {
        "OMNIROUTE_SERVER_HOST": "127.0.0.1",
        "JOCASTA_NUM_CTX": "8192",
        "JOCASTA_NUM_GPU": "999",
        "UV_NO_SYNC": "1",
    }.items():
        os.environ.setdefault(k, v)
    if _WIN:  # Linux packages put espeak-ng on PATH already
        os.environ["PATH"] += os.pathsep + r"C:\Program Files\eSpeak NG"
    try:
        for line in KEYS.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                if v.strip():
                    os.environ[k.strip()] = v.strip()
    except OSError:
        log.warning("No key file at %s", KEYS)
    refresh_wake_word()


def _port_open(port: int) -> bool:
    # "localhost" resolves to both ::1 and 127.0.0.1, so this sees a server
    # bound to either family. Vite (the HUD) binds IPv6 localhost only, so a
    # 127.0.0.1-only check would wrongly report it down and open a dead URL.
    try:
        socket.create_connection(("localhost", port), 0.5).close()
        return True
    except OSError:
        return False


_CHILDREN: list[subprocess.Popen] = []


def _is_jocasta(port: int) -> bool:
    try:
        return (
            "available"
            in httpx.get(f"http://127.0.0.1:{port}/v1/speech/health", timeout=2).json()
        )
    except (httpx.HTTPError, ValueError, TypeError):
        return False


_HUD_TITLE = re.compile(r"<title>(Jocasta|OpenJocasta)</title>")


def _is_hud(port: int) -> bool:
    try:
        return bool(
            _HUD_TITLE.search(httpx.get(f"http://localhost:{port}/", timeout=2).text)
        )
    except httpx.HTTPError:
        return False


def _venv_exe(name: str) -> Path:
    """A program in Jocasta's own virtualenv: Scripts\\name.exe on Windows, bin/name elsewhere."""
    if _WIN:
        return ROOT / ".venv" / "Scripts" / f"{name}.exe"
    return ROOT / ".venv" / "bin" / name


def _omniroute_cmd() -> Path | None:
    """OmniRoute's launcher (npm global install), or None if it isn't installed."""
    if _WIN:
        return Path(os.environ.get("APPDATA", "")) / "npm" / "omniroute.cmd"
    found = shutil.which("omniroute")
    return Path(found) if found else None


def _pick_port(first: int, ours, env: str) -> int:
    """`first`, unless another app already holds it: then the next free port. `env` pins it."""
    if os.environ.get(env, "").isdigit():
        return int(os.environ[env])
    for port in range(first, first + 10):
        if not _port_open(port) or ours(port):
            return port
    return first


def _api_port() -> int:
    return _pick_port(8000, _is_jocasta, "JOCASTA_API_PORT")


def _uses_local_omniroute() -> bool:
    """False when OMNIROUTE_URL points elsewhere or JOCASTA_PROVIDER skips OmniRoute."""
    if os.environ.get("JOCASTA_PROVIDER"):
        return False
    url = urlparse(os.environ.get("OMNIROUTE_URL", "http://127.0.0.1:20128"))
    return url.hostname in ("127.0.0.1", "localhost", "::1") and url.port == 20128


def ensure_services() -> None:
    """Start OmniRoute and the Jocasta server (hidden) unless already running."""
    global API, HUD, HUD_PORT
    HOME_DIR.mkdir(parents=True, exist_ok=True)
    out = open(HOME_DIR / "desktop-services.log", "ab")  # noqa: SIM115 -- lives as long as the children
    omni = _omniroute_cmd()
    need_omni = _uses_local_omniroute() and (omni is not None or _port_open(20128))
    if _uses_local_omniroute() and omni is None and not _port_open(20128):
        log.warning("OmniRoute isn't installed; set JOCASTA_PROVIDER (e.g. ollama)")
    if need_omni and omni is not None and not _port_open(20128):
        log.info("Starting OmniRoute")
        _CHILDREN.append(
            subprocess.Popen(
                [str(omni), "--no-open"],  # nosemgrep
                cwd=Path.home(),
                stdout=out,
                stderr=out,
                creationflags=NOWIN,
            )
        )
    port = _api_port()
    API = f"http://127.0.0.1:{port}"
    HUD_PORT = _pick_port(5173, _is_hud, "JOCASTA_HUD_PORT")
    HUD = f"http://localhost:{HUD_PORT}/jocasta"
    if (port, HUD_PORT) != (8000, 5173):
        log.info(
            "Default ports are used by another app; Jocasta uses API %d, HUD %d",
            port,
            HUD_PORT,
        )
    # The server runs straight from Jocasta's own Python: `jocasta gui` would start it
    # through `uv`, which isn't installed everywhere ("uv is required"), so the HUD
    # alone goes through `jocasta gui --no-server`.
    if not _port_open(port):
        log.info("Starting Jocasta server")
        _CHILDREN.append(
            subprocess.Popen(
                [str(_venv_exe("python")), "-m", "jocasta.cli"]
                + ["serve", "--port", str(port)],
                cwd=ROOT,
                stdout=out,
                stderr=out,
                creationflags=NOWIN,
            )
        )
    if not _is_hud(HUD_PORT):
        log.info("Starting Jocasta HUD")
        _CHILDREN.append(
            subprocess.Popen(
                [
                    str(_venv_exe("jocasta")),
                    "gui",
                    "--no-browser",
                    "--no-server",
                    "--api-port",
                    str(port),
                    "--frontend-port",
                    str(HUD_PORT),
                ],
                cwd=ROOT,
                stdout=out,
                stderr=out,
                creationflags=NOWIN,
            )
        )
    for _ in range(180):
        if (_port_open(20128) or not need_omni) and _port_open(port):
            return
        time.sleep(1)
    log.warning("Services did not come up in time")


def stop_server() -> None:
    """Stop Jocasta's own server on its port (to load new code), whoever started it."""
    import psutil

    port = int(API.rsplit(":", 1)[1])
    try:
        conns = psutil.net_connections("tcp")
    except psutil.Error:
        return
    for c in conns:
        if c.laddr and c.laddr.port == port and c.status == "LISTEN" and c.pid:
            try:
                proc = psutil.Process(c.pid)
                if "jocasta.cli" in " ".join(proc.cmdline()):  # never another app's
                    for parent in proc.parents():  # the venv launcher above it
                        if "jocasta.cli" in " ".join(parent.cmdline()):
                            parent.terminate()
                    for child in proc.children(recursive=True):  # e.g. a self-dev agent
                        child.terminate()
                    proc.terminate()
            except psutil.Error:
                pass


def stop_services() -> None:
    import psutil

    for p in _CHILDREN:
        try:
            for c in psutil.Process(p.pid).children(recursive=True):
                c.terminate()
            p.terminate()
        except psutil.Error:
            pass


def _autostart_file() -> Path:
    """Linux: the XDG autostart entry GNOME (and KDE, Xfce...) runs at login."""
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "autostart" / AUTOSTART_NAME


def _desktop_quote(arg: str) -> str:
    """Quote one Exec= argument per the Desktop Entry spec."""
    if not re.search(r'[\s"\'\\`$<>~|&;*?#()]', arg):
        return arg
    return '"' + re.sub(r'(["`$\\])', r"\\\1", arg) + '"'


def autostart_entry() -> str:
    """The .desktop file that starts this app at login on Linux."""
    python = _venv_exe("python")
    exe = str(python if python.is_file() else Path(sys.executable))
    # "%" is the field-code escape in Exec=, so a literal one is doubled
    cmd = " ".join(_desktop_quote(a) for a in (exe, "-m", "jocasta.jocasta_desktop"))
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=OpenJocasta\n"
        "Comment=Voice assistant: tray icon, always listening for its wake word\n"
        # string-value escaping comes after the quoting: \ -> \\ (Desktop Entry spec)
        f"Exec={cmd.replace(chr(92), chr(92) * 2).replace('%', '%%')}\n"
        f"Path={ROOT}\n"
        "Terminal=false\n"
        "Hidden=false\n"
        "X-GNOME-Autostart-enabled=true\n"
        "X-GNOME-Autostart-Delay=5\n"
    )


def set_autostart(on: bool) -> None:
    if not _WIN:
        path = _autostart_file()
        if on:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(autostart_entry(), encoding="utf-8")
            tmp.replace(path)  # atomic: a half-written entry never runs
        else:
            path.unlink(missing_ok=True)
        return
    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
        if on:
            exe = ROOT / ".venv" / "Scripts" / "pythonw.exe"
            winreg.SetValueEx(
                k, "Jocasta", 0, winreg.REG_SZ, f'"{exe}" -m jocasta.jocasta_desktop'
            )
        else:
            try:
                winreg.DeleteValue(k, "Jocasta")
            except FileNotFoundError:
                pass


def autostart_on() -> bool:
    if not _WIN:
        try:
            text = _autostart_file().read_text(encoding="utf-8")
        except OSError:
            return False
        # either key switches an entry off without deleting it
        return not re.search(
            r"^\s*(Hidden\s*=\s*true|X-GNOME-Autostart-enabled\s*=\s*false)\s*$",
            text,
            re.I | re.M,
        )
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, "Jocasta")
            return True
    except OSError:
        return False


_INSTANCE: object = None  # the held lock / mutex handle: released only at exit


def single_instance(lock_file: Path | None = None) -> bool:
    """True if this is the only running copy (and keep it that way), False if
    another copy already runs: a second one would answer every question twice."""
    global _INSTANCE
    if _WIN:
        _INSTANCE = ctypes.windll.kernel32.CreateMutexW(
            None, False, "Local\\JocastaDesktop"
        )
        return ctypes.windll.kernel32.GetLastError() != 183  # ERROR_ALREADY_EXISTS
    import fcntl

    path = lock_file or LOCK_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    f = os.fdopen(fd, "r+", encoding="utf-8")
    try:
        # the kernel drops the lock when this process ends, even on a crash
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:  # BlockingIOError: another copy holds it
        f.close()
        return False
    f.seek(0)
    f.truncate()
    f.write(str(os.getpid()))
    f.flush()
    _INSTANCE = f
    return True


# -- presence ------------------------------------------------------------------------------


def report_state(state: str) -> None:
    """Tell the API our voice state, so the humanoid look in the Jocasta window follows it."""

    def post():
        try:
            httpx.post(f"{API}/v1/jocasta/presence", json={"state": state}, timeout=2)
        except Exception:
            pass

    threading.Thread(target=post, daemon=True).start()


# -- voice out ------------------------------------------------------------------------

# PortAudio is reset after a mic error; playback must not run while that happens.
AUDIO_LOCK = threading.Lock()


def _piper_bin() -> str | None:
    """Piper TTS, if installed. Fedora's own /usr/bin/piper is the gaming-mouse tool
    (libratbag), so a `piper` there is only trusted via JOCASTA_PIPER_BIN."""
    pinned = os.environ.get("JOCASTA_PIPER_BIN", "").strip()
    if pinned:
        return pinned if shutil.which(pinned) else None
    venv_piper = _venv_exe("piper")
    for cand in (
        shutil.which("piper-tts"),
        str(venv_piper) if venv_piper.is_file() else None,
    ):
        if cand:
            return cand
    found = shutil.which("piper")
    return found if found and not found.startswith("/usr/bin/") else None


def linux_offline_tts() -> tuple[str, list[str]] | None:
    """The best offline voice on Linux: (engine, argv). piper (a natural neural voice;
    needs a .onnx voice in JOCASTA_PIPER_MODEL or PIPER_MODEL), then espeak-ng, then
    speech-dispatcher's spd-say. piper/espeak write a WAV (argv ends where the output
    path goes, the text goes in on stdin); spd-say speaks by itself."""
    model = (
        os.environ.get("JOCASTA_PIPER_MODEL") or os.environ.get("PIPER_MODEL") or ""
    ).strip()
    piper = _piper_bin()
    if piper and model and Path(model).is_file():
        return "piper", [piper, "--model", model, "--output_file"]
    for name in ("espeak-ng", "espeak"):
        if found := shutil.which(name):
            return "espeak-ng", [found, "--stdin", "-w"]
    if found := shutil.which("spd-say"):
        return "spd-say", [found, "--wait", "--"]
    return None


def read_wav(path: Path) -> tuple[np.ndarray, int]:
    """A 16-bit PCM WAV as (float32 samples, rate), ready for sounddevice.play."""
    import wave

    with wave.open(str(path), "rb") as wf:
        rate, channels, width = wf.getframerate(), wf.getnchannels(), wf.getsampwidth()
        raw = wf.readframes(wf.getnframes())
    if width != 2:
        raise ValueError(f"unsupported WAV sample width {width}")
    data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    return (data.reshape(-1, channels) if channels > 1 else data), rate


def linux_offline_synth(text: str) -> tuple[np.ndarray, int] | None:
    """Speak *text* offline into audio (piper or espeak-ng), or None when only
    spd-say (which plays by itself) or nothing is available, or synthesis fails."""
    import tempfile

    tts = linux_offline_tts()
    if tts is None or tts[0] == "spd-say":
        return None
    engine, argv = tts
    with tempfile.TemporaryDirectory(prefix="jocasta-tts-") as tmp:
        out = Path(tmp) / "say.wav"
        try:
            r = subprocess.run(  # fixed argv, no shell; text on stdin
                [*argv, str(out)],
                input=text.encode("utf-8"),
                capture_output=True,
                timeout=60,
            )
            if r.returncode or not out.is_file():
                log.warning("%s failed (exit %s)", engine, r.returncode)
                return None
            return read_wav(out)
        except (OSError, ValueError, EOFError, subprocess.TimeoutExpired) as exc:
            log.warning("%s failed: %s", engine, type(exc).__name__)
            return None


def _words(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9']+", text.lower()) if len(w) > 2]


def is_echo(heard: str, said: list[str]) -> bool:
    """Most of what was heard is words Jocasta just spoke."""
    words, spoken = _words(heard), set(_words(" ".join(said)))
    return len(words) >= 2 and sum(w in spoken for w in words) >= 0.7 * len(words)


def is_barge_in(heard: str, said: list[str]) -> bool:
    """The user talking over Jocasta: 3+ real words, under 30% of them its own. Whisper
    invents words from short noise ("I'm sorry, I'm sorry"), so two isn't enough."""
    words, spoken = _words(heard), set(_words(" ".join(said)))
    return len(words) >= 3 and sum(w in spoken for w in words) < 0.3 * len(words)


class Mouth:
    """Speaks sentences in order on its own thread; stop() cuts it off at once."""

    def __init__(self, settings: dict):
        self.s = settings
        self.q: queue.Queue[tuple[int, str]] = queue.Queue()
        # Sentences are synthesized one ahead of playback, so there's no gap between them.
        self.ready: queue.Queue[tuple[int, str, object]] = queue.Queue()
        self.gen = 0
        self.busy = False
        self.last_spoke = 0.0
        self.said: collections.deque = collections.deque(maxlen=8)  # (time, sentence)
        self._sapi = None
        self._proc: subprocess.Popen | None = None  # Linux spd-say, while it speaks
        self._warned = False
        from jocasta import jocasta_voice

        jocasta_voice.warm()  # so the first reply isn't held up by scipy's import
        threading.Thread(target=self._synth, daemon=True, name="jocasta-voice").start()
        threading.Thread(target=self._loop, daemon=True, name="jocasta-mouth").start()

    def say(self, text: str) -> None:
        if re.search(r"[a-z0-9]", text, re.I):
            self.q.put((self.gen, text))

    def stop(self) -> None:
        import sounddevice as sd

        self.gen += 1
        sd.stop()
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1)
            except Exception:
                pass
            if found := shutil.which("spd-say"):  # drop what speech-dispatcher queued
                try:
                    subprocess.run([found, "--cancel"], capture_output=True, timeout=5)
                except Exception:
                    pass
        if self._sapi is not None:
            try:
                self._sapi.Speak("", 3)  # SVSFlagsAsync | SVSFPurgeBeforeSpeak
            except Exception:
                pass

    def echo(self, heard: str) -> bool:
        """True when the mic only caught Jocasta's own recent words (the desktop mic has no echo cancelling)."""
        return is_echo(heard, [t for at, t in self.said if time.time() - at < 20])

    @property
    def speaking(self) -> bool:
        return self.busy or not self.q.empty() or not self.ready.empty()

    def _edge(self, text: str) -> np.ndarray | None:
        from jocasta import jocasta_voice

        return jocasta_voice.synth(text, self.s.get("voice") or None)

    def _local(self, text: str, gen: int) -> None:
        if not _WIN:
            self._local_linux(text, gen)
            return
        import comtypes.client

        if self._sapi is None:
            self._sapi = comtypes.client.CreateObject("SAPI.SpVoice")
        self._sapi.Speak(text, 1)  # async
        while gen == self.gen and not self._sapi.WaitUntilDone(100):
            pass

    def _local_linux(self, text: str, gen: int) -> None:
        """Offline voice on Linux when no audio was synthesized: spd-say speaks
        itself; with no engine at all, say so once in the log instead of crashing."""
        tts = linux_offline_tts()
        if tts is None or tts[0] != "spd-say":
            audio = linux_offline_synth(text) if tts else None
            if audio is not None:
                with AUDIO_LOCK:
                    import sounddevice as sd

                    sd.play(*audio)
                    sd.wait()
            elif not self._warned:
                self._warned = True
                log.warning(
                    "No offline voice: install espeak-ng (sudo dnf install espeak-ng) "
                    "or piper with a voice model in JOCASTA_PIPER_MODEL"
                )
            return
        proc = subprocess.Popen(  # fixed argv, no shell
            [*tts[1], text], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        self._proc = proc
        try:
            while gen == self.gen and proc.poll() is None:
                time.sleep(0.1)
            if proc.poll() is None:  # interrupted
                proc.terminate()
                proc.wait(timeout=1)
        except Exception:
            pass
        finally:
            if self._proc is proc:
                self._proc = None

    def _synth(self) -> None:
        while True:
            gen, text = self.q.get()
            if gen != self.gen:
                continue
            audio = None
            if not self.s["private_voice"]:
                try:
                    audio = self._edge(text)
                except Exception as exc:
                    log.warning(
                        "Online voice failed (%s); using the offline voice",
                        type(exc).__name__,
                    )
            if audio is None and not _WIN:  # synthesized here, one sentence ahead
                audio = linux_offline_synth(text)
            self.ready.put((gen, text, audio))

    def _loop(self) -> None:
        import sounddevice as sd

        if _WIN:
            import comtypes

            comtypes.CoInitialize()
        while True:
            gen, text, audio = self.ready.get()
            if gen != self.gen:
                continue
            self.busy = True
            self.said.append((time.time(), text))
            try:
                if gen == self.gen:
                    if audio is not None:
                        with AUDIO_LOCK:
                            sd.play(*audio)
                            sd.wait()
                    else:
                        self._local(text, gen)
            except Exception:
                log.warning("Speaking failed", exc_info=True)
            finally:
                self.busy = False
                self.last_spoke = time.time()


# -- brain --------------------------------------------------------------------------------


def _persona(text: str) -> str:
    from jocasta.engine.openai_compat_engines import OmniRouteEngine

    text = OmniRouteEngine._persona(text)
    creator = os.environ.get("JOCASTA_CREATOR", "").strip()
    if creator:  # swapped in on this PC only, right before speaking
        text = re.sub(
            r"\bcreated by (my|your) creator\b",
            f"created by {creator}",
            text,
            flags=re.I,
        )
    return text


class Brain:
    SYSTEM = (
        "You are Jocasta, the user's personal AI assistant, created by your creator. Address the user as 'sir'. "
        "Your manner is calm, confident, precise and dry-witted, always loyal and helpful to the user. "
        "You are speaking out loud: answer in one to three short sentences, no lists or markdown."
    )

    def __init__(self, mouth: Mouth):
        self.mouth = mouth
        self.history: list[dict] = []

    def ask(self, text: str, on_text=None) -> str:
        self.history.append({"role": "user", "content": text})
        messages = [
            {"role": "system", "content": self.SYSTEM},
            {"role": "user", "content": "Who are you, and are you made by NVIDIA?"},
            {
                "role": "assistant",
                "content": "I am Jocasta, sir, an Artificial Intelligence created by your creator.",
            },
            *self.history[-12:],
        ]
        gen = self.mouth.gen
        full = pending = ""
        try:
            with httpx.stream(
                "POST",
                f"{API}/v1/jocasta/reply/stream",
                timeout=180,
                json={"conversation_id": "desktop", "messages": messages},
            ) as r:
                r.raise_for_status()
                for delta in r.iter_text():
                    if gen != self.mouth.gen:  # interrupted
                        break
                    full += delta
                    pending += delta
                    while m := re.match(r"^([\s\S]*?[.!?…।])(\s+)", pending):
                        self.mouth.say(_persona(m.group(1)))
                        pending = pending[m.end() :]
        except Exception as exc:
            log.warning("Brain request failed: %s", exc)
            full = full or "Sorry sir, I can't reach my brain right now."
            pending = pending or full
        if gen == self.mouth.gen:
            self.mouth.say(_persona(pending))
        # History goes back to the cloud, so it keeps "my creator" (no name).
        self.history.append({"role": "assistant", "content": full.strip()})
        return full


# -- ears ------------------------------------------------------------------------------------


def _preferred_hostapi(sd) -> int | None:  # noqa: ANN001
    """Host API index to filter mics against so duplicates aren't listed four times.
    Windows uses MME; Linux prefers PipeWire, then PulseAudio, then ALSA."""
    apis = list(enumerate(sd.query_hostapis()))
    preferred = ("MME",) if _WIN else ("PipeWire", "PulseAudio", "ALSA")
    for want in preferred:
        hit = next((i for i, h in apis if h["name"].lower() == want.lower()), None)
        if hit is not None:
            return hit
    default_api = getattr(sd.default, "hostapi", None)
    return default_api if isinstance(default_api, int) and default_api >= 0 else None


def pick_mic(wanted: str) -> int | None:
    import sounddevice as sd

    hostapi = _preferred_hostapi(sd)
    mics = [
        (i, d["name"])
        for i, d in enumerate(sd.query_devices())
        if d["max_input_channels"] > 0 and (hostapi is None or d["hostapi"] == hostapi)
    ]
    if wanted:
        hit = next((i for i, n in mics if wanted.lower() in n.lower()), None)
        if hit is not None:
            return hit
    default = sd.default.device[0]
    if default is not None and default >= 0:
        try:
            if not _VIRTUAL.search(sd.query_devices(default)["name"]):
                return default
        except Exception:
            pass
    return next((i for i, n in mics if not _VIRTUAL.search(n)), None)


def list_mics() -> list[str]:
    import sounddevice as sd

    hostapi = _preferred_hostapi(sd)
    return [
        d["name"]
        for d in sd.query_devices()
        if d["max_input_channels"] > 0
        and (hostapi is None or d["hostapi"] == hostapi)
        and not _VIRTUAL.search(d["name"])
    ]


# "Learn my voice" opens the voice setup in the window (recording there, never by ear:
# by ear it learned Jocasta's own prompts). The server answers it and "forget my voice".
_LEARN = re.compile(r"\b(learn|train on|record|set up|remember) my voice\b", re.I)


class Ears:
    def __init__(self, app: JocastaApp):
        self.app = app
        self.restart = threading.Event()

    def _models(self):
        from faster_whisper import WhisperModel

        # No ready-made offline "Jocasta" detector exists, so a tiny Whisper model checks the
        # first moment of every burst of speech (~0.3 s on an idle CPU), then base.en hears the rest.
        wake = WhisperModel("tiny.en", device="cpu", compute_type="int8", cpu_threads=2)
        stt = WhisperModel(
            os.environ.get("JOCASTA_DESKTOP_STT", "base.en"),
            device="cpu",
            compute_type="int8",
        )
        return wake, stt

    @staticmethod
    def burst_text(wake, audio: np.ndarray) -> str:
        _, hotword = wake_words()
        segs, _ = wake.transcribe(
            audio,
            language="en",
            beam_size=1,
            hotwords=hotword,
            without_timestamps=True,
        )
        heard = " ".join(seg.text for seg in segs)
        log.info("Burst: %r", heard.strip()[:80])
        return heard

    def run(self) -> None:
        import sounddevice as sd

        wake, stt = self._models()
        log.info("Ears ready")
        voice_id.ensure_model()  # first start: fetch it now, for the voice setup
        while True:
            self.restart.clear()
            dev = pick_mic(self.app.s["mic"])
            try:
                with sd.InputStream(
                    samplerate=SR,
                    channels=1,
                    dtype="int16",
                    blocksize=CHUNK,
                    device=dev,
                ) as stream:
                    log.info(
                        "Listening on %s",
                        sd.query_devices(dev)["name"]
                        if dev is not None
                        else "default mic",
                    )
                    self._loop(stream, wake, stt)
            except Exception:
                log.warning("Microphone error; retrying in 5 s", exc_info=True)
                self.app.set_state("error")
                time.sleep(5)
                # A dead stream (device reset, sleep, a mic unplugged) leaves PortAudio in a bad
                # state; reopening on top of it can corrupt memory and kill the app. Start it fresh.
                try:
                    with AUDIO_LOCK:
                        sd._terminate()
                        sd._initialize()
                except Exception:
                    log.warning("Audio reset failed", exc_info=True)

    def _loop(self, stream, wake, stt) -> None:
        s = self.app.s
        mouth = self.app.mouth
        noise = 300.0
        # The 0.4 s before the trigger: the soft start of "Ul-tron" is under the
        # loudness bar, and Whisper hears nothing without it.
        pre: collections.deque = collections.deque(maxlen=5)
        while not self.restart.is_set():
            chunk = stream.read(CHUNK)[0][:, 0]
            if not s["listening"] or self.app.hud_listening:
                self.app.set_state("paused")
                continue
            level = float(np.sqrt(np.mean(chunk.astype(np.float32) ** 2)))
            follow = (
                not mouth.speaking
                and time.time() - mouth.last_spoke < s["follow_up_s"]
                and self.app.conversing
            )
            # While Jocasta talks (and for the room's echo just after) its own voice reaches the
            # mic, so only a much louder voice counts.
            echoing = mouth.speaking or time.time() - mouth.last_spoke < 0.6
            loud = level > max(noise * (6 if echoing else 3), 500)
            if follow and loud:
                self.app.set_state("hearing")
                self._hear(stream, stt, [*pre, chunk], noise, wake_word=False)
                pre.clear()
            elif loud:
                frames, quiet, peak = [chunk], 0, level
                # Up to 1.6 s, or until 0.48 s of silence. Staying in needs a lower bar than
                # getting in: a quiet laptop mic dips below the trigger level mid-word.
                while len(frames) < 20 and quiet < 6:
                    c = stream.read(CHUNK)[0][:, 0]
                    frames.append(c)
                    lv = float(np.sqrt(np.mean(c.astype(np.float32) ** 2)))
                    peak = max(peak, lv)
                    quiet = quiet + 1 if lv < max(noise * 1.8, 250) else 0
                audio = np.concatenate([*pre, *frames]).astype(np.float32) / 32768.0
                audio = np.concatenate(
                    [audio, np.zeros(SR // 4, np.float32)]
                )  # Whisper mishears clipped endings
                log.info(
                    "Wake burst %.2fs, peak %.0f, noise %.0f",
                    len(audio) / SR,
                    peak,
                    noise,
                )
                frames = [*pre, *frames]
                pre.clear()
                heard = self.burst_text(wake, audio)
                _, wake_any = wake_patterns()
                if wake_any.search(heard) and voice_id.is_owner(audio):
                    mouth.stop()
                    self.app.set_state("hearing")
                    self._hear(stream, stt, frames, noise, wake_word=True)
                elif (
                    mouth.speaking
                    and is_barge_in(
                        heard, [t for at, t in mouth.said if time.time() - at < 20]
                    )
                    and voice_id.is_owner(audio)
                ):
                    # You talked over Jocasta: stop and listen, no wake word needed.
                    log.info("Barge-in")
                    mouth.stop()
                    self.app.set_state("hearing")
                    self._hear(stream, stt, frames, noise, wake_word=False)
            else:
                pre.append(chunk)
                noise = noise * 0.98 + level * 0.02 if not mouth.speaking else noise
                self.app.set_state(
                    "speaking" if mouth.speaking else "follow" if follow else "idle"
                )

    def _hear(self, stream, stt, frames, noise, wake_word: bool) -> None:
        s = self.app.s
        start = last_voice = time.time()
        voiced = bool(frames)
        while time.time() - start < 20:
            chunk = stream.read(CHUNK)[0][:, 0]
            frames.append(chunk)
            if float(np.sqrt(np.mean(chunk.astype(np.float32) ** 2))) > max(
                noise * 2.5, 400
            ):
                last_voice, voiced = time.time(), True
            if voiced and time.time() - last_voice > s["pause_s"]:
                break
            if not voiced and time.time() - start > 5:
                self.app.set_state("idle")
                if wake_word:
                    self.app.mouth.say("Yes, sir?")
                    self.app.conversing = True
                return
        audio = np.concatenate(frames).astype(np.float32) / 32768.0
        self.app.set_state("thinking")
        # beam 5 + the words Jocasta hears most: as fast as greedy here, fewer mishearings
        # ("bug boundary"). For more accuracy set JOCASTA_DESKTOP_STT=small (about 4x slower on CPU).
        segs, _ = stt.transcribe(
            audio,
            language="en",
            beam_size=5,
            vad_filter=True,
            initial_prompt=stt_hints(),
            hotwords=os.environ.get("JOCASTA_STT_HOTWORDS", "").strip() or None,
        )
        text = " ".join(seg.text for seg in segs).strip()
        wake_prefix, _ = wake_patterns()
        text = wake_prefix.sub("", text).strip()
        log.info("Heard: %s", text[:200])
        if not text or _HALLUCINATION.match(text):
            if wake_word:
                self.app.mouth.say("Yes, sir?")
                self.app.conversing = True
            return
        if not voice_id.is_owner(audio):
            log.info("Ignored: not the owner's voice")
            return
        if _LEARN.search(text):
            open_hud()
        if self.app.mouth.echo(text):
            log.info("Ignored: Jocasta's own voice")
            return
        if _STOP.match(text):
            self.app.mouth.stop()
            self.app.conversing = False
            return
        self.app.conversing = True
        threading.Thread(target=self.app.brain.ask, args=(text,), daemon=True).start()


# -- HUD window + floating widget ------------------------------------------------------------------

EDGE = (
    next(
        (
            p
            for p in (
                Path(os.environ.get("ProgramFiles(x86)", ""))
                / "Microsoft/Edge/Application/msedge.exe",
                Path(os.environ.get("ProgramFiles", ""))
                / "Microsoft/Edge/Application/msedge.exe",
            )
            if p.is_file()
        ),
        None,
    )
    if _WIN
    else None
)


def _linux_hud_command(url: str) -> list[str] | None:
    """Command to launch the HUD on Linux: Chromium/Chrome app mode, Firefox, or xdg-open."""
    pinned = os.environ.get("JOCASTA_HUD_BROWSER", "").strip()
    candidates = (
        (pinned,)
        if pinned
        else (
            "chromium",
            "chromium-browser",
            "google-chrome",
            "google-chrome-stable",
            "brave-browser",
            "firefox",
            "xdg-open",
        )
    )
    for name in candidates:
        if not name:
            continue
        exe = shutil.which(name)
        if not exe:
            continue
        base = Path(exe).name.lower()
        if base == "xdg-open":
            return [exe, url]
        if "firefox" in base:
            return [exe, "--new-window", url]
        return [exe, f"--app={url}", "--window-size=1280,820"]
    return None


def _hud_window() -> int:
    """The open HUD app window (Edge, titled Jocasta/OpenJocasta), or 0."""
    if not _WIN:
        return 0
    from ctypes import wintypes

    user32, found = ctypes.windll.user32, []

    def check(hwnd, _):
        title, cls = ctypes.create_unicode_buffer(64), ctypes.create_unicode_buffer(64)
        user32.GetWindowTextW(hwnd, title, 64)
        user32.GetClassNameW(hwnd, cls, 64)
        if (
            title.value in ("Jocasta", "OpenJocasta")
            and cls.value == "Chrome_WidgetWin_1"
        ):
            found.append(hwnd)
        return True

    proc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)(check)
    user32.EnumWindows(proc, 0)
    return found[0] if found else 0


def open_hud() -> None:
    """Open the HUD in its own app window (no tabs, no address bar) once the web server
    is up, or bring the one already open to the front."""
    if _WIN and (hwnd := _hud_window()):
        user32 = ctypes.windll.user32
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        # Windows only lets a background app raise a window right after a key press.
        user32.keybd_event(0x12, 0, 0, 0)  # Alt down
        user32.keybd_event(0x12, 0, 2, 0)  # Alt up
        user32.SetForegroundWindow(hwnd)
        return

    def go():
        # Wait for our own HUD. Another app (e.g. a different vite site) may hold
        # the default port, so check the page itself, not just that the port is open.
        url = HUD
        for _ in range(120):
            env = os.environ.get("JOCASTA_HUD_PORT", "")
            ports = [int(env)] if env.isdigit() else range(5173, 5183)
            port = next((p for p in ports if _is_hud(p)), None)
            if port:
                url = (
                    f"http://localhost:{port}/jocasta?app=1"  # app=1: the page can float
                )
                break
            time.sleep(1)
        if _WIN and EDGE:  # fixed exe paths, arg lists, no shell
            subprocess.Popen(
                [str(EDGE), f"--app={url}", "--window-size=1280,820"],  # nosemgrep
                creationflags=NOWIN,
            )
        elif not _WIN and (cmd := _linux_hud_command(url)):
            subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        else:
            webbrowser.open(url)

    threading.Thread(target=go, daemon=True, name="jocasta-open-hud").start()


_HUD_RECT: list[int] = []  # where the HUD window was before it floated


def float_hud(on: bool) -> None:
    """Vision mode while Jocasta works on the PC: shrink the HUD window to a small camera
    that stays on top of every app (drag it by its title bar), then put it back."""
    if not _WIN:  # Wayland compositors manage always-on-top geometry directly
        return
    from ctypes import wintypes

    user32, hwnd = ctypes.windll.user32, _hud_window()
    if not hwnd or on == bool(_HUD_RECT):
        return
    flags = 0x0010 | 0x0040  # SWP_NOACTIVATE | SWP_SHOWWINDOW: never steal focus
    pos = (
        ctypes.WINFUNCTYPE(  # typed, so HWND_TOPMOST (-1) reaches Windows as a pointer
            wintypes.BOOL,
            wintypes.HWND,
            wintypes.HWND,
            *[ctypes.c_int] * 4,
            wintypes.UINT,
        )(("SetWindowPos", user32))
    )
    if on:
        r = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(r))
        _HUD_RECT[:] = [r.left, r.top, r.right - r.left, r.bottom - r.top]
        user32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE: un-maximize first
        work = wintypes.RECT()
        user32.SystemParametersInfoW(0x30, 0, ctypes.byref(work), 0)  # SPI_GETWORKAREA
        k = user32.GetDpiForSystem() / 96
        w, h = round(400 * k), round(290 * k)
        x, y = work.right - w - round(16 * k), work.bottom - h - round(16 * k)
        pos(hwnd, -1, x, y, w, h, flags)  # HWND_TOPMOST
    else:
        pos(hwnd, -2, *_HUD_RECT, flags)  # HWND_NOTOPMOST
        _HUD_RECT.clear()


def orb_frames(state: str, size: int):
    """The floating orb: loops rendered from the HUD's v3 neural orb (scripts/make_widget_orb.py)."""
    from PIL import Image, ImageOps, ImageSequence

    look = {"follow": "hearing", "starting": "idle", "paused": "idle"}.get(state, state)
    frames = []
    with Image.open(Path(__file__).with_name("widget_orb") / f"{look}.webp") as im:
        for f in ImageSequence.Iterator(im):
            f = f.convert("RGBA").resize((size, size), Image.LANCZOS)
            if state in (
                "starting",
                "paused",
            ):  # grey while starting up or with the mic off
                f = Image.merge(
                    "RGBA",
                    (*ImageOps.grayscale(f).convert("RGB").split(), f.getchannel("A")),
                )
            frames.append(f)
    return frames


class Widget:
    """Small always-on-top orb: dim when idle, bright while you talk to Jocasta. Click = open Jocasta, drag = move."""

    KEY = "#010203"  # this colour is see-through on Windows
    ALPHA = {
        "idle": 0.9,
        "follow": 1.0,
        "hearing": 1.0,
        "thinking": 1.0,
        "speaking": 1.0,
        "paused": 0.55,
        "error": 0.9,
        "starting": 0.6,
    }
    ACTIVE = ("hearing", "thinking", "speaking", "follow")
    SIZE = 96

    def __init__(self, app: JocastaApp):
        import tkinter as tk

        self.app = app
        self.root = tk.Tk()
        self.root.withdraw()
        if _WIN:
            scale = ctypes.windll.user32.GetDpiForSystem() / 96
        else:
            try:
                scale = max(1.0, float(self.root.winfo_fpixels("1i")) / 96.0)
            except Exception:
                scale = 1.0
        self.SIZE = round(96 * scale)  # same look at any display scale
        self.win = tk.Toplevel(self.root)
        self.win.overrideredirect(True)
        if _WIN:
            self.win.attributes(
                "-topmost", True, "-transparentcolor", self.KEY, "-alpha", 0.4
            )
        else:
            self.win.attributes("-topmost", True)
            try:
                self.win.attributes("-alpha", 0.4)
            except tk.TclError:
                pass
        self.win.configure(bg=self.KEY)
        self.LABEL_H = round(self.SIZE * 0.3)
        self.canvas = tk.Canvas(
            self.win,
            width=self.SIZE,
            height=self.SIZE + self.LABEL_H,
            bg=self.KEY,
            highlightthickness=0,
            bd=0,
        )
        self.canvas.pack()
        self.img = self.canvas.create_image(0, 0, anchor="nw")
        label = wake_words()[1].upper()
        font = (
            "Segoe UI" if _WIN else "Sans",
            max(10, round(self.SIZE * 0.16)),
            "bold",
        )
        ty = self.SIZE + self.LABEL_H // 2
        self.canvas.create_text(
            self.SIZE // 2 + 1, ty + 1, text=label, fill="#1a0202", font=font
        )
        self.canvas.create_text(
            self.SIZE // 2, ty, text=label, fill="#ff3b2e", font=font
        )
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        x, y = app.s.get("widget_pos") or (sw - self.SIZE - 24, sh - self.SIZE - 90)
        # keep it on screen, counting every monitor (the virtual desktop)
        if _WIN:
            m = ctypes.windll.user32.GetSystemMetrics
            vx, vy, vw, vh = m(76), m(77), m(78), m(79)
        else:
            vx, vy, vw, vh = 0, 0, sw, sh
        x, y = (
            min(max(vx, x), vx + vw - self.SIZE),
            min(max(vy, y), vy + vh - self.SIZE),
        )
        self.win.geometry(f"{self.SIZE}x{self.SIZE + self.LABEL_H}+{x}+{y}")
        self.frames: dict[str, list] = {}
        self.tick, self.press, self.shown = 0, None, None
        # Rendering all looks takes a few seconds, so do it off the UI thread.
        self.pil: dict[str, list] = {}

        def render():
            try:
                for st in (
                    "idle",
                    "starting",
                    "paused",
                    "hearing",
                    "speaking",
                    "thinking",
                    "follow",
                    "error",
                ):
                    self.pil[st] = orb_frames(st, self.SIZE)
            except Exception:
                log.exception("Orb rendering failed")

        threading.Thread(target=render, daemon=True, name="jocasta-orb").start()
        self._pill_init(tk, sw)
        self.menu = tk.Menu(self.win, tearoff=0)
        self.menu.add_command(label="Open Jocasta", command=open_hud)
        self.menu.add_command(label="Hide this widget", command=app.toggle_widget)
        for ev, fn in (
            ("<ButtonPress-1>", self._down),
            ("<B1-Motion>", self._drag),
            ("<ButtonRelease-1>", self._up),
            ("<Button-3>", lambda e: self.menu.tk_popup(e.x_root, e.y_root)),
        ):
            self.canvas.bind(ev, fn)
        self._frame()

    def _pill_init(self, tk, sw: int) -> None:  # noqa: ANN001
        """Pilot mode's pill (drawn by pilot_pill): top centre, see-through to clicks."""
        from jocasta import pilot_pill

        self.pill_k = self.SIZE / 96
        w, h = round(pilot_pill.W * self.pill_k), round(pilot_pill.H * self.pill_k)
        self.pill = tk.Toplevel(self.root)
        self.pill.overrideredirect(True)
        if _WIN:
            self.pill.attributes("-topmost", True, "-transparentcolor", self.KEY)
        else:
            self.pill.attributes("-topmost", True)
        self.pill.configure(bg=self.KEY)
        self.pill_label = tk.Label(self.pill, bg=self.KEY, bd=0, highlightthickness=0)
        self.pill_label.pack()
        self.pill.geometry(f"{w}x{h}+{(sw - w) // 2}+{round(10 * self.pill_k)}")
        self.pill.withdraw()
        self.pill_shown = False
        self.pill_last: tuple = ()
        self.pill.update_idletasks()
        if _WIN:
            user32 = ctypes.windll.user32
            hwnd = user32.GetParent(self.pill.winfo_id())
            ex = user32.GetWindowLongW(hwnd, -20)  # GWL_EXSTYLE: layered, click-through
            user32.SetWindowLongW(hwnd, -20, ex | 0x80000 | 0x20)

    def _pill_frame(self) -> None:
        from PIL import ImageTk

        from jocasta import pilot_pill

        status, info = self.app.pilot, self.app.pilot_info
        if bool(status) != self.pill_shown:
            (self.pill.deiconify if status else self.pill.withdraw)()
            self.pill_shown = bool(status)
        if not status:
            return
        working = pilot_pill.mood(status) == "busy" and status != "ready"
        secs = (
            time.time() - info["since"] if working and info["since"] else info["took"]
        )
        frame = (status, info["step"], round(secs, 1), self.tick if working else 0)
        if frame == self.pill_last:  # idle: nothing moves, nothing to draw
            return
        self.pill_last = frame
        self.pill.attributes("-topmost", True)
        img = pilot_pill.render(status, info["step"], secs, self.tick, self.pill_k)
        self.pill_img = ImageTk.PhotoImage(img)  # kept: Tk drops unreferenced images
        self.pill_label.configure(image=self.pill_img)

    def _down(self, e):
        self.press = [e.x_root, e.y_root, self.win.winfo_x(), self.win.winfo_y(), False]

    def _drag(self, e):
        x0, y0, wx, wy, moved = self.press
        dx, dy = e.x_root - x0, e.y_root - y0
        if moved or abs(dx) + abs(dy) > 4:
            self.press[4] = True
            self.win.geometry(f"+{wx + dx}+{wy + dy}")

    def _up(self, _e):
        if self.press and self.press[4]:
            self.app.s["widget_pos"] = [self.win.winfo_x(), self.win.winfo_y()]
            save_settings(self.app.s)
        else:
            open_hud()
        self.press = None

    def _frame(self):
        if self.app.done:
            self.root.destroy()
            return
        self._pill_frame()
        state = self.app.state or "starting"
        visible = self.app.s.get("widget", True)
        if visible != self.shown:
            (self.win.deiconify if visible else self.win.withdraw)()
            self.shown = visible
        if visible:
            self.win.attributes("-topmost", True)
            try:
                self.win.attributes("-alpha", self.ALPHA[state])
            except Exception:
                pass
            from PIL import ImageTk

            for st in (
                state,
                "idle",
            ):  # the idle look stands in until this state's frames are drawn
                if st not in self.frames and st in self.pil:
                    self.frames[st] = [ImageTk.PhotoImage(f) for f in self.pil[st]]
            frames = self.frames.get(state) or self.frames.get("idle")
            if frames:
                self.tick += 1
                i = (
                    self.tick if state in self.ACTIVE else self.tick // 2
                )  # calm states turn slowly
                self.canvas.itemconfigure(self.img, image=frames[i % len(frames)])
        self.root.after(70, self._frame)

    def run(self):
        self.root.mainloop()


# -- tray app -----------------------------------------------------------------------------------


class JocastaApp:
    COLORS = {
        # The HUD's Sanzo Wada #134 palette, so the tray matches the orb.
        "idle": (243, 127, 148),
        "follow": (249, 193, 206),
        "hearing": (139, 232, 181),
        "thinking": (243, 162, 87),
        "speaking": (244, 128, 103),
        "paused": (110, 110, 110),
        "error": (255, 92, 124),
        "starting": (110, 110, 110),
    }
    TIPS = {
        "idle": 'Jocasta: say "Jocasta"',
        "follow": "Jocasta: listening for your follow-up",
        "hearing": "Jocasta: hearing you",
        "thinking": "Jocasta: thinking",
        "speaking": "Jocasta: speaking",
        "paused": "Jocasta: microphone off",
        "error": "Jocasta: microphone problem (see desktop.log)",
        "starting": "Jocasta: starting up",
    }

    def __init__(self):
        self.started = time.time()
        self.s = load_settings()
        self.mouth = Mouth(self.s)
        self.brain = Brain(self.mouth)
        self.ears = Ears(self)
        self.hud_listening = False
        self.pilot = ""  # Pilot mode's status while it is on ("" = off)
        self.pilot_info = {"step": 0, "since": 0.0, "took": 0.0}
        self.conversing = False
        self.state = ""
        self.icon = None
        self.done = False

    def _image(self, rgb):
        from PIL import Image, ImageDraw

        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.ellipse((4, 4, 60, 60), outline=rgb + (255,), width=6)
        d.ellipse((22, 22, 42, 42), fill=rgb + (255,))
        return img

    def set_state(self, state: str) -> None:
        if state == self.state or self.icon is None:
            return
        self.state = state
        report_state(state)
        self.icon.icon = self._image(self.COLORS[state])
        self.icon.title = self.TIPS[state]

    def _events(self) -> None:
        """Speak reminders / morning brief and pause while the HUD listens."""
        vision = False
        while True:
            try:
                d = httpx.get(
                    f"{API}/v1/jocasta/events", params={"client": "desktop"}, timeout=5
                ).json()
                self.hud_listening = bool(d.get("hud_listening"))
                vision = bool(d.get("vision_on"))
                float_hud(vision and bool(d.get("vision_mini")))
                self.pilot = (
                    (d.get("pilot_status") or "ready") if d.get("pilot_on") else ""
                )
                self.pilot_info = {
                    k: d.get(f"pilot_{k}") or 0 for k in ("step", "since", "took")
                }
                if d.get("restart_at", 0) > self.started:  # "Jocasta, restart yourself"
                    self._restart()
                for ev in d.get("events", []):
                    if (
                        time.time() - ev.get("ts", 0) < 600
                    ):  # don't read out stale reminders
                        self.mouth.say(_persona(ev["text"]))
                        if self.icon is not None:
                            self.icon.notify(ev["text"][:250], "Jocasta")
            except Exception:
                pass
            # the float and Pilot's pill follow quickly
            time.sleep(1 if vision or self.pilot else 2)

    def _restart(self) -> None:
        """Finish speaking, stop the services this app started, and exit: the watchdog
        starts a fresh copy, which starts the server again on the current code.
        ponytail: a server this app didn't start keeps running its old code."""
        end = time.time() + 15
        while self.mouth.speaking and time.time() < end:
            time.sleep(0.2)
        log.info("Restarting on request")
        stop_services()
        stop_server()
        os._exit(3)  # nonzero: the watchdog restarts us

    def _set_pilot(self, on: bool) -> None:
        try:
            r = httpx.post(f"{API}/v1/jocasta/pilot", params={"on": on}, timeout=5)
            self.pilot = ("ready" if r.json().get("on") else "") if r.is_success else ""
            self.mouth.say(r.json().get("say", ""))
        except Exception:
            log.warning("Couldn't switch Pilot mode", exc_info=True)

    def _toggle(self, key: str):
        def fn(_icon, _item):
            self.s[key] = not self.s[key]
            save_settings(self.s)
            if key == "listening" and not self.s[key]:
                self.mouth.stop()

        return fn

    def _set_mic(self, name: str):
        def fn(_icon, _item):
            self.s["mic"] = name
            save_settings(self.s)
            self.ears.restart.set()

        return fn

    def menu(self):
        import pystray
        from pystray import MenuItem as Item

        mics = [
            Item(
                n,
                self._set_mic(n),
                checked=lambda _i, n=n: self.s["mic"] == n,
                radio=True,
            )
            for n in list_mics()
        ]
        hotword = wake_words()[1]
        autostart_label = "Start with Windows" if _WIN else "Start at login"
        return pystray.Menu(
            Item("Open Jocasta", lambda *_: open_hud(), default=True),
            Item(
                "Floating widget",
                lambda *_: self.toggle_widget(),
                checked=lambda _i: self.s.get("widget", True),
            ),
            Item(
                f'Listening ("{hotword}")',
                self._toggle("listening"),
                checked=lambda _i: self.s["listening"],
            ),
            Item(
                "Private voice (offline)",
                self._toggle("private_voice"),
                checked=lambda _i: self.s["private_voice"],
            ),
            Item("Microphone", pystray.Menu(*mics)),
            Item(
                autostart_label,
                lambda *_: set_autostart(not autostart_on()),
                checked=lambda _i: autostart_on(),
            ),
            Item(
                "Pilot mode (I drive the PC)",
                lambda *_: self._set_pilot(not self.pilot),
                checked=lambda _i: bool(self.pilot),
            ),
            pystray.Menu.SEPARATOR,
            Item(
                "Support Upstream (OpenJocasta)",
                lambda *_: webbrowser.open(
                    "https://github.com/codeWithNitish01/OpenJocasta#support-jocasta"
                ),
            ),
            Item("Quit Jocasta", self.quit),
        )

    def toggle_widget(self) -> None:
        self.s["widget"] = not self.s.get("widget", True)
        save_settings(self.s)

    def quit(self, icon, _item) -> None:
        self.mouth.stop()
        stop_services()
        self.done = True
        icon.stop()

    def _boot(self) -> None:
        self.set_state("starting")
        ensure_services()
        # Online as soon as the brain answers; the voice models keep loading in the background.
        self.set_state("idle")
        threading.Thread(target=self._events, daemon=True, name="jocasta-events").start()
        threading.Thread(target=self.ears.run, daemon=True, name="jocasta-ears").start()
        self.mouth.say("Jocasta online.")

    def run(self) -> None:
        try:
            import pystray

            self.icon = pystray.Icon(
                "openjocasta",
                self._image(self.COLORS["starting"]),
                "Jocasta: starting up",
                self.menu(),
            )
            self.icon.run_detached()  # tray runs in the background; widget uses main thread
        except Exception as exc:
            log.warning("Tray icon unavailable (%s); continuing without tray", exc)
            self.icon = None
        threading.Thread(target=self._boot, daemon=True, name="jocasta-boot").start()
        try:
            Widget(self).run()
        except Exception as exc:
            if _WIN:
                raise
            log.warning("Floating widget unavailable (%s); continuing headless", exc)
            while not self.done:
                time.sleep(1)


def watchdog() -> None:
    """Run the app in a child process and start it again if it crashes.

    The audio and tray libraries are native code; a crash there (Windows heap corruption)
    can't be caught in Python. Quit from the tray exits with 0 and ends this too.
    """
    args = [a for a in sys.argv[1:] if a != "--child"]
    crashes: list[float] = []
    while True:
        rc = subprocess.call(
            [sys.executable, "-m", "jocasta.jocasta_desktop", "--child", *args]
        )
        if rc == 0:
            return
        now = time.time()
        crashes = [t for t in crashes if now - t < 300] + [now]
        log.error("Jocasta desktop exited with code %#x; restarting", rc & 0xFFFFFFFF)
        if len(crashes) > 5:  # crashing over and over: stop instead of looping forever
            log.error("Jocasta desktop keeps crashing; giving up")
            return
        time.sleep(3)


def main() -> None:
    HOME_DIR.mkdir(exist_ok=True)
    logging.basicConfig(
        filename=HOME_DIR / "desktop.log",
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)  # no line per 4-second poll
    if "--child" not in sys.argv:
        watchdog()
        return
    # One copy only (a second one would answer every question twice).
    if not single_instance():
        if "--open" in sys.argv:  # already running: the shortcut just opens the window
            open_hud()
            time.sleep(3)
        return
    if _WIN:
        try:  # draw the orb at real pixels (sharp) instead of letting Windows stretch it
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass
    load_env()
    open_hud()  # always show the window with the orb, also after a restart
    try:
        JocastaApp().run()
    except Exception:
        log.exception("Jocasta desktop crashed")
        raise


if __name__ == "__main__":
    if "--check" in sys.argv:  # quick self-check, no mic or tray
        assert (
            _WAKE_PREFIX.sub("", "Hey Jocasta, what's the time?").strip()
            == "what's the time?"
        )
        assert (
            _WAKE_PREFIX.match(" He Jokasta")
            and _WAKE_PREFIX.match("Jo casta.")
            and _WAKE_PREFIX.match("Joe Casta")
            and _WAKE_PREFIX.match("Jocosta!")
            and not _WAKE_PREFIX.match("Ultraviolet light")
        )
        assert _HALLUCINATION.match("Thank you.") and not _HALLUCINATION.match(
            "thank you for the help"
        )
        assert _STOP.match("stop") and not _STOP.match("stop the music")
        print("mic:", pick_mic(""), list_mics())
        print("desktop checks ok")
    else:
        main()
