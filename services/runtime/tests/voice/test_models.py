"""Voice models are fetched at a pinned revision and kept only if every SHA-256 matches."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pytest

from syrion_runtime.voice import PIPER_VOICE, WHISPER_MODELS
from syrion_runtime.voice.models import (
    ModelError,
    ModelFile,
    VoiceModel,
    install,
    installed,
    model_dir,
    verify,
)

CONTENT = {"a.bin": b"model weights", "b.json": b'{"config": true}'}
MODEL = VoiceModel(
    id="test-model",
    repo="example/test-model",
    revision="0" * 40,
    files=tuple(
        ModelFile(name, f"remote/{name}", hashlib.sha256(body).hexdigest())
        for name, body in CONTENT.items()
    ),
    approx_mb=1,
)


class FakeHub:
    def __init__(self, tamper: str | None = None) -> None:
        self.tamper = tamper
        self.calls: list[tuple[str, str, str]] = []

    def __call__(self, repo: str, remote: str, revision: str, folder: Path) -> Path:
        self.calls.append((repo, remote, revision))
        name = remote.rsplit("/", 1)[1]
        path = folder / remote
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"swapped" if name == self.tamper else CONTENT[name])
        return path


def test_every_pinned_model_names_a_commit_and_hashes() -> None:
    for model in (*WHISPER_MODELS.values(), PIPER_VOICE):
        assert re.fullmatch(r"[0-9a-f]{40}", model.revision), model.id
        for f in model.files:
            assert re.fullmatch(r"[0-9a-f]{64}", f.sha256), f"{model.id}/{f.name}"


def test_install_fetches_the_pinned_revision_and_checks_it(tmp_path: Path) -> None:
    hub = FakeHub()
    folder = install(tmp_path, MODEL, download=hub)
    assert folder == model_dir(tmp_path, MODEL)
    assert {c[2] for c in hub.calls} == {MODEL.revision}
    assert sorted(p.name for p in folder.iterdir()) == ["a.bin", "b.json"]
    assert installed(tmp_path, MODEL)
    assert verify(tmp_path, MODEL) == folder
    # Installed and unchanged: nothing is downloaded again.
    install(tmp_path, MODEL, download=hub)
    assert len(hub.calls) == 2
    assert not list(folder.parent.glob(".staging-*"))


def test_a_file_that_does_not_match_its_hash_is_never_kept(tmp_path: Path) -> None:
    with pytest.raises(ModelError) as refused:
        install(tmp_path, MODEL, download=FakeHub(tamper="b.json"))
    assert refused.value.code == "hash_mismatch"
    assert not installed(tmp_path, MODEL)
    assert not model_dir(tmp_path, MODEL).exists()
    assert not list(model_dir(tmp_path, MODEL).parent.glob(".staging-*"))


def test_a_file_changed_after_install_is_refused_on_load_and_replaced_by_setup(
    tmp_path: Path,
) -> None:
    folder = install(tmp_path, MODEL, download=FakeHub())
    (folder / "a.bin").write_bytes(b"changed on disk")
    with pytest.raises(ModelError) as refused:
        verify(tmp_path, MODEL)
    assert refused.value.code == "hash_mismatch"
    install(tmp_path, MODEL, download=FakeHub())
    assert verify(tmp_path, MODEL) == folder
