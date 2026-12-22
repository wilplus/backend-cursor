"""One sound at a time, the way a teacher does it: the word, the piece three times, the word again.

"extinguisher … gui, gui, gui … extinGuisher". The piece is cut out of real
words: the voice cannot read made-up spellings like "thur" or "gwih".
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from drill import sounds

SLOW = (2.0, 1.7, 1.4)  # the piece starts slow and comes closer to normal speed
HOLD = 1.5  # in the last word, the sound itself is held this much longer
LEAST = 0.32  # seconds; a shorter piece cannot be heard well
LOUDER = 1.5  # the sound to learn stands out
GAP, PAUSE = 0.3, 0.55  # seconds of silence between pieces, and around them
LEADS = (0.02, 0.045, 0.07)  # seconds taken before the piece: a "g" starts with a short silence
EARLY = 0.01  # seconds cut off its end, so the next sound is not heard

Span = tuple[float, float]


@dataclass(frozen=True)
class Lesson:
    wave: np.ndarray
    marks: list[dict]  # {"start", "end", "piece": bool}: what is playing, for the page


def piece(row: list[str], k: int) -> tuple[int, int]:
    """Which sounds to practise around sound k (first, last): the smallest part a person can say.

    "gui" for the g of extinguisher, "ext" for its t, "elf" for the f of shelf.
    """
    vowels = [i for i, s in enumerate(row) if s in sounds.VOWELS]
    before = [i for i in vowels if i < k]
    after = [i for i in vowels if i > k]
    if k in vowels:
        first = k - 1 if k and k - 1 not in vowels else k
        closed = k + 1 < len(row) and k + 1 not in vowels and (k + 2 == len(row) or k + 2 not in vowels)
        return first, k + 1 if closed else k
    if before and (not after or {row[k - 1], *row[k + 1 : after[0]]} & sounds.HARD):
        return before[-1], k  # the end of a word, or among other consonants: come from the vowel before
    if after:
        return (k if before else 0), after[0]
    return 0, len(row) - 1


def stretch(wave: np.ndarray, rate: int, parts: list[tuple[float, float, float]]) -> np.ndarray:
    """The same sound with some parts (start, end, times longer) held longer, at the same pitch."""
    import parselmouth
    from parselmouth.praat import call

    sound = parselmouth.Sound(wave.astype(np.float64), rate)
    work = call(sound, "To Manipulation", 0.01, 60, 420)
    tier = call("Create DurationTier", "length", 0, sound.duration)
    for a, b, longer in parts:
        for t, value in ((a - 0.001, 1.0), (a, longer), (b, longer), (b + 0.001, 1.0)):
            if 0 <= t <= sound.duration:
                call(tier, "Add point", float(t), float(value))
    call([work, tier], "Replace duration tier")
    return call(work, "Get resynthesis (overlap-add)").values[0].astype(np.float32)


def _soft(wave: np.ndarray, rate: int, end: float = 0.03) -> np.ndarray:
    """No click at either end."""
    a, b = min(int(0.008 * rate), len(wave) // 2), min(int(end * rate), len(wave) // 2)
    out = wave.copy()
    out[:a] *= np.linspace(0, 1, a)
    out[len(out) - b :] *= np.linspace(1, 0, b)
    return out


def _stand_out(wave: np.ndarray, rate: int, span: Span) -> np.ndarray:
    """The sound to learn a little louder than its neighbours, with soft edges."""
    t = np.arange(len(wave)) / rate
    a, b = span
    return (wave * np.interp(t, [a - 0.02, a + 0.01, b - 0.01, b + 0.02], [1, LOUDER, LOUDER, 1])).astype(np.float32)


def cut(wave: np.ndarray, rate: int, times: list[Span], sound: int, lead: float) -> np.ndarray:
    """The piece out of a recording. `times`: its sounds there; `sound`: which of them is the one to learn."""
    a, b = max(0.0, times[0][0] - lead), max(times[-1][1] - EARLY, times[0][0] + 0.05)
    return _stand_out(wave, rate, times[sound])[int(a * rate) : int(b * rate)]


def lesson(wave: np.ndarray, rate: int, times: list[Span], k: int, part: np.ndarray) -> Lesson:
    """`wave`: the word said well, with the start and end of its sounds. `k`: the sound to learn. `part`: the piece."""
    start, end = max(0.0, times[0][0] - 0.06), min(len(wave) / rate, times[-1][1] + 0.12)
    word = wave[int(start * rate) : int(end * rate)]
    here = (times[k][0] - start, times[k][1] - start)
    long = len(part) / rate
    slow = [_soft(stretch(part, rate, [(0, long, max(s, LEAST / long))]), rate, 0.06) for s in SLOW]
    strong = stretch(_stand_out(word, rate, here), rate, [(*here, HOLD)])
    out: list[np.ndarray] = []
    marks: list[dict] = []
    at = 0.0
    for wave_, is_piece, silence in (
        (_soft(word, rate), False, PAUSE), (slow[0], True, GAP), (slow[1], True, GAP), (slow[2], True, PAUSE),
        (_soft(strong, rate), False, 0.0),
    ):
        marks.append({"start": round(at, 3), "end": round(at + len(wave_) / rate, 3), "piece": is_piece})
        out += [wave_, np.zeros(int(silence * rate), np.float32)]
        at += len(wave_) / rate + int(silence * rate) / rate
    whole = np.concatenate(out)
    return Lesson((whole * min(1.0, 0.95 / (np.abs(whole).max() + 1e-9))).astype(np.float32), marks)
