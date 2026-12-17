---
title: Local voice and desktop assistant
description: A local-first voice and desktop assistant for Fedora Linux and Windows.
search:
  boost: 2
hide:
  - navigation
  - toc
---

<div class="zb-hero" markdown>

<div markdown>

# Open<span>Jocasta</span>

<p class="zb-lede">
A local-first voice and desktop assistant for <strong>Fedora Linux</strong> and <strong>Windows</strong>.
Say “Jocasta”, ask in plain words, and it answers and works your PC, asking before it changes anything.
</p>

<div class="zb-actions">
<a class="md-button md-button--primary" href="getting-started/linux/">Install on Fedora Linux</a>
<a class="md-button" href="getting-started/windows-native/">Install on Windows</a>
</div>

<p class="zb-meta">Apache-2.0. Runs on 127.0.0.1. Cloud models are optional.</p>

</div>

<div class="zb-orb" aria-hidden="true">
  <span class="zb-orb__halo"></span>
  <span class="zb-orb__ring"></span>
  <span class="zb-orb__ring--dash"></span>
  <span class="zb-orb__core"></span>
  <span class="zb-orb__status">listening on 127.0.0.1</span>
</div>

</div>

## Quick start

Clone the repository, install the Python environment and the HUD, then start everything with one launcher. It starts Ollama if it is installed, the API server on `127.0.0.1:8000`, and the HUD on `127.0.0.1:5173/jocasta`.

=== "Fedora Linux"

    ```bash
    git clone https://github.com/ind4x/OpenJocasta.git
    cd OpenJocasta
    uv sync --python 3.12 --extra server --extra desktop --extra dev
    (cd frontend && npm install --engine-strict=false)

    ollama pull qwen3.5:2b
    ./scripts/start-jocasta.sh --open
    ```

    Recommended packages for full PC control and the offline voice: `playerctl`, `brightnessctl`, `espeak-ng`, `wl-clipboard`, and `gnome-screenshot` (or `grim`).

=== "Windows 10/11"

    ```powershell
    git clone https://github.com/ind4x/OpenJocasta.git
    cd OpenJocasta
    uv sync --python 3.12 --extra server --extra desktop --extra jocasta-desktop --extra browser --extra dev
    cd frontend; npm install --engine-strict=false; cd ..

    ollama pull qwen3.5:2b
    .\"Start Jocasta.cmd"
    ```

    Prefer a background app? `Start Jocasta.cmd --desktop` starts the tray icon and floating orb with the "Jocasta" wake word. For an unattended install, see [Windows](getting-started/windows-native.md).

## What runs where

Everything below runs on your own machine. Only the text of what you ask is sent to a model, and only to a cloud provider if you add a key for one.

<div class="zb-console" markdown>
<dl>
  <div class="zb-row"><dt>Wake word</dt><dd>Listens for "Jocasta" with a local speech model. Audio never leaves the PC.</dd><span class="zb-where">on device</span></div>
  <div class="zb-row"><dt>Speech to text</dt><dd><code>faster-whisper</code>, plus voiceprint check so it answers its owner.</dd><span class="zb-where">on device</span></div>
  <div class="zb-row"><dt>API server</dt><dd>Tool router, safety gates, memory, and the assistant brain.</dd><span class="zb-where">127.0.0.1:8000</span></div>
  <div class="zb-row"><dt>HUD</dt><dd>The orb, live transcript, and settings, in its own window.</dd><span class="zb-where">127.0.0.1:5173/jocasta</span></div>
  <div class="zb-row"><dt>Local model</dt><dd>Ollama, <code>qwen3.5:2b</code> by default, small enough for a CPU-only laptop.</dd><span class="zb-where">127.0.0.1:11434</span></div>
  <div class="zb-row"><dt>Cloud models</dt><dd>Anthropic, Google Gemini, OpenAI, NVIDIA NIM, or OpenRouter, when you add a key.</dd><span class="zb-where is-optional">optional</span></div>
</dl>
</div>

## Asks before it acts

Reading the screen, checking the time, or opening an app you named happens right away. Closing apps, moving files, clearing temp files, changing startup apps, running programs, power actions, opening websites, and clicking or typing in other windows are only prepared. Nothing runs until your next message is a clear yes.

<div class="zb-transcript" markdown>
<p class="zb-turn"><b>You</b><span>Jocasta, close Chrome.</span></p>
<p class="zb-turn is-jocasta"><b>Jocasta</b><span>I'm about to close chrome (3 processes). Unsaved work there may be lost. Say yes to close it, or cancel.</span></p>
<p class="zb-turn"><b>You</b><span>Yes.</span></p>
<p class="zb-turn is-jocasta is-action"><b>Jocasta</b><span>Closed chrome.</span></p>
</div>

This follows the OWASP LLM06 "excessive agency" guidance, so text injected into a web page or an email cannot make Jocasta act on its own.

## Next steps

<ul class="zb-index">
  <li><a href="getting-started/voice-assistant/">Voice setup</a><span>Microphone, wake word, voiceprint, and the offline voice.</span></li>
  <li><a href="getting-started/configuration/">Configuration</a><span>Models, cloud keys, ports, and <code>cloud-keys.env</code>.</span></li>
  <li><a href="showcase/">Showcase</a><span>Morning briefs, memory, a Discord companion, an offline code reviewer.</span></li>
  <li><a href="user-guide/cli/">Command line</a><span>Everything the <code>jocasta</code> command can do.</span></li>
  <li><a href="architecture/overview/">Architecture</a><span>How the engine, agents, tools, and memory fit together.</span></li>
  <li><a href="development/contributing/">Contributing</a><span>Run the tests, extend tools, and send a change.</span></li>
</ul>

## Built on OpenJarvis

OpenJocasta is an Apache-2.0 derivative of [OpenUltron](https://github.com/codeWithNitish01/OpenUltron) and Stanford's [OpenJarvis](https://github.com/open-jarvis/OpenJarvis), part of the [Intelligence Per Watt](https://www.intelligence-per-watt.ai/) research initiative from [Hazy Research](https://hazyresearch.stanford.edu/) and the [Scaling Intelligence Lab](https://scalingintelligence.stanford.edu/) at [Stanford SAIL](https://ai.stanford.edu/). The original copyright notices are kept in [`NOTICE`](https://github.com/ind4x/OpenJocasta/blob/main/NOTICE).

??? quote "Cite OpenJarvis"

    ```bibtex
    @misc{saadfalcon2026openjarvispersonalaipersonal,
          title={OpenJarvis: Personal AI, On Personal Devices},
          author={Jon Saad-Falcon and Avanika Narayan and Robby Manihani and Tanvir Bhathal and Herumb Shandilya and Hakki Orhun Akengin and Gabriel Bo and Andrew Park and Matthew Hart and Caia Costello and Chuan Li and Christopher Ré and Azalia Mirhoseini},
          year={2026},
          eprint={2605.17172},
          archivePrefix={arXiv},
          primaryClass={cs.LG},
          url={https://arxiv.org/abs/2605.17172},
    }
    ```
