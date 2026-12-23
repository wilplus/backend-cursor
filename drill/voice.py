"""Words said well, in the person's own voice, with Qwen3-TTS.

It hears about ten seconds of the person once. Only the colour of the voice is
taken from that (`x_vector_only_mode`), not the way of speaking: when the model
also gets the recording to imitate, it copies the mistakes. Measured on 22
December 2026 with two accented speakers, likeness to the real person, where
the same person in another recording scores 0.81 and 0.76:
  colour only, 10 seconds of other sentences      0.63 and 0.62
  colour only, 3 seconds                          0.43 and 0.50
  imitating the recording, 10 seconds             0.73 and 0.70, the mistakes stay
  ElevenLabs instant clone, 70 seconds            0.40 and 0.54
  this model imitating the ElevenLabs clone       0.39 and 0.46
  Seed-VC, used before                            0.31 and 0.53
"""

from __future__ import annotations

from typing import Any

import numpy as np

MODEL = "Qwen/Qwen3-TTS-12Hz-0.6B-Base"
REVISION = "5d83992436eae1d760afd27aff78a71d676296fc"
RATE = 24000
STEPS = 12.5  # steps of the model per second of sound


def _qwen() -> Any:
    """Qwen's own code. It also asks for "sox", a program that only an older version of the model uses."""
    import sys
    from types import ModuleType

    sys.modules.setdefault("sox", ModuleType("sox"))
    from qwen_tts import Qwen3TTSModel

    return Qwen3TTSModel


class Voice:
    def __init__(self, device: str) -> None:
        import torch
        from huggingface_hub import snapshot_download

        Qwen3TTSModel = _qwen()
        folder = snapshot_download(MODEL, revision=REVISION)  # by name, it would go online on every start
        # Half the memory on a graphics chip, so it fits a small laptop. On a processor that would be slow.
        size = torch.float32 if device == "cpu" else torch.bfloat16
        self.model = Qwen3TTSModel.from_pretrained(folder, device_map=device, dtype=size)
        if device == "mps":
            # Apple's chip refuses sounds longer than 65,536 samples in one step. The processor does this part quickly.
            decoder = self.model.model.speech_tokenizer
            decoder.model.to("cpu", torch.float32)
            decoder.device = torch.device("cpu")

    def person(self, wave: np.ndarray) -> Any:
        return self.model.create_voice_clone_prompt(ref_audio=(wave, RATE), x_vector_only_mode=True)[0]

    def say(self, texts: list[str], person: Any, seed: int = 0) -> list[np.ndarray]:
        """All texts in one go: four take twice as long as one."""
        import torch

        torch.manual_seed(seed)
        longest = max(len(t.split()) for t in texts)
        waves, _ = self.model.generate_voice_clone(
            text=[t[:1].upper() + t[1:] + ("" if t[-1] in ".!?" else ".") for t in texts],
            language=["English"] * len(texts),
            voice_clone_prompt=[person] * len(texts),
            max_new_tokens=int((3 + 0.8 * longest) * STEPS),  # it must never talk on and on
        )
        return [np.asarray(w, np.float32) for w in waves]
