"""Intervention v0: a labelled corpus clip's right way (N712).

Match the closest Act it pair, take the directions from that pair, rewrite
the line only when the verbal directions are not zero, and guide the clip's
own audio with Praat. No voice is cloned. Nothing is stored, and nothing
here reaches a speaker.
"""
from __future__ import annotations

import base64
import io
import logging
import math
import wave
from typing import Any, Callable

import numpy as np

from services.moment_picker_vv import flat
from services.vv_suite import SAMPLE_RATE, measure, verbal

logger = logging.getLogger(__name__)

# 0.35–1 on the moment's score maps to half strength through full strength.
_SCORE_FLOOR = 0.35
_SPEED_CAP = 0.30
_SEMITONE_CAP = 4.0
_LINE_GROWTH = 1.3


def _cosine(a: dict[str, float], b: dict[str, float]) -> float:
    keys = a.keys() & b.keys()
    if not keys:
        return 0.0
    dot = sum(a[k] * b[k] for k in keys)
    na = math.sqrt(sum(a[k] ** 2 for k in keys))
    nb = math.sqrt(sum(b[k] ** 2 for k in keys))
    return dot / (na * nb) if na and nb else 0.0


def _scale(score: float) -> float:
    span = max(1e-6, 1.0 - _SCORE_FLOOR)
    portion = min(1.0, max(0.0, (float(score) - _SCORE_FLOOR) / span))
    return 0.5 + 0.5 * portion


def _clip_vv(recording: dict) -> dict | None:
    clips = recording.get("clips") or []
    chosen = str(recording.get("snippet_id") or "")
    clip = next((item for item in clips if str(item.get("snippet_id")) == chosen), None)
    if clip is None and clips:
        clip = clips[0]
    suite = (clip or {}).get("vv")
    return suite if isinstance(suite, dict) else None


def _words_of(recording: dict) -> str:
    clips = recording.get("clips") or []
    chosen = str(recording.get("snippet_id") or "")
    clip = next((item for item in clips if str(item.get("snippet_id")) == chosen), None)
    if clip is None and clips:
        clip = clips[0]
    return str((clip or {}).get("words") or "")


def closest_pair(deviation: dict[str, float], recordings: list[dict], pattern: str) -> dict | None:
    """The pair of this error whose error suite points most like the clip."""
    errors = {r["session_id"]: r for r in recordings if r.get("role", "error") == "error" and r.get("pattern") == pattern}
    best: tuple[float, dict] | None = None
    for right in recordings:
        if right.get("role") != "correct":
            continue
        error = errors.get(str(right.get("pair_of") or ""))
        if not error:
            continue
        suite = _clip_vv(error)
        if not suite:
            continue
        score = _cosine(flat(suite), deviation)
        if best is None or score > best[0]:
            best = (score, {"error": error, "correct": right, "cosine": score})
    return best[1] if best else None


def directions(error_suite: dict, right_suite: dict, score: float) -> dict[str, float]:
    """Relative changes from the error to the right way, scaled by the score."""
    error, right = flat(error_suite), flat(right_suite)
    strength = _scale(score)
    pace = 1.0
    if error.get("articulation_rate_wpm"):
        pace = right.get("articulation_rate_wpm", error["articulation_rate_wpm"]) / error["articulation_rate_wpm"]
    pace = 1.0 + (pace - 1.0) * strength
    pace = min(1.0 + _SPEED_CAP, max(1.0 - _SPEED_CAP, pace))

    def delta(key: str) -> float:
        return (right.get(key, 0.0) - error.get(key, 0.0)) * strength

    end = right.get("pitch_end_slope", 0.0)
    return {
        "pace_ratio": pace,
        "pause_share": delta("pause_share"),
        "pitch_range_st": min(_SEMITONE_CAP, max(-_SEMITONE_CAP, delta("pitch_range_st"))),
        "pitch_end_sign": 1.0 if end >= 0 else -1.0,
        "loudness_end_drop_db": delta("loudness_end_drop_db"),
        "hedges_per_100": delta("hedges_per_100"),
        "fillers_per_100": delta("fillers_per_100"),
    }


