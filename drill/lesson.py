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


Step = tuple[float, int, int]  # from this second on, the sounds from … to … have been said

EAGER = 0.045  # seconds: the ear is sure of a sound this long after it starts


@dataclass(frozen=True)
class Piece:
    wave: np.ndarray
    start: float  # where in the word it was cut out
    first: int
    last: int


@dataclass(frozen=True)
class Lesson:
    wave: np.ndarray
    steps: list[Step]  # what is being said when, so the page can follow


def steps(times: list[Span], first: int, last: int, start: float, at: float) -> list[Step]:
    """For a clip that plays from second `at` on and was cut out at second `start` of the recording that `times` is about."""
    return [(round(at + max(0.0, times[k][0] - EAGER - start), 3), first, k) for k in range(first, last + 1)]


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


def cuts(word: np.ndarray, rate: int, times: list[Span], first: int, last: int) -> list[Piece]:
    """Sounds first to last out of the word, with a little more or less in front. `times`: every sound of the word."""
    end = len(word) / rate if last + 1 == len(times) else max(times[last][1] - EARLY, times[first][0] + 0.05)
    starts = [max(0.0, times[first][0] - lead) for lead in (LEADS if first else (FIRST,))]
    return [Piece(_soft(word[int(start * rate) : int(end * rate)], rate), start, first, last) for start in starts]


def lesson(word: np.ndarray, rate: int, times: list[Span], part: Piece | None) -> Lesson:
    """The word as it was said, `part` three times, the same word again. Without a clear part: the word three times."""
    whole = Piece(word, 0.0, 0, len(times) - 1)
    order = [whole] * 3 if part is None else [whole, part, part, part, whole]
    out: list[np.ndarray] = []
    follow: list[Step] = []
    at = 0
    for k, one in enumerate(order):
        follow += steps(times, one.first, one.last, one.start, at / rate)
        pause = 0.0 if k + 1 == len(order) else GAP if one is part and order[k + 1] is part else PAUSE
        quiet = np.zeros(int(pause * rate), np.float32)
        out += [one.wave, quiet]
        at += len(one.wave) + len(quiet)
    return Lesson(np.concatenate(out).astype(np.float32), follow)
