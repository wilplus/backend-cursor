"""Pick exactly one active pattern from the measurements."""
from __future__ import annotations

import numpy as np

from voice.content import kept_word_stress_targets, stress_map
from voice.measure.signal import hz_to_st, median_pitch


def analyse_words(audio, rate: int, words: list[dict], sentence: dict, config: dict) -> dict:
    pitch_frames = None
    from voice.measure.signal import frame_pitch_hz
    pitch_frames = frame_pitch_hz(audio, rate)
    median = median_pitch(pitch_frames)
    measured = [_measure_word(audio, rate, word, median) for word in words]
    findings = []
    findings.extend(_word_stress(measured, sentence, config))
    findings.extend(_focus_words(measured, sentence))
    findings.extend(_final_fall(measured, sentence, median, config))
    findings.extend(_vowel_reduction(measured, sentence))
    chosen = _pick(findings)
    return {
        "median_hz": median,
        "words": measured,
        "findings": findings,
        "chosen": chosen,
    }


def _measure_word(audio, rate: int, word: dict, median: float) -> dict:
    start = int(float(word["start"]) * rate)
    end = max(int(float(word["end"]) * rate), start + 1)
    span = audio[start:end]
    duration = (end - start) / float(rate)
    intensity = float(np.mean(np.abs(span))) if span.size else 0.0
    pitch = _span_pitch(span, rate)
    return {
        "word": word["word"],
        "start": float(word["start"]),
        "end": float(word["end"]),
        "duration": duration,
        "intensity": intensity,
        "pitch_st": hz_to_st(pitch, median) if pitch else 0.0,
    }


def _span_pitch(span, rate: int) -> float:
    from voice.measure.signal import frame_pitch_hz, median_pitch
    if span.size < 16:
        return 0.0
    return median_pitch(frame_pitch_hz(span, rate))


def _word_stress(measured: list[dict], sentence: dict, config: dict) -> list[dict]:
    targets = set(kept_word_stress_targets(sentence))
    stress = stress_map()
    found = []
    margin = float(config["stress_margin"])
    for row in measured:
        word = row["word"]
        if word not in targets or word not in stress:
            continue
        # One prominence number per word is all a missing phone alignment
        # can support. A close call stays unclear, never an error.
        prominence = row["pitch_st"] + row["duration"]
        if abs(prominence) < margin:
            continue
        found.append({
            "pattern": "word_stress",
            "word": word,
            "confidence": min(abs(prominence), 1.0),
            "expected_syllable": stress[word],
        })
    return found


def _focus_words(measured: list[dict], sentence: dict) -> list[dict]:
    focus = {str(word).lower() for word in sentence.get("focus_words") or []}
    if not focus or not measured:
        return []
    loudest = max(measured, key=lambda row: row["intensity"])
    if loudest["word"] in focus:
        return []
    target = next((row for row in measured if row["word"] in focus), None)
    if target is None:
        return []
    gap = loudest["intensity"] - target["intensity"]
    return [{"pattern": "focus_words", "word": target["word"], "confidence": min(max(gap, 0.1), 1.0)}]


def _final_fall(measured: list[dict], sentence: dict, median: float, config: dict) -> list[dict]:
    if not sentence.get("statement") or not measured or median <= 0:
        return []
    last = measured[-1]
    if last["pitch_st"] <= -float(config["final_fall_st"]):
        return []
    return [{"pattern": "final_fall", "word": last["word"], "confidence": 0.6}]


def _vowel_reduction(measured: list[dict], sentence: dict) -> list[dict]:
    small = {"to", "the", "a", "of", "can"}
    content = [row for row in measured if row["word"] not in small]
    if not content:
        return []
    typical = float(np.median([row["duration"] for row in content]))
    found = []
    for row in measured:
        if row["word"] in small and row["duration"] > typical:
            found.append({
                "pattern": "vowel_reduction",
                "word": row["word"],
                "confidence": 0.5,
            })
    return found


def _pick(findings: list[dict]) -> dict | None:
    if not findings:
        return None
    priority = {
        "word_stress": 4,
        "focus_words": 3,
        "final_fall": 2,
        "vowel_reduction": 1,
    }
    return max(findings, key=lambda row: priority.get(row["pattern"], 0) * float(row["confidence"]))
