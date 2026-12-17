# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

Primary: people installing and using OpenJocasta on their own machine, on Fedora Linux (GNOME/Wayland, PipeWire) or Windows 10/11. Their job is to get it running, set up voice, and use the HUD and desktop controls day to day. Developers extending the codebase are a secondary audience, served by reference docs one click away (confirmed 2026-12-16).

## Product Purpose

OpenJocasta is a local-first personal voice and desktop AI assistant. Wake word ("Jocasta"), speech-to-text, speaker verification, and desktop control run on the user's own machine on loopback (`127.0.0.1`), with a local Ollama model and optional cloud providers. Success means a user can install it, talk to it, and trust what it does on their PC.

## Positioning

Microphone audio, screen reading, and desktop automation stay on the user's own machine, and every state-changing action (closing apps, deleting files, power, startup entries, unverified URLs) waits for an explicit spoken or typed yes (OWASP LLM06 confirmation gates).

## Capabilities and Constraints

- Runs natively on Fedora Linux and Windows 10/11 from one codebase; launchers are `scripts/start-jocasta.sh` and `Start Jocasta.cmd`.
- Backend API on `127.0.0.1:8000`, HUD on `127.0.0.1:5173/jocasta`, Ollama on `:11434`.
- Apache-2.0 derivative of OpenUltron and Stanford's OpenJarvis; `LICENSE` and `NOTICE` attribution must be preserved verbatim.

## Brand Commitments

- Name: OpenJocasta; the assistant and wake word are "Jocasta".
- The HUD (`frontend/src/pages/JocastaPage.tsx`) is the reference visual identity: Sanzo Wada #134 Eosine Pink glassmorphic console. It must not be changed by docs work.
- README house style: no emojis, no shields.io badges, no Latin abbreviations (e.g., i.e., etc.), `---` section dividers, Apache-2.0 License and Author footer.
- The documentation site is dark-only, matching the HUD (confirmed 2026-12-16).

## Evidence on Hand

No testimonials, user counts, benchmarks, or press exist. Do not fabricate any.

## Product Principles

1. Private by default: nothing leaves the machine unless the user opts into a cloud provider.
2. Ask before acting: side effects wait for an explicit yes.
3. One project, two platforms: Linux and Windows are both first-class.
