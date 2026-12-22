"""Seed-VC: says a sentence again in the person's own voice.

Seed-VC's code and weights are GPL-3.0. They are downloaded at setup into the
cache and are not part of this repository.
"""

from __future__ import annotations

import sys
import types
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

REPO = "Plachta/Seed-VC"
CODE_REVISION = "84a7891703108b9d1167cd38c31906d070386f25"
WEIGHTS_REVISION = "257283f9f41585055e8f858fba4fd044e5caed6e"
WEIGHTS = "DiT_seed_v2_uvit_whisper_small_wavenet_bigvgan_pruned.pth"
CONFIG = "config_dit_mel_seed_uvit_whisper_small_wavenet.yml"
VOCODER = "nvidia/bigvgan_v2_22khz_80band_256x"
VOCODER_REVISION = "633ff708ed5b74903e86ff1298cf4a98e921c513"
WHISPER = "openai/whisper-small"
WHISPER_REVISION = "973afd24965f72e36ca33b3055d56a652f456b4d"
RATE = 22050
HOP = 256
STEPS = 5  # 5 steps sounded as close to the person as 25 (0.71 on the speaker check, 22 December 2026)
GUIDANCE = 0.7
# A Mac's graphics chip refuses any step with more than 65,536 points, which is 128 frames here.
# So audio is made in overlapping pieces. The result is the same as in one go (-96 dB apart).
PIECE = 120  # frames
AIR = 24  # frames of overlap on each side, thrown away


@dataclass(frozen=True)
class Person:
    """What the voice model keeps of the person: their sound, their style, what they said."""

    mel: Any
    style: Any
    content: Any


def pieces(frames: int) -> list[tuple[int, int, int, int]]:
    """What to keep (start, end) and what to run (first, last), for each piece."""
    step = PIECE - 2 * AIR
    return [
        (a, min(frames, a + step), max(0, a - AIR), min(frames, a + step + AIR)) for a in range(0, frames, step)
    ]


def _code() -> Path:
    from huggingface_hub import snapshot_download

    wanted = ["modules/**/*.py", "modules/*.py", "dac/**/*.py", "campplus_cn_common.bin"]
    root = Path(snapshot_download(REPO, repo_type="space", revision=CODE_REVISION, allow_patterns=wanted))
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    # Only the quantizer of `dac` is used; its package file would pull in a training toolkit.
    for name, folder in (("dac", root / "dac"), ("dac.nn", root / "dac" / "nn")):
        package = types.ModuleType(name)
        package.__path__ = [str(folder)]
        sys.modules[name] = package
    return root


def _weights_only() -> None:
    """A weights file can carry code. Never run it."""
    import torch

    if getattr(torch.load, "safe", False):
        return
    load = torch.load

    def safe_load(*args: Any, **kwargs: Any) -> Any:
        return load(*args, **{**kwargs, "weights_only": True})

    safe_load.safe = True  # type: ignore[attr-defined]
    torch.load = safe_load