def verbal_moves(plan: dict[str, float]) -> bool:
    return plan.get("hedges_per_100", 0.0) != 0.0 or plan.get("fillers_per_100", 0.0) != 0.0


def line_ok(original: str, new: str, language: str) -> bool:
    """Refuse a line that grew past 1.3× or got hedgier or more filled."""
    if not new or len(new) > _LINE_GROWTH * max(len(original), 1):
        return False
    before, after = verbal(original, language), verbal(new, language)
    return (after.get("hedges_per_100") or 0) <= (before.get("hedges_per_100") or 0) and (
        after.get("fillers_per_100") or 0) <= (before.get("fillers_per_100") or 0)


def _examples(recordings: list[dict], pattern: str) -> list[tuple[str, str]]:
    errors = {r["session_id"]: r for r in recordings if r.get("role", "error") == "error" and r.get("pattern") == pattern}
    pairs: list[tuple[str, str]] = []
    for right in recordings:
        error = errors.get(str(right.get("pair_of") or "")) if right.get("role") == "correct" else None
        if not error:
            continue
        said, fixed = _words_of(error), _words_of(right)
        if said and fixed:
            pairs.append((said, fixed))
        if len(pairs) == 3:
            break
    return pairs


def rewrite_line(words: str, pattern: str, examples: list[tuple[str, str]], language: str,
                 complete: Callable[[list[dict[str, str]]], str | None], direction: str = "") -> str | None:
    """One new line. None when the model gives nothing usable.

    ``direction`` is the founder's own instruction, such as slower or warmer.
    """
    shots = "\n".join(f"Error: {old}\nRight way: {new}" for old, new in examples)
    steer = f"\nHow to say it: {direction.strip()}" if direction.strip() else ""
    messages = [
        {"role": "system", "content": "Rewrite the line with fewer hedges and fillers. Keep the meaning. One line only."},
        {"role": "user", "content": f"Mistake: {pattern}\nLanguage: {language}\n{shots}\nError: {words}{steer}\nRight way:"},
    ]
    text = complete(messages)
    if not isinstance(text, str):
        return None
    line = text.strip().splitlines()[0].strip() if text.strip() else ""
    return line if line_ok(words, line, language) else None


def _pitch_points(tier: Any) -> list[tuple[float, float]]:
    from parselmouth.praat import call
    count = int(call(tier, "Get number of points"))
    points = []
    for index in range(1, count + 1):
        freq = call(tier, "Get value at index", index)
        if isinstance(freq, (int, float)) and math.isfinite(freq) and freq > 0:
            points.append((float(call(tier, "Get time from index", index)), float(freq)))
    return points


def _retier(tier: Any, points: list[tuple[float, float]]) -> None:
    from parselmouth.praat import call
    count = int(call(tier, "Get number of points"))
    for index in range(count, 0, -1):
        call(tier, "Remove point", index)
    for time, freq in points:
        call(tier, "Add point", time, freq)


def _shaped_pitch(points: list[tuple[float, float]], range_st: float, end_sign: float, duration: float) -> list[tuple[float, float]]:
    if not points:
        return []
    median = float(np.median([freq for _, freq in points]))
    expand = 1.0 + (range_st / _SEMITONE_CAP) * 0.5
    shaped = []
    for time, freq in points:
        distance = 12.0 * math.log2(freq / median) if median else 0.0
        bent = distance * expand
        if duration and time > duration * 0.8:
            bent += end_sign * min(2.0, abs(range_st) or 1.0) * ((time / duration) - 0.8) / 0.2
        shaped.append((time, median * 2 ** (bent / 12.0)))
    return shaped


def _silence_at(duration: float, words: list[dict] | None, delta: float) -> float:
    """Where a pause goes: the word boundary nearest the middle, else the middle."""
    middle = duration / 2.0
    if delta <= 0 or not words:
        return middle
    boundaries = []
    for word in words:
        end = word.get("end")
        if isinstance(end, (int, float)):
            boundaries.append(float(end))
    return min(boundaries, key=lambda at: abs(at - middle)) if boundaries else middle


