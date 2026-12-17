"""Tests for speech configuration."""

from jocasta.core.config import SpeechConfig, JocastaConfig


def test_speech_config_defaults():
    cfg = SpeechConfig()
    assert cfg.backend == "auto"
    assert cfg.model == "base"
    assert cfg.language == ""
    assert cfg.device == "auto"
    assert cfg.compute_type == "float16"


def test_jocasta_config_has_speech():
    cfg = JocastaConfig()
    assert hasattr(cfg, "speech")
    assert isinstance(cfg.speech, SpeechConfig)
    assert cfg.speech.backend == "auto"


def test_jocasta_system_has_speech_backend():
    """JocastaSystem has a speech_backend attribute."""
    from jocasta.system import JocastaSystem

    assert "speech_backend" in JocastaSystem.__dataclass_fields__