class Voice:
    def __init__(self, device: str) -> None:
        import torch
        import yaml
        from huggingface_hub import hf_hub_download
        from transformers import AutoFeatureExtractor, WhisperModel

        self.device = torch.device(device)
        root = _code()
        _weights_only()
        from modules.audio import mel_spectrogram
        from modules.bigvgan import bigvgan
        from modules.campplus.DTDNN import CAMPPlus
        from modules.commons import build_model, load_checkpoint, recursive_munch

        path = hf_hub_download(REPO, CONFIG, revision=WEIGHTS_REVISION)
        cfg = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        shape = cfg["preprocess_params"]["spect_params"]
        model = build_model(recursive_munch(cfg["model_params"]), stage="DiT")
        weights = hf_hub_download(REPO, WEIGHTS, revision=WEIGHTS_REVISION)
        self.model = load_checkpoint(
            model, None, weights, load_only_params=True, ignore_modules=[], is_distributed=False
        )[0]
        for part in self.model:
            self.model[part].eval().to(self.device)
        self.model.cfm.estimator.setup_caches(max_batch_size=1, max_seq_length=8192)
        self.model.length_regulator.to(self.device)
        self._mel = lambda x: mel_spectrogram(
            x, n_fft=shape["n_fft"], win_size=shape["win_length"], hop_size=shape["hop_length"],
            num_mels=shape["n_mels"], sampling_rate=RATE, fmin=0, fmax=None, center=False,
        )
        self.style = CAMPPlus(feat_dim=80, embedding_size=192)
        self.style.load_state_dict(torch.load(root / "campplus_cn_common.bin", map_location="cpu"))
        self.style.eval().to(self.device)
        self.vocoder = bigvgan.BigVGAN.from_pretrained(VOCODER, revision=VOCODER_REVISION, use_cuda_kernel=False)
        self.vocoder.remove_weight_norm()
        self.vocoder.eval().to(self.device)
        self.whisper = WhisperModel.from_pretrained(WHISPER, revision=WHISPER_REVISION, torch_dtype=torch.float32)
        del self.whisper.decoder
        self.whisper.eval().to(self.device)
        self.features = AutoFeatureExtractor.from_pretrained(WHISPER, revision=WHISPER_REVISION)

    def mel(self, wave: np.ndarray) -> Any:
        import torch

        with torch.inference_mode():
            return self._mel(torch.from_numpy(wave.astype(np.float32))[None].to(self.device))

    def _content(self, wave16: np.ndarray, frames: int) -> Any:
        import torch

        x = self.features([wave16], return_tensors="pt", return_attention_mask=True, sampling_rate=16000)
        masked = self.whisper._mask_input_features(x.input_features, attention_mask=x.attention_mask)
        heard = self.whisper.encoder(masked.to(self.device), return_dict=True).last_hidden_state
        heard = heard[:, : len(wave16) // 320 + 1]
        length = torch.LongTensor([frames]).to(self.device)
        return self.model.length_regulator(heard, ylens=length, n_quantizers=3, f0=None)[0]

    def person(self, wave: np.ndarray) -> Person:
        """One short recording at 22 050 Hz is enough."""
        import librosa
        import torch
        import torchaudio

        with torch.inference_mode():
            wave16 = librosa.resample(wave, orig_sr=RATE, target_sr=16000)
            mel = self.mel(wave)
            bank = torchaudio.compliance.kaldi.fbank(
                torch.from_numpy(wave16)[None], num_mel_bins=80, dither=0, sample_frequency=16000
            )
            bank = (bank - bank.mean(0, keepdim=True))[None].to(self.device)
            return Person(mel, self.style(bank), self._content(wave16, mel.size(2)))

    def say(self, guide: np.ndarray, person: Person, seed: int = 0) -> Any:
        """The guide, in the person's voice, as a mel picture. `sound` turns pictures into audio."""
        import librosa
        import torch

        with torch.inference_mode():
            torch.manual_seed(seed)
            wave16 = librosa.resample(guide, orig_sr=RATE, target_sr=16000)
            content = self._content(wave16, self.mel(guide).size(2))
            both = torch.cat([person.content, content], 1)
            length = torch.LongTensor([both.size(1)]).to(self.device)
            out = self.model.cfm.inference(
                both, length, person.mel, person.style, None, STEPS, inference_cfg_rate=GUIDANCE
            )
            return out[:, :, person.mel.size(2) :].float()

    def sound(self, mel: Any) -> np.ndarray:
        import torch

        mel, out = torch.as_tensor(mel), []
        with torch.inference_mode():
            for start, end, first, last in pieces(mel.size(2)):
                wave = self.vocoder(mel[:, :, first:last].float().to(self.device))[0, 0]
                out.append(wave[(start - first) * HOP : (end - first) * HOP].cpu().numpy())
        return np.concatenate(out)
