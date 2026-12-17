# OpenJocasta

`OpenJocasta` is a local-first personal voice and desktop AI assistant for Fedora Linux and Windows 10/11.

Rather than routing microphone audio, screen captures, and desktop automation through proprietary cloud subscriptions, `OpenJocasta` runs wake-word detection, speech-to-text, speaker verification, local model fallback, and native desktop controls on loopback (`127.0.0.1`) with explicit confirmation gates before risky actions.

---

## Core Features

OpenJocasta combines a reactive voice interface with native Linux and Windows system controls and a local-first safety model.

- **Fedora Linux PC Control:** Native integration with PipeWire (`wpctl` and `pactl`), media playback (`playerctl`), display brightness (`brightnessctl`), session locking (`loginctl`), XDG `.desktop` application discovery (`gtk-launch` and `gio`), `~/.config/autostart` management, and GNOME Wayland idle/screenshot support.
- **Windows 10/11 PC Control:** Start Menu and allow-listed app launching, Windows UI Automation for real clicks and key presses in any app, media and volume keys, WMI brightness, registry-backed startup apps (`HKCU\...\Run` and `StartupApproved`), session locking, and a system tray app with a floating orb.
- **Hands-Free Voice Pipeline:** Offline wake-word detection (`Jocasta`), local `faster-whisper` speech-to-text, local WeSpeaker ResNet34 voiceprint verification, and neural TTS with offline fallback (Windows SAPI voices on Windows; `piper`, `espeak-ng`, and `spd-say` on Linux).
- **Holographic Web HUD:** Full-screen WebGL2 neural orb and live transcript interface served locally at `/jocasta`.
- **Hybrid Local and Cloud Inference:** Runs fully offline on Ollama (default `qwen3.5:2b`) with optional routing to cloud providers (Anthropic Claude, Google Gemini, OpenAI, NVIDIA NIM, or OpenRouter).
- **OWASP LLM06 Safety Gates:** Read-only queries run immediately, while state-changing actions (closing applications, deleting temporary files, toggling startup entries, power actions, or opening unverified URLs) require explicit user confirmation.
- **Loopback-Only Binding:** All services bind to `127.0.0.1` by default with CSRF and DNS-rebinding protections, single-instance locking (`fcntl` on Linux, a named mutex on Windows), and local secret redaction.

---

## Architecture

The system separates voice capture and UI rendering from tool execution and model inference through the following execution flow:

```text
[ Microphone / Web HUD (127.0.0.1:5173/jocasta) ]
                        │
                        ▼
┌───────────────────────────────────────────────┐
│   OpenJocasta Desktop & API Server (:8000)    │  <- Wake word, STT, tool router, safety gates
└───────────────────────┬───────────────────────┘
                        │
          ┌─────────────┴─────────────┐
          ▼                           ▼
┌───────────────────┐       ┌───────────────────┐
│     OS Layer      │       │ Inference Router  │
│ Linux: wpctl, XDG │       │ Ollama (:11434)   │
│ Windows: UIA, reg │       │ Cloud APIs        │
└─────────┬─────────┘       └─────────┬─────────┘
          │                           │
          └─────────────┬─────────────┘
                        ▼
[ Spoken Reply / Confirmed Desktop Action ]
```

1. **Local Audio Privacy:** Microphone audio is processed locally by the wake-word engine and `faster-whisper`; raw audio never leaves the machine.
2. **Confirmation Before Side Effects:** Destructive or system-level tool calls return a pending confirmation payload and execute only after explicit approval.
3. **One Codebase, Two Platforms:** Every OS-specific call is guarded by `sys.platform`; Windows-only modules (`winreg`, `ctypes.windll`, `comtypes`, `uiautomation`) and Linux-only modules (`fcntl`) are imported only inside their own branch, so each module imports cleanly on both systems.

---

## Technology Stack

OpenJocasta uses a Python 3.12 backend, a React/Vite WebGL2 frontend, and native system utilities on each platform.

