"""The pronunciation guide. It says exactly the sounds it is given, and the person never hears it."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from drill import sounds
from drill.ear import Pattern

MODEL = "hexgrad/Kokoro-82M"
RATE = 24000
FRAME = 600 / RATE  # seconds per step of Kokoro's timing
LOW, HIGH = "am_michael", "af_heart"
LOW_PITCH_HZ = 165.0


@dataclass(frozen=True)
class Spoken:
    wave: np.ndarray
    times: list[list[tuple[float, float]]]  # start and end of every sound of every word


def with_kept(text: str, keep: list[Pattern]) -> list[list[sounds.Unit]]:
    """Every sound right, except the patterns in `keep`: those stay as the person said them."""
    words = [sounds.units(w) for w in sounds.letters(text)]
    for p in keep:
        old = words[p.word][p.sound][0]
        mark = "".join(c for c in old if c in sounds.STRESS)
        said = sounds.TO_LETTERS.get(p.said, p.said) if p.said else ""
        words[p.word][p.sound] = (mark + said, p.said)
    return words


class Reader:
    def __init__(self) -> None:
        from kokoro import KModel, KPipeline

        # On the processor: it is quick there, and some of its steps do not run on Apple's chip.
        self.model = KModel(repo_id=MODEL).eval()
        self.voices = KPipeline(lang_code="a", repo_id=MODEL, model=False)

    def say(self, words: list[list[sounds.Unit]], voice: str, speed: float = 1.0) -> Spoken:
        text = " ".join("".join(u[0] for u in w) for w in words) + "."
        known = self.model.vocab
        out = self.model(text, self.voices.load_voice(voice)[len(text) - 1], speed, return_output=True)
        ends = np.concatenate([[0], np.cumsum(out.pred_dur.cpu().numpy())]) * FRAME
        k, times = 1, []
        for word in words:
            row = []
            for marks, _ in word:
                n = sum(c in known for c in marks)
                row.append((float(ends[k]), float(ends[k + n])))
                k += n
            times.append(row)
            k += 1  # the space
        return Spoken(out.audio.cpu().numpy(), times)


def voice_for(wave: np.ndarray, rate: int) -> str:
    """A low guide for a low voice, so the voice model has less to change."""
    import librosa

    pitch = librosa.yin(wave, fmin=65, fmax=400, sr=rate)
    loud = librosa.feature.rms(y=wave, frame_length=2048, hop_length=512)[0]
    n = min(len(pitch), len(loud))
    voiced = pitch[:n][loud[:n] > np.median(loud)]
    return LOW if len(voiced) and np.median(voiced) < LOW_PITCH_HZ else HIGH
