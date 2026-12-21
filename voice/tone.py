"""OpenVoice V2 tone-colour conversion. The checkpoint is the official MyShell file."""

from __future__ import annotations

import os
import urllib.request
from pathlib import Path

import numpy as np

from voice.settings import load

ROOT = Path(__file__).resolve().parent.parent
_CONVERTER = None


class ToneMissing(Exception):
    code = "voice_unavailable"


def _checkpoint() -> Path:
    configured = (os.getenv("OPENVOICE_CHECKPOINT") or "").strip()
    if configured:
        return Path(configured)
    cached = Path(os.getenv("OPENVOICE_CACHE") or "/tmp/openvoice") / "checkpoint.pth"
    if cached.exists() and cached.stat().st_size > 0:
        return cached
    cached.parent.mkdir(parents=True, exist_ok=True)
    url = load()["openvoice"]["checkpoint_url"]
    urllib.request.urlretrieve(url, cached)
    return cached


def converter():
    global _CONVERTER
    if _CONVERTER is not None:
        return _CONVERTER
    try:
        from voice.openvoice.api import ToneColorConverter
    except ImportError as exc:
        raise ToneMissing("voice_unavailable") from exc
    config = ROOT / load()["openvoice"]["config"]
    model = ToneColorConverter(str(config), device="cpu", enable_watermark=False)
    model.load_ckpt(str(_checkpoint()))
    _CONVERTER = model
    return model


def embedding(wav: Path, dest: Path) -> Path:
    model = converter()
    se = model.extract_se(str(wav))
    dest.parent.mkdir(parents=True, exist_ok=True)
    np.save(dest, se.detach().cpu().numpy())
    return dest


def load_embedding(path: Path):
    import torch

    array = np.load(path)
    return torch.from_numpy(array)


def convert(source: Path, target_embedding: Path, dest: Path) -> Path:
    model = converter()
    source_se = model.extract_se(str(source))
    target_se = load_embedding(target_embedding)
    dest.parent.mkdir(parents=True, exist_ok=True)
    model.convert(str(source), source_se, target_se, str(dest))
    return dest
