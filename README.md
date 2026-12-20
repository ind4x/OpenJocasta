# OpenJocasta

A voice assistant that lives on your own machine. Say "Jocasta", ask for something, and it answers out loud or acts on your desktop: volume, media, brightness, apps, startup entries, screen locking. Speech recognition, speaker verification, and the default language model all run locally on Fedora Linux or Windows 10/11, and every service listens only on `127.0.0.1`.

Cloud models (Anthropic Claude, Google Gemini, OpenAI, NVIDIA NIM, OpenRouter) are optional add-ons, not requirements.

## Privacy and Safety Model

- **Audio stays local.** Wake-word detection and `faster-whisper` transcription run on-device; raw audio is never sent out.
- **Owner voice check.** A local WeSpeaker ResNet34 voiceprint verifies who is speaking.
- **Confirm before side effects.** Read-only requests run immediately. State-changing actions (closing apps, deleting temporary files, toggling startup entries, power actions, opening unverified URLs) return a pending confirmation and run only after you approve, following OWASP LLM06 guidance.
- **Loopback only.** Services bind to `127.0.0.1` with CSRF and DNS-rebinding protection, a single-instance lock (`fcntl` on Linux, a named mutex on Windows), and secret redaction.

## Request Flow

```text
[ Microphone / Web HUD (127.0.0.1:5173/jocasta) ]
                        │
                        ▼
┌───────────────────────────────────────────────┐
│     Desktop app and API server (:8000)        │  wake word, STT, tool router, safety gates
└───────────────────────┬───────────────────────┘
          ┌─────────────┴─────────────┐
          ▼                           ▼
┌───────────────────┐       ┌───────────────────┐
│     OS layer      │       │ Inference router  │
│ Linux: wpctl, XDG │       │ Ollama (:11434)   │
│ Windows: UIA, reg │       │ Cloud APIs        │
└─────────┬─────────┘       └─────────┬─────────┘
          └─────────────┬─────────────┘
                        ▼
      [ Spoken reply / confirmed desktop action ]
```

One codebase serves both platforms: OS-specific calls are guarded by `sys.platform`, and platform-only modules (`winreg`, `ctypes.windll`, `comtypes`, `uiautomation`, `fcntl`) are imported only inside their own branch.

## Platform Capabilities

| Area | Fedora Linux | Windows 10/11 |
| :--- | :--- | :--- |
| Audio and media | PipeWire (`wpctl`, `pactl`), `playerctl` | Media and volume keys |
| Brightness | `brightnessctl` | WMI |
| Apps | XDG `.desktop` discovery, `gtk-launch`, `gio` | Start Menu and allow-listed launching, UI Automation clicks and key presses |
| Startup entries | `~/.config/autostart` | `HKCU\...\Run` and `StartupApproved` |
| Session | `loginctl` lock, GNOME Wayland idle and screenshot | Session lock, tray app with floating orb |
| Offline TTS fallback | `piper`, `espeak-ng`, `spd-say` | SAPI voices |

The interface is a full-screen WebGL2 orb with a live transcript, built with React, TypeScript, Vite, and Three.js and served at `/jocasta`. The backend is FastAPI on Python 3.12.

## Getting It Running

### Requirements

- **Fedora** (tested on 44 and 45, GNOME/Wayland, PipeWire): `uv`, Node.js 22+ with npm, Ollama. Recommended packages: `playerctl`, `brightnessctl`, `espeak-ng`, `wl-clipboard`, and `gnome-screenshot` or `grim`.
- **Windows** (10 build 17763+ or 11): Python 3.11 to 3.13, `git`, `uv`, Node.js 22+, Ollama for Windows, Microsoft Edge for the HUD app window. eSpeak NG in `C:\Program Files\eSpeak NG` is optional.

`pyproject.toml` accepts Python `>=3.11,<3.14`; the commands below pin 3.12.

### Install

Linux:

```bash
git clone https://github.com/ind4x/OpenJocasta.git
cd OpenJocasta
uv sync --python 3.12 --extra server --extra desktop --extra dev
cd frontend && npm install --engine-strict=false && npm run build && cd ..
```

Add `--extra jocasta-desktop` for the tray app (`.venv/bin/python -m jocasta.jocasta_desktop`).

Windows (PowerShell):

```powershell
git clone https://github.com/ind4x/OpenJocasta.git
cd OpenJocasta
uv sync --python 3.12 --extra server --extra desktop --extra jocasta-desktop --extra browser --extra dev
cd frontend; npm install --engine-strict=false; npm run build; cd ..
```

`jocasta-desktop` adds the tray app, SAPI voice, and wake word; `browser` adds Windows UI Automation. For an unattended install that registers a logon scheduled task, see [deploy/windows/README.md](deploy/windows/README.md).

### Local model and optional cloud keys

```bash
ollama serve &
ollama pull qwen3.5:2b
```

To pair the local model with cloud providers, create `~/.openjarvis/cloud-keys.env` (`%USERPROFILE%\.openjarvis\cloud-keys.env` on Windows; `chmod 600` on Linux):

```ini
# ANTHROPIC_API_KEY=
# GEMINI_API_KEY=
# NVIDIA_API_KEY=
# OPENROUTER_API_KEY=
OMNIROUTE_LOCAL_FALLBACK=qwen3.5:2b
```

### Launch

Both launchers start Ollama if needed, the API on `127.0.0.1:8000`, and the HUD on `127.0.0.1:5173/jocasta`.

```bash
./scripts/start-jocasta.sh --open        # Linux
```

```powershell
.\"Start Jocasta.cmd"                    # Windows; add --desktop for the tray app
```

The CLI is also available directly: `.venv/bin/jocasta --help` (`.venv\Scripts\jocasta.exe` on Windows).

## Repository Map

```text
src/jocasta/cli/              CLI entry points
src/jocasta/server/           FastAPI app, PC control, assistant tools, app tracker
src/jocasta/tools/            Agent tools (files, shell, web, memory, browser)
src/jocasta/jocasta_desktop.py  Tray app, wake-word loop, single-instance lock
frontend/                     React + Vite HUD
configs/jocasta/              Default configuration and persona prompts
deploy/windows/               Windows installer and scheduled-task scripts
scripts/start-jocasta.sh      Linux launcher
Start Jocasta.cmd             Windows launcher
tests/                        Linux, Windows-compat, and server test suites
```

## Testing

The Windows suite mocks `sys.platform`, `winreg`, `ctypes`, and `subprocess`, so it runs on either OS.

```bash
.venv/bin/python -m pytest tests/test_linux_pc_control.py tests/test_linux_desktop.py tests/test_windows_compat.py tests/test_pc_browser_choice.py -q
bash -n scripts/start-jocasta.sh
```

`make setup`, `make test`, and `make lint` mirror the CI pipeline. Contribution rules are in [CONTRIBUTING.md](CONTRIBUTING.md) and [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md); the security review is in [SECURITY-ASSESSMENT.md](SECURITY-ASSESSMENT.md); release notes are in [CHANGELOG.md](CHANGELOG.md).

## License and Attribution

Apache License 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).

OpenJocasta is a derivative work of [OpenUltron](https://github.com/codeWithNitish01/OpenUltron) and Stanford's [OpenJarvis](https://github.com/open-jarvis/OpenJarvis), and retains their Apache 2.0 copyright notices and attribution.

## Author

Youssef Fellah ([ind4x](https://github.com/ind4x))

## Collaborators

No collaborators: OpenJocasta is a solo repository. Issues and pull requests are welcome.
