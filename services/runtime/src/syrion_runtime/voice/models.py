"""The voice models, pinned by revision and SHA-256, and the one command that fetches them.

``syrion voice setup`` downloads each file from Hugging Face at the pinned revision into a staging
folder, checks its SHA-256, and only then moves it into ``<data dir>/models/voice/<model>``. The
runtime loads them from there with no network access, and checks the hashes again on load, so a
changed or swapped file is refused rather than run.
"""

from __future__ import annotations

import hashlib
import os
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class ModelFile:
    name: str  # the name in the model folder
    remote: str  # the path in the repository
    sha256: str


@dataclass(frozen=True, slots=True)
class VoiceModel:
    id: str  # also the folder name
    repo: str
    revision: str  # a commit, never a branch
    files: tuple[ModelFile, ...]
    approx_mb: int


def _whisper(id: str, revision: str, model_sha: str, config_sha: str, mb: int) -> VoiceModel:
    return VoiceModel(
        id=f"whisper-{id}",
        repo=f"Systran/faster-whisper-{id}",
        revision=revision,
        files=(
            ModelFile("model.bin", "model.bin", model_sha),
            ModelFile("config.json", "config.json", config_sha),
            ModelFile(
                "tokenizer.json",
                "tokenizer.json",
                "929c5252409436dce1b38a75d1abbcb5e132d170d8e324e4e04ed915fa2d22df",
            ),
            ModelFile(
                "vocabulary.txt",
                "vocabulary.txt",
                "ff77588746d3a2595d32ab5b69ffd7b95ce2441ac57533cb66fc3eb575a115cf",
            ),
        ),
        approx_mb=mb,
    )


# English-only models: base.en is the default (about 0.7 s for a 5 s clip on a Ryzen 7 3700X,
# ADR-0051); small.en is more accurate and about 3.5 times slower.
WHISPER_MODELS: dict[str, VoiceModel] = {
    "base.en": _whisper(
        "base.en",
        "3d3d5dee26484f91867d81cb899cfcf72b96be6c",
        "2a166925539a16005f14ff328359f9b9adb9dc4fb631bb3b227526862e93e2ef",
        "f3bc3821e9fc76a27bae538e11ae5b677dcdd352b4600429ce7951d398569aeb",
        145,
    ),
    "small.en": _whisper(
        "small.en",
        "d1d751a5f8271d482d14ca55d9e2deeebbae577f",
        "62b2a45b05ee59acb4a5341b33ee35e041395d378d418a18acfe4c9e768ee37a",
        "666a9605530ac1f61fa8177f3702b4dacec9966749e42610839fcc32661d5fae",
        484,
    ),
}

# LJ Speech, high quality: a North American female voice, trained on a public-domain dataset
# (Keith Ito's LJ Speech, from LibriVox). The owner chose it in December 2026 (ADR-0051).
_LJSPEECH = "en/en_US/ljspeech/high/en_US-ljspeech-high"
PIPER_VOICE = VoiceModel(
    id="piper-en_US-ljspeech-high",
    repo="rhasspy/piper-voices",
    revision="b9110752e0ab85cfcf6fc4606b9a08df4c5c1c25",
    files=(
        ModelFile(
            "voice.onnx",
            f"{_LJSPEECH}.onnx",
            "5d4f08ba6a2a48c44592eed3ce56bf85e9de3dd4e20df90541ae68a8310c029a",
        ),
        ModelFile(
            "voice.onnx.json",
            f"{_LJSPEECH}.onnx.json",
            "7e1f4634af596d83cca997fb7a931ba80b70f8a316a2655ee69c55365e0ace14",
        ),
    ),
    approx_mb=114,
)

# Voices Syrion used before: ``syrion voice setup`` removes their folders once the new voice is in.
RETIRED_VOICES = ("piper-en_US-lessac-medium",)

# Fetches one file of a repository at a revision into a folder and returns its path.
Download = Callable[[str, str, str, Path], Path]


class ModelError(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def voice_dir(data_dir: Path) -> Path:
    return data_dir / "models" / "voice"


def model_dir(data_dir: Path, model: VoiceModel) -> Path:
    return voice_dir(data_dir) / model.id


def installed(data_dir: Path, model: VoiceModel) -> bool:
    """Whether every file is there. Their hashes are checked on load (``verify``)."""
    folder = model_dir(data_dir, model)
    return all((folder / f.name).is_file() for f in model.files)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def verify(data_dir: Path, model: VoiceModel) -> Path:
    """The model's folder, after checking every file against its pinned SHA-256."""
    folder = model_dir(data_dir, model)
    for f in model.files:
        path = folder / f.name
        if not path.is_file():
            raise ModelError("not_installed", model.id)
        if sha256_file(path) != f.sha256:
            raise ModelError("hash_mismatch", f"{model.id}/{f.name}")
    return folder


def hub_download(repo: str, remote: str, revision: str, folder: Path) -> Path:
    """Hugging Face's own client, without telemetry or a token (the models are public)."""
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    from huggingface_hub import hf_hub_download

    return Path(hf_hub_download(repo, remote, revision=revision, local_dir=folder, token=False))


def install(
    data_dir: Path,
    model: VoiceModel,
    *,
    download: Download = hub_download,
    progress: Callable[[str], None] = lambda _: None,
) -> Path:
    """Fetch and check every file, then move the set into place. Nothing half-checked is kept."""
    if installed(data_dir, model):
        try:
            return verify(data_dir, model)
        except ModelError:
            progress(f"{model.id}: a file changed; downloading it again")
    root = voice_dir(data_dir)
    staging = root / f".staging-{model.id}"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    try:
        for f in model.files:
            progress(f"{model.id}: {f.name}")
            fetched = download(model.repo, f.remote, model.revision, staging / "hub")
            if sha256_file(fetched) != f.sha256:
                raise ModelError("hash_mismatch", f"{model.id}/{f.name}")
            fetched.replace(staging / f.name)
        shutil.rmtree(staging / "hub", ignore_errors=True)
        folder = model_dir(data_dir, model)
        shutil.rmtree(folder, ignore_errors=True)
        staging.replace(folder)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return folder


def remove_retired(data_dir: Path) -> list[str]:
    """Delete the folders of voices Syrion no longer uses; returns the ones removed."""
    removed = []
    for name in RETIRED_VOICES:
        folder = voice_dir(data_dir) / name
        if folder.is_dir():
            shutil.rmtree(folder)
            removed.append(name)
    return removed
