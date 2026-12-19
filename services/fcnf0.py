"""FCNF0++, the pitch ruler (N796, N811). Loads the pretrained checkpoint,
checks its fingerprint and draws the pitch line: one pitch and one confidence
per 10 ms of 16 kHz audio. Used by offline tremble training and, once a
detector is validated, by the detector in services/tremble_detector.py.
No network model downloads.
"""
from __future__ import annotations

import hashlib
import os
import threading
from functools import lru_cache
from pathlib import Path

import numpy as np

CHECKSUM = "28d89add04722461f831249a338b74516a96dedd3301ed794c18953d51d1b960"
_LOCK = threading.Lock()


@lru_cache(maxsize=1)
def checkpoint() -> Path:
    path = Path(os.environ["FCNF0_CHECKPOINT"])
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != CHECKSUM:
            raise ValueError("FCNF0++ checkpoint mismatch")
    return path


def contour(signal):
    import penn
    import torch

    audio = torch.as_tensor(np.asarray(signal, dtype=np.float32)).reshape(1, -1)
    # PENN caches a model globally. Serialize access within each worker.
    with _LOCK, torch.inference_mode():
        pitch, strength = penn.from_audio(audio, sample_rate=16000, hopsize=.01,
                                          fmin=60., fmax=550., checkpoint=checkpoint(),
                                          center="half-hop", batch_size=256)
    return pitch.cpu().numpy().ravel(), strength.cpu().numpy().ravel()
