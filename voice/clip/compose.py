"""Join the coach line, the student's word, the edit, and the sentence."""
from __future__ import annotations

import logging
from pathlib import Path

import numpy as np

from voice.config import variant_settings
from voice.content import coach_audio_path
from voice.measure.clean import clean_wav
from voice.measure.signal import read_wav, write_wav

logger = logging.getLogger(__name__)


def build_clip(
    cleaned: Path,
    out_dir: Path,
    chosen: dict | None,
    words: list[dict],
    config: dict,
    exaggerated: bool = False,
) -> dict:
    audio, rate = read_wav(cleaned)
    write_wav(out_dir / "steps" / "step0.wav", audio, rate)
    settings = variant_settings(config, exaggerated)
    edited = _edit(audio, rate, chosen, words, settings)
    write_wav(out_dir / "steps" / "step1.wav", edited, rate)
    loud = _edit(audio, rate, chosen, words, variant_settings(config, True))
    write_wav(out_dir / "steps" / "exaggerated.wav", loud, rate)
    parts = _parts(cleaned, audio, edited, rate, chosen, words, out_dir)
    clip = np.concatenate(parts) if parts else audio
    write_wav(out_dir / "clip.wav", clip, rate)
    return {"clip": str(out_dir / "clip.wav"), "parts": len(parts)}


def _parts(cleaned, audio, edited, rate, chosen, words, out_dir) -> list:
    parts = []
    coach = coach_audio_path(chosen["pattern"]) if chosen else None
    if coach is not None:
        coach_wav = out_dir / "steps" / "coach.wav"
        clean_wav(coach, coach_wav, rate)
        coach_audio, _ = read_wav(coach_wav)
        parts.append(coach_audio)
    word = _word_span(audio, rate, chosen, words)
    if word is not None:
        parts.append(word)
        fixed = _word_span(edited, rate, chosen, words)
        if fixed is not None:
            parts.extend([fixed, fixed])
    parts.append(edited)
    return parts


def _word_span(audio, rate, chosen, words):
    if not chosen:
        return None
    match = next((row for row in words if row["word"] == chosen.get("word")), None)
    if match is None:
        return None
    start = int(float(match["start"]) * rate)
    end = int(float(match["end"]) * rate)
    if end <= start:
        return None
    return audio[start:end]


def _edit(audio, rate, chosen, words, settings):
    if not chosen:
        return audio.copy()
    try:
        import parselmouth
        from parselmouth.praat import call
    except ImportError:
        logger.info("Praat is not installed; the clip keeps the cleaned recording")
        return audio.copy()
    sound = parselmouth.Sound(audio.astype(np.float64), sampling_frequency=rate)
    edited = _praat_edit(sound, chosen, words, settings, call)
    samples = edited.values[0]
    return np.asarray(samples, dtype=np.float32)


def _praat_edit(sound, chosen, words, settings, call):
    pattern = chosen.get("pattern")
    if pattern == "final_fall":
        return _shift_pitch(sound, float(settings["final_fall_st"]) * -1.0, call)
    if pattern == "focus_words":
        return _shift_pitch(sound, float(settings["focus_st"]), call)
    if pattern == "word_stress":
        return _shift_pitch(sound, float(settings["promote_st"]), call)
    if pattern == "vowel_reduction":
        factor = float(settings["function_duration"])
        return call(sound, "Lengthen (overlap-add)", 75, 600, factor)
    return sound


def _shift_pitch(sound, semitones: float, call):
    factor = 2 ** (semitones / 12.0)
    return call(sound, "Change gender", 75, 600, factor, 1.0, 1.0, 1.0)
