"""Unit tests for the STT adapter with the Whisper model mocked."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from src.domain.exceptions.core_errors import HardwareDegradationError
from src.infrastructure.adapters.stt_adapter import STTAdapter


def test_init_success_and_failure() -> None:
    with patch("src.infrastructure.adapters.stt_adapter.WhisperModel") as mock_model:
        mock_model.return_value = MagicMock()
        adapter = STTAdapter(model_size="tiny", device="cpu")
        assert adapter.is_stt_available() is True
        assert adapter.is_tts_available() is False

    with patch(
        "src.infrastructure.adapters.stt_adapter.WhisperModel", side_effect=RuntimeError("no")
    ):
        adapter = STTAdapter(model_size="tiny", device="cpu")
        assert adapter.is_stt_available() is False


def test_listen_and_speak_raise() -> None:
    with patch("src.infrastructure.adapters.stt_adapter.WhisperModel", return_value=MagicMock()):
        adapter = STTAdapter()
        with pytest.raises(HardwareDegradationError):
            adapter.listen()
        with pytest.raises(HardwareDegradationError):
            adapter.speak("hola")


def test_transcribe_success_and_short_text() -> None:
    model = MagicMock()
    segment = SimpleNamespace(text="Hola mundo")
    model.transcribe.return_value = (
        [segment],
        SimpleNamespace(language="es", language_probability=0.9),
    )

    with patch("src.infrastructure.adapters.stt_adapter.WhisperModel", return_value=model):
        adapter = STTAdapter()
        assert adapter.transcribe("/tmp/a.wav") == "Hola mundo"

    model2 = MagicMock()
    short = SimpleNamespace(text="ok")
    model2.transcribe.return_value = (
        [short],
        SimpleNamespace(language="es", language_probability=0.9),
    )
    with patch("src.infrastructure.adapters.stt_adapter.WhisperModel", return_value=model2):
        adapter = STTAdapter()
        assert adapter.transcribe("/tmp/a.wav") == ""


def test_transcribe_unavailable_and_empty_and_error() -> None:
    with patch(
        "src.infrastructure.adapters.stt_adapter.WhisperModel", side_effect=RuntimeError("no")
    ):
        adapter = STTAdapter()
        with pytest.raises(HardwareDegradationError):
            adapter.transcribe("/tmp/a.wav")

    with patch("src.infrastructure.adapters.stt_adapter.WhisperModel", return_value=MagicMock()):
        adapter = STTAdapter()
        assert adapter.transcribe(None) == ""

    model = MagicMock()
    model.transcribe.side_effect = RuntimeError("boom")
    with patch("src.infrastructure.adapters.stt_adapter.WhisperModel", return_value=model):
        adapter = STTAdapter()
        with pytest.raises(HardwareDegradationError):
            adapter.transcribe("/tmp/a.wav")