| Category | Technology | Purpose |
| :--- | :--- | :--- |
| **Backend Runtime** | Python 3.12 (`uv`), FastAPI, Uvicorn | Local REST/SSE API server, agent runtime, and tool execution |
| **Frontend HUD** | React, TypeScript, Vite, Three.js / WebGL2 | Reactive neural orb, voice controls, settings drawer, and live transcript |
| **Local Inference** | Ollama (`qwen3.5:2b` default) | Offline LLM fallback and local vision processing |
| **Speech & Voice ID** | `faster-whisper`, `sounddevice`, WeSpeaker (`onnxruntime`) | Local speech-to-text, audio capture, and owner voice verification |
| **Fedora Integration** | `wpctl`, `playerctl`, `brightnessctl`, `loginctl`, `gtk-launch`, `gdbus` | Native PipeWire audio, media, brightness, lock, app launch, and GNOME Wayland hooks |
| **Windows Integration** | `uiautomation`, `comtypes` (SAPI), `pystray`, `winreg`, PowerShell | UI Automation clicks, offline voice, tray icon, startup apps, brightness, and clipboard |
| **Testing & Linting** | `pytest`, `pytest-asyncio`, `ruff` | Unit/integration test suites and static lint checks |

---

## Repository Structure

The repository is organized into the following layout:

```text
OpenJocasta/
├── src/
│   └── jocasta/
│       ├── cli/                    # CLI entry points (jocasta) and startup banner
│       ├── server/                 # FastAPI app, PC control, assistant tools, app tracker (Linux + Windows)
│       ├── tools/                  # Built-in agent tools (files, shell, web, memory, browser)
│       └── jocasta_desktop.py       # Desktop tray app, wake-word loop, single-instance lock, TTS fallback
├── frontend/                       # React + Vite holographic HUD (/jocasta)
├── configs/jocasta/                 # Default configuration and Jocasta persona prompts
├── deploy/windows/                 # Windows installer and scheduled-task service scripts
├── scripts/
│   └── start-jocasta.sh             # Linux launcher for Ollama, backend API, and frontend HUD
├── Start Jocasta.cmd                # Windows launcher for Ollama, backend API, and frontend HUD
├── tests/
│   ├── test_linux_pc_control.py    # Fedora PC control, assistant tools, and app tracker tests
│   ├── test_linux_desktop.py       # Jocasta wake word, autostart, lock, and Wayland tests
│   ├── test_windows_compat.py      # Windows code paths with mocked winreg, ctypes, and subprocess
│   └── server/                     # FastAPI server and routing regression tests
├── pyproject.toml                  # Python project metadata, extras, and CLI scripts
├── README.md                       # Project overview and usage guide
├── NOTICE                          # Upstream copyright and attribution notices
└── LICENSE                         # Apache License 2.0
```

---

## Installation

OpenJocasta runs natively on Fedora Linux and on Windows 10/11. Both use the same `uv` Python environment and the same frontend.

### Prerequisites

**Linux (Fedora, GNOME/Wayland and PipeWire)**

- Fedora Linux (tested on Fedora 44 and 45 with GNOME/Wayland and PipeWire)
- `uv` (manages Python 3.12 automatically; `pyproject.toml` requires Python `>=3.11,<3.14`)
- Node.js 22+ and npm
- Ollama (for local LLM inference)
- Recommended Fedora packages for full PC control and offline TTS: `playerctl`, `brightnessctl`, `espeak-ng`, `wl-clipboard`, and `gnome-screenshot` (or `grim`)

**Windows 10/11**

- Windows 10 1809 (build 17763) or newer, or Windows 11
- Python 3.11 to 3.13 and `git` (`winget install Python.Python.3.13 Git.Git`)
- `uv` (`powershell -c "irm https://astral.sh/uv/install.ps1 | iex"`)
- Node.js 22+ and npm (`winget install OpenJS.NodeJS.LTS`)
- Ollama for Windows (`winget install Ollama.Ollama`)
- Microsoft Edge (preinstalled) to open the HUD as its own app window
- Optional: eSpeak NG in `C:\Program Files\eSpeak NG` for out-of-dictionary words in the local voice

### Setup

**Linux**

