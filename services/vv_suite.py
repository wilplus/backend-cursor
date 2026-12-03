"""The VV suite: one utterance's vocal and verbal cues (N709).

The same cues for every utterance, so an acted error and its correct
version can be compared. Version ``vv-1``, the founder's accepted v1:

VOCAL (vocalum), the eGeMAPS parameter families (Eyben et al. 2016)
computed with Praat (parselmouth) and librosa, plus fluency measures.
openSMILE itself is not used: its licence allows non-commercial use only.

* pitch, in semitones from 27.5 Hz: mean, spread, 20th and 80th
  percentile, range, mean rising and falling slope, and the slope of the
  last quarter of voiced speech (does the line fall or rise at the end);
* voice quality: jitter, shimmer, harmonics-to-noise ratio;
* formants F1 to F3;
* loudness (Praat intensity, dB): mean, spread, slope over the utterance,
  and the drop of its last fifth (a fading ending);
* spectral balance (voice colour): alpha ratio, Hammarberg index, the
  spectral slopes 0-500 Hz and 500-1500 Hz, MFCC 1 to 4;
* fluency: speech rate, articulation rate (pauses taken out), pause count,
  mean pause, pause share, words per run between pauses. Where the pauses
  fall (inside a phrase or between ideas) needs word timings: not yet.

VERBAL (verbum), from the transcript, Polish and English lists:
fillers, hedges, repetitions, self-repairs, tag questions, intensifiers,
politeness markers (powerless language: Lakoff; O'Barr and Atkins;
disfluency: Shriberg), sentence count and length, and lexical variety.

Every value is best-effort: a cue that cannot be read is None. Nothing
here reaches a speaker: it is the founder's measuring tape.
"""
from __future__ import annotations

import logging
import re
from itertools import pairwise
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

VERSION = "vv-1"
PL_VERBAL_RULES = "pl-2"
SAMPLE_RATE = 16000
_F0_REF_HZ = 27.5

# ── vocal ────────────────────────────────────────────────────────────────


def _r(value: Any, digits: int = 2) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return round(number, digits) if np.isfinite(number) else None


def _slope(values: np.ndarray, step_s: float) -> float | None:
    if len(values) < 3:
        return None
    x = np.arange(len(values)) * step_s
    return _r(np.polyfit(x, values, 1)[0])


