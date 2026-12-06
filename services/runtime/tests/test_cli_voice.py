"""``syrion voice setup`` and ``status`` (ADR-0051)."""

from __future__ import annotations

from pathlib import Path

import pytest

from syrion_runtime import cli
from syrion_runtime.settings import Settings
from syrion_runtime.voice import PIPER_VOICE, WHISPER_MODELS
from syrion_runtime.voice import models as voice_models


def test_setup_fetches_the_default_model_and_the_voice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    fetched: list[str] = []

    def install(data_dir: Path, model: voice_models.VoiceModel, **_: object) -> Path:
        fetched.append(model.id)
        return voice_models.model_dir(data_dir, model)

    monkeypatch.setattr(voice_models, "install", install)
    assert cli.voice_setup(settings, None) == 0
    assert fetched == [WHISPER_MODELS["base.en"].id, PIPER_VOICE.id]
    assert "Settings > Voice" in capsys.readouterr().out


def test_setup_reports_a_refused_file_and_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = Settings(data_dir=tmp_path / "data")

    def install(*_: object, **__: object) -> Path:
        raise voice_models.ModelError("hash_mismatch", "whisper-base.en/model.bin")

    monkeypatch.setattr(voice_models, "install", install)
    assert cli.voice_setup(settings, "small.en") == 1
    assert "Nothing was kept" in capsys.readouterr().err


def test_status_names_each_model(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.voice_status(Settings(data_dir=tmp_path)) == 0
    out = capsys.readouterr().out
    assert "speech-to-text base.en (in use): not installed" in out
    assert "spoken replies" in out


def test_setup_removes_the_old_voice_only_after_the_new_one_is_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    voices = voice_models.voice_dir(settings.data_dir)
    old = voices / "piper-en_US-lessac-medium"
    kept = voices / "whisper-small.en"
    for folder in (old, kept):
        folder.mkdir(parents=True)
        (folder / "voice.onnx").write_bytes(b"x")

    def refused(*_: object, **__: object) -> Path:
        raise voice_models.ModelError("hash_mismatch", "piper/voice.onnx")

    monkeypatch.setattr(voice_models, "install", refused)
    assert cli.voice_setup(settings, None) == 1
    assert old.is_dir()  # a failed setup leaves the voice that works

    def install(data_dir: Path, model: voice_models.VoiceModel, **_: object) -> Path:
        return voice_models.model_dir(data_dir, model)

    monkeypatch.setattr(voice_models, "install", install)
    assert cli.voice_setup(settings, None) == 0
    assert not old.exists()
    assert kept.is_dir()  # only voices on the retired list are removed
    assert "Removed piper-en_US-lessac-medium" in capsys.readouterr().out