def guide(sig: np.ndarray, plan: dict[str, float], words: list[dict] | None = None) -> np.ndarray | None:
    """Praat on the clip's own audio. None when it cannot be built."""
    try:
        import parselmouth
        from parselmouth.praat import call
    except Exception:
        logger.warning("intervention: Praat was not imported", exc_info=True)
        return None
    sound = parselmouth.Sound(np.asarray(sig, dtype=np.float64), SAMPLE_RATE)
    manipulation = call(sound, "To Manipulation", 0.01, 75, 500)
    duration_tier = call(manipulation, "Extract duration tier")
    factor = 1.0 / plan.get("pace_ratio", 1.0)
    call(duration_tier, "Add point", sound.xmin, factor)
    call(duration_tier, "Add point", sound.xmax, factor)
    call([manipulation, duration_tier], "Replace duration tier")
    pitch = call(manipulation, "Extract pitch tier")
    _retier(pitch, _shaped_pitch(
        _pitch_points(pitch), plan.get("pitch_range_st", 0.0), plan.get("pitch_end_sign", -1.0), sound.duration))
    call([manipulation, pitch], "Replace pitch tier")
    spoken = call(manipulation, "Get resynthesis (overlap-add)")
    audio = np.asarray(spoken.values[0], dtype=np.float32)
    extra = int(max(0.0, plan.get("pause_share", 0.0)) * len(sig))
    if extra:
        at = int(_silence_at(sound.duration, words, plan.get("pause_share", 0.0)) * SAMPLE_RATE * factor)
        at = min(max(at, 0), len(audio))
        audio = np.concatenate([audio[:at], np.zeros(extra, dtype=np.float32), audio[at:]])
    return audio


def _wav(sig: np.ndarray) -> str:
    frames = np.clip(sig, -1.0, 1.0)
    pcm = (frames * 32767.0).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(SAMPLE_RATE)
        handle.writeframes(pcm.tobytes())
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _moved(before: dict, after: dict, plan: dict[str, float]) -> dict[str, bool]:
    def went(key: str, want: float) -> bool:
        if abs(want) < 1e-6:
            return True
        return (after.get(key, 0.0) - before.get(key, 0.0)) * want > 0

    pace_want = 1.0 - plan.get("pace_ratio", 1.0)
    return {
        "pace": went("articulation_rate_wpm", pace_want),
        "pause_share": went("pause_share", plan.get("pause_share", 0.0)),
        "pitch_range_st": went("pitch_range_st", plan.get("pitch_range_st", 0.0)),
        "pitch_end_slope": went("pitch_end_slope", plan.get("pitch_end_sign", 0.0)),
    }


def _wav_bytes(sig: np.ndarray) -> bytes:
    return base64.b64decode(_wav(sig))


def say_in_their_voice(voice: Any, *, owner_key: str, sample: bytes, delivery: bytes | None,
                       line: str, line_changed: bool) -> bytes:
    """One click: a temporary clone of this clip says the corrected version,
    then the clone is deleted. A provider refusal is not replaced by another
    method. Nothing is stored."""
    from config import Config
    voice_id = None
    try:
        voice_id = voice.create_voice(owner_key=owner_key, sample=sample, filename="clip.wav",
                                      content_type="audio/wav")
        if line_changed and line.strip():
            spoken = voice.speak(owner_key=owner_key, voice_id=voice_id, body={
                "text": line, "model_id": Config.ELEVENLABS_MODEL_ID})
        else:
            spoken = voice.convert(owner_key=owner_key, voice_id=voice_id,
                                   audio=delivery or sample, filename="guide.wav",
                                   content_type="audio/wav")
        return spoken.audio
    finally:
        if voice_id:
            try:
                voice.delete_voice(owner_key=owner_key, voice_id=voice_id)
            except Exception:
                logger.warning("intervention: the temporary voice was not deleted", exc_info=True)


