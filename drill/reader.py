"""A computer voice that tries out the machine when it starts, before anyone speaks. The person never hears it."""

from __future__ import annotations

import numpy as np

MODEL = "hexgrad/Kokoro-82M"
RATE = 24000
VOICE = "af_heart"


class Reader:
    def __init__(self) -> None:
        from kokoro import KModel, KPipeline

        # On the processor: it is quick there, and some of its steps do not run on Apple's chip.
        self.model = KModel(repo_id=MODEL).eval()
        self.voices = KPipeline(lang_code="a", repo_id=MODEL, model=False)

    def say(self, words: list[str]) -> np.ndarray:
        """`words` in pronunciation marks."""
        text = " ".join(words) + "."
        return self.model(text, self.voices.load_voice(VOICE)[len(text) - 1], 1.0, return_output=True).audio.cpu().numpy()
