"""A computer voice that says every sound right. The person never hears it.

It is the ruler: we know when it says each sound, so laid over a recording it
shows where every sound of that recording starts and ends.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from drill import sounds

MODEL = "hexgrad/Kokoro-82M"
RATE = 24000
FRAME = 600 / RATE  # seconds per step of Kokoro's timing
VOICE = "af_heart"


@dataclass(frozen=True)
class Spoken:
    wave: np.ndarray
    times: list[list[tuple[float, float]]]  # start and end of every sound of every word


class Reader:
    def __init__(self) -> None:
        from kokoro import KModel, KPipeline

        # On the processor: it is quick there, and some of its steps do not run on Apple's chip.
        self.model = KModel(repo_id=MODEL).eval()
        self.voices = KPipeline(lang_code="a", repo_id=MODEL, model=False)

    def say(self, words: list[list[sounds.Unit]]) -> Spoken:
        text = " ".join("".join(u[0] for u in w) for w in words) + "."
        known = self.model.vocab
        out = self.model(text, self.voices.load_voice(VOICE)[len(text) - 1], 1.0, return_output=True)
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
