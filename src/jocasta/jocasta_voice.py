"""Jocasta's voice: a deep Edge neural voice plus a metallic, layered effect.

Used by the desktop app, the HUD (/v1/jocasta/speak) and Telegram voice notes.
ponytail: plain numpy/scipy filters (comb + doubling + ring mod), no DSP library.
Tune with JOCASTA_VOICE / JOCASTA_PITCH / JOCASTA_FX (0 = clean, 1 = default, 2 = heavy).
"""

from __future__ import annotations

import asyncio
import io
import os
import re
import threading

import numpy as np

VOICE = os.environ.get("JOCASTA_VOICE", "en-US-ChristopherNeural")
PITCH = os.environ.get("JOCASTA_PITCH", "-12Hz")
RATE = os.environ.get("JOCASTA_RATE", "-6%")
# French read by an English voice sounds mangled: automatically route French replies to a French voice.
FRENCH_VOICE = os.environ.get("JOCASTA_FRENCH_VOICE", "fr-FR-DeniseNeural")
_FRENCH = set(
    "bonjour salut merci oui non je tu il elle nous vous ils elles le la les un une des "
    "du au aux et ou mais donc car pour avec sans dans sur sous par chez vers "
    "est sont suis es sommes êtes suis été avoir fait faire dire peut peux veux voudrais "
    "comment pourquoi quand quel quelle quels quelles quoi qui que tout tous toute toutes "
    "très bien plus moins aussi déjà encore maintenant aujourd hui demain hier soir matin "
    "voici voilà c est pas ne n ai as avez avons".split()
)


def is_french(text: str) -> bool:
    """French accented text, or mostly French function words."""
    if re.search(r"[àâçéèêëîïôùûüÿœæ]", text.lower()):
        return True
    words = re.findall(r"[a-z]+", text.lower())
    if not words:
        return False
    hits = sum(w in _FRENCH for w in words)
    return hits >= 2 and hits >= 0.25 * len(words)


def fx(audio: np.ndarray, sr: int, amount: float | None = None) -> np.ndarray:
    """Metallic resonance + a second, slightly late voice + a faint digital buzz."""
    from scipy.signal import butter, lfilter

    k = float(os.environ.get("JOCASTA_FX", "1")) if amount is None else amount
    x = audio.mean(axis=1) if audio.ndim > 1 else audio
    x = x.astype(np.float32)
    if k <= 0:
        return x
    d = int(sr * 0.0085)  # ~118 Hz comb = hollow metal-mask ring
    a = np.zeros(d + 1)
    a[0], a[d] = 1.0, -0.5
    comb = lfilter([1.0], a, x)
    late = np.concatenate([np.zeros(int(sr * 0.021), np.float32), x])[
        : len(x)
    ]  # layered "many voices"
    b, a2 = butter(2, 260 / (sr / 2))
    low = lfilter(b, a2, x)
    t = np.arange(len(x)) / sr
    ring = x * np.sin(2 * np.pi * 46 * t)
    y = x + k * (0.32 * comb + 0.28 * late + 0.55 * low + 0.12 * ring)
    peak = float(np.max(np.abs(y))) or 1.0
    return (y / peak * 0.9).astype(np.float32)


def warm() -> None:
    """Import the voice libraries in the background so the first reply isn't late.

    scipy.signal alone took ~40 s to import on a busy PC, and the HUD waited on
    it before speaking the first sentence after every server start.
    """

    def load() -> None:
        import edge_tts  # noqa: F401
        import scipy.signal  # noqa: F401
        import soundfile  # noqa: F401

    threading.Thread(target=load, name="jocasta-voice-warm", daemon=True).start()


def synth(text: str, voice: str | None = None) -> tuple[np.ndarray, int]:
    """Text -> (mono float32 audio with the Jocasta effect, sample rate). Needs internet (Edge TTS)."""
    import edge_tts
    import soundfile as sf

    async def grab() -> bytes:
        buf = b""
        async for chunk in edge_tts.Communicate(
            text,
            FRENCH_VOICE if is_french(text) else voice or VOICE,
            rate=RATE,
            pitch=PITCH,
        ).stream():
            if chunk["type"] == "audio":
                buf += chunk["data"]
        return buf

    data, sr = sf.read(io.BytesIO(asyncio.run(grab())), dtype="float32")
    return fx(data, sr), sr


def wav_bytes(
    audio: np.ndarray, sr: int, fmt: str = "WAV", subtype: str | None = None
) -> bytes:
    import soundfile as sf

    out = io.BytesIO()
    sf.write(out, audio, sr, format=fmt, subtype=subtype)
    return out.getvalue()


if __name__ == "__main__":
    import sys

    sr = 24000
    tone = np.sin(2 * np.pi * 220 * np.arange(sr) / sr).astype(np.float32) * 0.5
    y = fx(tone, sr)
    assert (
        y.shape == tone.shape and np.max(np.abs(y)) <= 0.91 and not np.allclose(y, tone)
    )
    assert np.allclose(fx(tone, sr, 0), tone)
    assert is_french("Bonjour, comment puis-je vous aider aujourd'hui ?")
    assert is_french("Oui, je peux ouvrir Firefox et lancer ta musique.")
    assert not is_french("It's 12:26 AM. Your latest email is from GitHub.")
    assert not is_french("Open my email and read the latest message to me.")
    print("jocasta fx ok")
    if len(sys.argv) > 1:  # python -m jocasta.jocasta_voice out.wav "text"
        a, r = synth(
            sys.argv[2] if len(sys.argv) > 2 else "I am Jocasta. How can I help?"
        )
        open(sys.argv[1], "wb").write(wav_bytes(a, r))
        print("wrote", sys.argv[1])
