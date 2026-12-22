"""One sound at a time, the way a teacher does it: the word, the piece three times, the word again.

"extinguisher … gui, gui, gui … extinGuisher". The piece is cut out of that same
word: the voice cannot read made-up spellings like "thur" or "gwih". Nothing
is made louder, slower or longer: the founder heard every such change as a jump.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from drill import sounds

GAP, PAUSE = 0.3, 0.55  # seconds of silence between pieces, and around them
LEADS = (0.045, 0.07, 0.1)  # seconds taken before a piece from the middle of a word: a "g" starts with a short silence
FIRST = 0.12  # and before one that starts the word
EARLY = 0.01  # seconds cut off its end, so the next sound is not heard

Span = tuple[float, float]


@dataclass(frozen=True)
class Lesson:
    wave: np.ndarray
    marks: list[dict]  # {"start", "end", "piece": bool}: what is playing, for the page
    last: int  # the last sound of the piece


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


def _soft(wave: np.ndarray, rate: int) -> np.ndarray:
    """No click at either end."""
    a, b = min(int(0.008 * rate), len(wave) // 2), min(int(0.03 * rate), len(wave) // 2)
    out = wave.copy()
    out[:a] *= np.linspace(0, 1, a)
    out[len(out) - b :] *= np.linspace(1, 0, b)
    return out


def cuts(word: np.ndarray, rate: int, times: list[Span], first: int, last: int) -> list[np.ndarray]:
    """Sounds first to last out of the word, with a little more or less in front. `times`: every sound of the word."""
    end = len(word) / rate if last + 1 == len(times) else max(times[last][1] - EARLY, times[first][0] + 0.05)
    starts = [max(0.0, times[first][0] - lead) for lead in (LEADS if first else (FIRST,))]
    return [_soft(word[int(start * rate) : int(end * rate)], rate) for start in starts]


def lesson(word: np.ndarray, rate: int, part: np.ndarray | None, last: int) -> Lesson:
    """The word as it was said, `part` three times, the same word again. Without a clear part: the word three times."""
    order = [(word, False), (word, False), (word, False)] if part is None else [(word, False), *[(part, True)] * 3, (word, False)]
    out: list[np.ndarray] = []
    marks: list[dict] = []
    at = 0
    for k, (sound, is_piece) in enumerate(order):
        marks.append({"start": round(at / rate, 3), "end": round((at + len(sound)) / rate, 3), "piece": is_piece})
        pause = 0.0 if k + 1 == len(order) else GAP if is_piece and order[k + 1][1] else PAUSE
        quiet = np.zeros(int(pause * rate), np.float32)
        out += [sound, quiet]
        at += len(sound) + len(quiet)
    return Lesson(np.concatenate(out).astype(np.float32), marks, last)