def voice_for_clip(sig: np.ndarray | None, words: str, pattern: str, deviation: dict[str, float], score: float,
                   recordings: list[dict], language: str, timed: list[dict] | None,
                   complete: Callable[[list[dict[str, str]]], str | None] | None,
                   voice: Any, owner_key: str) -> dict:
    """The corrected version, said in a temporary clone of this clip. The
    clone exists only for this call."""
    made = for_clip(sig, words, pattern, deviation, score, recordings, language, timed, complete)
    if sig is None or len(sig) < SAMPLE_RATE // 2:
        return made
    from services.elevenlabs_client import VoiceProviderError
    line = str(made.get("line") or words)
    changed = bool(made.get("line_changed")) and bool(line.strip())
    delivery = base64.b64decode(made["audio"]) if isinstance(made.get("audio"), str) else None
    if not changed and delivery is None:
        made["voice"] = None
        return made
    try:
        spoken = say_in_their_voice(
            voice, owner_key=owner_key, sample=_wav_bytes(sig), delivery=delivery,
            line=line, line_changed=changed)
    except VoiceProviderError as error:
        made["voice"] = None
        made["voice_error"] = error.kind
        made["voice_status"] = error.status
        made["voice_code"] = error.code
        made["voice_message"] = error.message
        return made
    made["voice"] = base64.b64encode(spoken).decode("ascii")
    return made


_DEFAULT_PLAN: dict[str, float] = {
    "pace_ratio": 0.9, "pause_share": 0.04, "pitch_range_st": 1.5, "pitch_end_sign": -1.0,
    "loudness_end_drop_db": -1.0, "hedges_per_100": -1.0, "fillers_per_100": -1.0,
}


def for_clip(sig: np.ndarray | None, words: str, pattern: str, deviation: dict[str, float], score: float,
            recordings: list[dict], language: str, timed: list[dict] | None,
            complete: Callable[[list[dict[str, str]]], str | None] | None,
            direction: str = "", forced_line: str | None = None) -> dict:
    """The right way for one clip. A missing or tiny clip says so and stops."""
    if sig is None or len(sig) < SAMPLE_RATE // 2:
        return {"line": words, "line_changed": False, "directions": {}, "audio": None,
                "generated": None, "guided": None, "reason": "no_audio", "check": {"moved": False, "cues": {}}}
    return build(sig, words, pattern, deviation, score, recordings, language, timed, complete,
                 direction, forced_line)


def build(sig: np.ndarray, words: str, pattern: str, deviation: dict[str, float], score: float,
          recordings: list[dict], language: str, timed: list[dict] | None,
          complete: Callable[[list[dict[str, str]]], str | None] | None,
          direction: str = "", forced_line: str | None = None) -> dict:
    """The right way for one clip.

    A pair sets the guide. With no pair, a small default guide still runs so
    the after can be heard. ``forced_line`` keeps the founder's own words.
    ``direction`` is passed to the rewrite. The audio is returned with the check.
    """
    pair = closest_pair(deviation, recordings, pattern)
    if pair:
        plan = directions(_clip_vv(pair["error"]) or {}, _clip_vv(pair["correct"]) or {}, score)
        guided = "pair"
    else:
        plan = dict(_DEFAULT_PLAN)
        guided = "default"
    line, changed = words, False
    if isinstance(forced_line, str) and forced_line.strip() and line_ok(words, forced_line.strip(), language):
        line, changed = forced_line.strip(), forced_line.strip() != words
    elif complete is not None and (verbal_moves(plan) or bool(direction.strip()) or guided == "default"):
        rewritten = rewrite_line(words, pattern, _examples(recordings, pattern), language, complete, direction)
        if rewritten and rewritten != words:
            line, changed = rewritten, True
    audio = guide(sig, plan, timed)
    if audio is None:
        return {"line": line, "line_changed": changed, "directions": plan, "audio": None,
                "generated": None, "guided": guided, "reason": "no_guide", "check": {"moved": False, "cues": {}}}
    before = (measure(sig, words, language).get("vocal") or {})
    after = (measure(audio, words, language).get("vocal") or {})
    cues = _moved(before, after, plan)
    moved = all(cues.values())
    return {
        "line": line, "line_changed": changed, "directions": plan,
        "audio": _wav(audio),
        "generated": True,
        "guided": guided,
        "reason": None if moved else "not_moved",
        "check": {"moved": moved, "cues": cues},
    }