```bash
git clone https://github.com/ind4x/OpenJocasta.git
cd OpenJocasta

uv sync --python 3.12 --extra server --extra desktop --extra dev
cd frontend && npm install --engine-strict=false && npm run build && cd ..
```

Add `--extra jocasta-desktop` for the tray app (`.venv/bin/python -m jocasta.jocasta_desktop`).

**Windows (PowerShell)**

```powershell
git clone https://github.com/ind4x/OpenJocasta.git
cd OpenJocasta

uv sync --python 3.12 --extra server --extra desktop --extra jocasta-desktop --extra browser --extra dev
cd frontend; npm install --engine-strict=false; npm run build; cd ..
```

The `jocasta-desktop` extra installs the tray app, offline SAPI voice (`comtypes`), and wake-word support; the `browser` extra adds Windows UI Automation (`uiautomation`). Platform-only packages carry PEP 508 markers (`sys_platform == 'win32'`), so the same commands resolve cleanly on both systems. For an unattended install that also registers a logon scheduled task, see [deploy/windows/README.md](deploy/windows/README.md).

---

## Quick Start

Follow these steps to run `OpenJocasta` end to end.

### 1. Pull a Local Ollama Model

Start Ollama and download the lightweight local fallback model (well suited for CPU-only laptops):

```bash
ollama serve &
ollama pull qwen3.5:2b
```

On Windows, the Ollama tray app starts the daemon; run `ollama pull qwen3.5:2b` in PowerShell.

### 2. Configure Optional Cloud Keys

Create `~/.openjarvis/cloud-keys.env` (`%USERPROFILE%\.openjarvis\cloud-keys.env` on Windows) if you want to pair local fallback with cloud models. On Linux, restrict it with `chmod 600`:

```ini
# Optional direct provider keys
# ANTHROPIC_API_KEY=
# GEMINI_API_KEY=
# NVIDIA_API_KEY=
# OPENROUTER_API_KEY=

OMNIROUTE_LOCAL_FALLBACK=qwen3.5:2b
```

### 3. Launch OpenJocasta

Both launchers start Ollama (if installed and stopped), the backend API server on `127.0.0.1:8000`, and the web HUD on `127.0.0.1:5173/jocasta`.

**Linux**

```bash
./scripts/start-jocasta.sh --open
```

**Windows**

Double-click `Start Jocasta.cmd` in the repository root, or run it from a terminal:

```powershell
.\"Start Jocasta.cmd"
```

Each service runs in its own minimized window; close it to stop that service. `Start Jocasta.cmd --desktop` starts the background tray app instead (tray icon, floating orb, and the `Jocasta` wake word), which manages the server and HUD itself.

You can also invoke the CLI directly from the virtual environment (`.venv\Scripts\jocasta.exe` on Windows):

```bash
.venv/bin/jocasta --help
```

---

## Verification & Testing

Run the Linux and Windows compatibility test suites, static linter, and launcher syntax check. The Windows suite mocks `sys.platform`, `winreg`, `ctypes`, and `subprocess`, so it runs on either OS:

```bash
.venv/bin/python -m pytest tests/test_linux_pc_control.py tests/test_linux_desktop.py tests/test_windows_compat.py tests/test_pc_browser_choice.py -q
.venv/bin/ruff check src/jocasta/jocasta_desktop.py src/jocasta/server/pc_control.py src/jocasta/server/assistant_tools.py src/jocasta/server/app_tracker.py src/jocasta/server/desktop_control.py tests/test_linux_pc_control.py tests/test_linux_desktop.py tests/test_windows_compat.py
bash -n scripts/start-jocasta.sh
```

---

## License

This project is licensed under the Apache License 2.0 - see the [LICENSE](LICENSE) and [NOTICE](NOTICE) files for details.

OpenJocasta is a derivative work built on [OpenUltron](https://github.com/codeWithNitish01/OpenUltron) and Stanford's [OpenJarvis](https://github.com/open-jarvis/OpenJarvis), retaining all original Apache 2.0 copyright notices and attribution.

---

## Author

- **Author:** Youssef Fellah ([ind4x_](https://github.com/ind4x))
