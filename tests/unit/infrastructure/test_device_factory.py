"""Unit tests for hardware device factory."""

from __future__ import annotations

import pytest

from src.infrastructure.hardware.device_factory import DeviceFactory


def test_preferred_providers_and_detect() -> None:
    providers = DeviceFactory.get_preferred_providers()
    assert providers
    assert providers[-1][0] == "CPUExecutionProvider"

    devices = DeviceFactory.detect_available_providers()
    assert any(d.available for d in devices)
    assert any(d.provider == "CPUExecutionProvider" for d in devices)


def test_select_device_and_configure(monkeypatch: pytest.MonkeyPatch) -> None:
    provider, dev = DeviceFactory.select_device()
    assert provider in {"CPUExecutionProvider", "AzureExecutionProvider"}
    assert dev in {"cpu", "azure"}

    result = DeviceFactory.configure_sentence_transformers_device()
    assert result in {"cpu", "cuda", "directml"}


def test_ort_session_options(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ORT_INTRA_THREADS", "2")
    monkeypatch.setenv("ORT_INTER_THREADS", "1")
    opts = DeviceFactory.get_ort_session_options()
    assert opts is not None

    monkeypatch.setenv("ORT_INTRA_THREADS", "0")
    monkeypatch.setenv("ORT_INTER_THREADS", "0")
    opts2 = DeviceFactory.get_ort_session_options()
    assert opts2 is not None