def _pitch(sound: Any) -> dict:
    pitch = sound.to_pitch(time_step=0.01, pitch_floor=75, pitch_ceiling=500)
    hz = pitch.selected_array["frequency"]
    voiced = hz[hz > 0]
    if len(voiced) < 5:
        return {}
    st = 12 * np.log2(voiced / _F0_REF_HZ)
    steps = np.diff(st) / 0.01
    rising, falling = steps[steps > 0], steps[steps < 0]
    tail = st[-max(3, len(st) // 4):]
    return {
        "pitch_mean_st": _r(np.mean(st)), "pitch_sd_st": _r(np.std(st)),
        "pitch_p20_st": _r(np.percentile(st, 20)), "pitch_p80_st": _r(np.percentile(st, 80)),
        "pitch_range_st": _r(np.percentile(st, 80) - np.percentile(st, 20)),
        "pitch_rising_slope": _r(np.mean(rising)) if len(rising) else None,
        "pitch_falling_slope": _r(np.mean(falling)) if len(falling) else None,
        "pitch_end_slope": _slope(tail, 0.01),
    }


def _voice_quality(sound: Any) -> dict:
    from parselmouth.praat import call
    points = call(sound, "To PointProcess (periodic, cc)", 75, 500)
    harmonicity = call(sound, "To Harmonicity (cc)", 0.01, 75, 0.1, 1.0)
    formants = call(sound, "To Formant (burg)", 0, 5, 5500, 0.025, 50)
    out = {
        "jitter_local": _r(call(points, "Get jitter (local)", 0, 0, 0.0001, 0.02, 1.3), 4),
        "shimmer_local": _r(call([sound, points], "Get shimmer (local)", 0, 0, 0.0001, 0.02, 1.3, 1.6), 4),
        "hnr_db": _r(call(harmonicity, "Get mean", 0, 0)),
    }
    for n in (1, 2, 3):
        out[f"f{n}_hz"] = _r(call(formants, "Get mean", n, 0, 0, "hertz"), 0)
    return out


def _loudness(sound: Any) -> dict:
    db = sound.to_intensity(minimum_pitch=75).values[0]
    db = db[np.isfinite(db)]
    # Speech only: frames within 40 dB of the loudest, so a pause is not
    # read as very quiet speech.
    db = db[db > (db.max(initial=0.0) - 40)] if len(db) else db
    if len(db) < 5:
        return {}
    tail = db[-max(2, len(db) // 5):]
    return {
        "loudness_mean_db": _r(np.mean(db)), "loudness_sd_db": _r(np.std(db)),
        "loudness_slope_db_s": _slope(db, 0.01), "loudness_end_drop_db": _r(np.mean(tail) - np.mean(db)),
    }


def _band_db(power: np.ndarray, freqs: np.ndarray, low: float, high: float, how: str = "sum") -> float:
    band = power[(freqs >= low) & (freqs < high)]
    value = band.sum() if how == "sum" else band.max(initial=0.0)
    return float(10 * np.log10(value + 1e-12))


def _band_slope(power: np.ndarray, freqs: np.ndarray, low: float, high: float) -> float | None:
    mask = (freqs >= low) & (freqs < high)
    if mask.sum() < 3:
        return None
    return _r(np.polyfit(freqs[mask], 10 * np.log10(power[mask] + 1e-12), 1)[0] * 1000, 3)


def _spectral(sig: np.ndarray) -> dict:
    import librosa
    spectrum = np.abs(librosa.stft(sig, n_fft=1024, hop_length=256)) ** 2
    freqs = librosa.fft_frequencies(sr=SAMPLE_RATE, n_fft=1024)
    power = spectrum.mean(axis=1)
    mfcc = librosa.feature.mfcc(y=sig, sr=SAMPLE_RATE, n_mfcc=5).mean(axis=1)
    return {
        "alpha_ratio_db": _r(_band_db(power, freqs, 1000, 5000) - _band_db(power, freqs, 50, 1000)),
        "hammarberg_db": _r(_band_db(power, freqs, 0, 2000, "max") - _band_db(power, freqs, 2000, 5000, "max")),
        "spectral_slope_0_500": _band_slope(power, freqs, 0, 500),
        "spectral_slope_500_1500": _band_slope(power, freqs, 500, 1500),
        **{f"mfcc{n}": _r(mfcc[n]) for n in range(1, 5)},
    }


def _fluency(sig: np.ndarray, words: int) -> dict:
    from services.audio_metrics import FRAME_MS, _frame_rms_db, _pause_runs_ms
    duration = len(sig) / SAMPLE_RATE
    pauses = _pause_runs_ms(_frame_rms_db(sig))
    paused = sum(pauses) / 1000
    speaking = max(duration - paused, FRAME_MS / 1000)
    return {
        "duration_s": _r(duration),
        "speech_rate_wpm": _r(words / duration * 60, 1) if words and duration else None,
        "articulation_rate_wpm": _r(words / speaking * 60, 1) if words else None,
        "pause_count": len(pauses),
        "pause_mean_ms": _r(np.mean(pauses), 0) if pauses else 0,
        "pause_share": _r(paused / duration, 3) if duration else None,
        "words_per_run": _r(words / (len(pauses) + 1), 1) if words else None,
    }


def vocal(sig: np.ndarray, words: int = 0) -> dict:
    """The vocal half from 16 kHz mono PCM. Each family is read on its own:
    one that fails is left out, never the whole suite."""
    import parselmouth
    sig = np.asarray(sig, dtype=np.float64)
    out: dict = {}
    sound = parselmouth.Sound(sig, SAMPLE_RATE)
    for family in (lambda: _pitch(sound), lambda: _voice_quality(sound), lambda: _loudness(sound),
                   lambda: _spectral(sig.astype(np.float32)), lambda: _fluency(sig, words)):
        try:
            out.update(family())
        except Exception:
            logger.warning("vv suite: a vocal family was not read", exc_info=True)
    return out


# ── verbal ───────────────────────────────────────────────────────────────

_LISTS = {
    "pl": {
        "fillers": ["yyy", "eee", "yyym", "eem", "hmm", "mmm", "no więc"],
        "hedges": ["chyba", "myślę, że", "myślę że", "wydaje mi się", "trochę", "raczej", "być może", "jakby",
                   "w sumie", "generalnie", "tak jakby", "powiedzmy", "w pewnym sensie", "nie wiem"],
        "self_repairs": ["to znaczy", "a właściwie", "znaczy się", "czy raczej", "przepraszam, chodziło"],
        "tag_questions": [", prawda?", ", nie?", ", tak?", ", co nie?", ", no nie?"],
        "intensifiers": ["bardzo", "naprawdę", "totalnie", "absolutnie", "strasznie", "mega", "niesamowicie"],
        "politeness": ["proszę", "przepraszam", "jeśli można", "czy mógłbym", "czy mogłabym"],
    },
    "en": {
        "fillers": ["um", "uh", "er", "erm", "hmm", "you know", "like,"],
        "hedges": ["maybe", "i think", "kind of", "sort of", "perhaps", "probably", "a bit", "i guess",
                   "i feel like", "somewhat", "i'm not sure"],
        "self_repairs": ["i mean", "or rather", "sorry, i meant", "actually, no"],
        "tag_questions": [", right?", ", isn't it?", ", don't you think?", ", you know?", ", okay?"],
        "intensifiers": ["very", "really", "totally", "absolutely", "so much", "extremely", "incredibly"],
        "politeness": ["please", "sorry", "if i may", "would you mind", "excuse me"],
    },
}
_WORD = re.compile(r"[\wąćęłńóśźż'-]+", re.IGNORECASE)


def _count(text: str, phrases: list[str]) -> int:
    total = 0
    for phrase in phrases:
        if phrase[0].isalpha():
            total += len(re.findall(r"(?<![\wąćęłńóśźż])" + re.escape(phrase) + r"(?![\wąćęłńóśźż])", text))
        else:
            total += text.count(phrase)
    return total


def verbal(transcript: str, language: str = "pl") -> dict:
    """The verbal half from the words as transcribed."""
    text = (transcript or "").lower()
    words = _WORD.findall(text)
    if not words:
        return {"words": 0}
    lists = _LISTS.get(language, _LISTS["en"])
    sentences = [s for s in re.split(r"[.!?…]+", text) if s.strip()]
    repeats = sum(1 for a, b in pairwise(words) if a == b)
    cut = len(re.findall(r"\b\w+-(?=\s|$)", text))
    out: dict = {"words": len(words), "sentences": len(sentences),
                 "words_per_sentence": _r(len(words) / max(len(sentences), 1), 1),
                 "lexical_variety": _r(len(set(words)) / len(words), 3),
                 "repetitions": repeats, "cut_words": cut}
    for name, phrases in lists.items():
        out[name] = _count(text, phrases)
    out["self_repairs"] += cut
    for name in ("fillers", "hedges", "repetitions", "self_repairs", "tag_questions", "intensifiers", "politeness"):
        out[f"{name}_per_100"] = _r(out[name] * 100 / len(words), 1)
    return out


def measure(sig: np.ndarray, transcript: str = "", language: str = "pl") -> dict:
    """The whole suite of one utterance."""
    said = verbal(transcript, language)
    suite = {"version": VERSION, "vocal": vocal(sig, said.get("words", 0)), "verbal": said}
    if language == "pl":
        suite["verbal_rules"] = PL_VERBAL_RULES
    return suite


# ── a stored clip ────────────────────────────────────────────────────────


def _recording_pcm(ref: Any) -> np.ndarray | None:
    """A recording's whole audio, 16 kHz mono, or None."""
    import httpx

    from services.audio_metrics import decode_audio_to_pcm
    from services.audio_ref_resolver import resolve_playable_ref
    url = resolve_playable_ref(ref, expires_in=300)
    if not isinstance(url, str) or not url.startswith(("https://", "http://")):
        return None
    return decode_audio_to_pcm(httpx.get(url, timeout=60, follow_redirects=True).content)


def _window(sig: np.ndarray | None, snippet: dict) -> np.ndarray | None:
    if sig is None:
        return None
    start = int((snippet.get("start_offset_ms") or 0) * SAMPLE_RATE / 1000)
    length = int((snippet.get("duration_ms") or 0) * SAMPLE_RATE / 1000)
    return sig[start:start + length] if length > 0 else sig[start:]


def _clip_pcm(snippet: dict, cache: dict | None = None) -> np.ndarray | None:
    """The clip's own window of its recording, 16 kHz mono, or None. Clips
    of one recording share its download through ``cache``."""
    ref = snippet.get("audio_segment_path") or snippet.get("storage_path")
    if cache is None:
        return _window(_recording_pcm(ref), snippet)
    if ref not in cache:
        cache[ref] = _recording_pcm(ref)
    return _window(cache[ref], snippet)


def _kept(database: Any, snippet: dict, language: str) -> tuple[dict, dict | None]:
    raw = snippet.get("metrics")
    metrics: dict = raw if isinstance(raw, dict) else {}
    kept = metrics.get("vv")
    if not isinstance(kept, dict) or kept.get("version") != VERSION:
        return metrics, None
    if language == "pl" and kept.get("verbal_rules") != PL_VERBAL_RULES:
        from services.speaking_patterns import clip_words
        words = clip_words(snippet)
        if words:
            kept = {**kept, "verbal": verbal(words, language), "verbal_rules": PL_VERBAL_RULES}
            database.update_snippet_metrics_blob(str(snippet["id"]), {**metrics, "vv": kept})
    return metrics, kept


def for_clip(database: Any, snippet: dict, language: str = "pl", cache: dict | None = None) -> dict | None:
    """The clip's suite: the one kept in its metrics, else measured now and
    kept there. None when its audio cannot be read."""
    metrics, kept = _kept(database, snippet, language)
    if kept:
        return kept
    try:
        sig = _clip_pcm(snippet, cache)
    except Exception:
        logger.warning("vv suite: clip %s audio was not read", snippet.get("id"), exc_info=True)
        return None
    if sig is None or len(sig) < SAMPLE_RATE // 2:
        return None
    from services.speaking_patterns import clip_words
    suite = measure(sig, clip_words(snippet), language)
    database.update_snippet_metrics_blob(str(snippet["id"]), {**metrics, "vv": suite})
    return suite


def for_clips(database: Any, snippets: list[dict], language: str = "pl") -> dict[str, dict]:
    """Every clip's suite, one recording download shared by its clips."""
    cache: dict = {}
    out: dict[str, dict] = {}
    for snippet in snippets:
        suite = for_clip(database, snippet, language, cache)
        if suite:
            out[str(snippet["id"])] = suite
    return out


def store_signal(database: Any, snippets: list[dict], signal: np.ndarray,
                 language: str = "pl") -> dict[str, dict]:
    """Write each moment's VV suite from this recording's PCM, already
    decoded. The moment picker and the intervention match read that stored
    suite. A suite already on the clip is kept. Nothing is downloaded."""
    from services.speaking_patterns import clip_words

    out: dict[str, dict] = {}
    for snippet in snippets:
        metrics, kept = _kept(database, snippet, language)
        if kept:
            out[str(snippet["id"])] = kept
            continue
        window = _window(signal, snippet)
        if window is None or len(window) < SAMPLE_RATE // 2:
            continue
        suite = measure(window, clip_words(snippet), language)
        database.update_snippet_metrics_blob(str(snippet["id"]), {**metrics, "vv": suite})
        out[str(snippet["id"])] = suite
    return out
