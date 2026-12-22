"""Makes the new words sit in the person's recording without a jump.

The new words take over what the person did there: the melody, the loudness,
the tone of the microphone and the noise of the room. Only the sound that was
wrong is different.
"""

from __future__ import annotations

import numpy as np

STEP = 0.01  # seconds between two pitch points
LOW, HIGH = 60, 420  # Hz, the pitch of a voice
STRETCH = (0.6, 1.7)  # how much a word may be shortened or lengthened
REACH = 7  # semitones around the person's middle pitch; further away is a measuring error
SOFT = 3  # frames of cross-fade on each side
TONE = 0.8  # the most the tone of a band may change (natural log, about 7 dB)

Span = tuple[float, float]


def melody(wave: np.ndarray, rate: int) -> tuple[np.ndarray, np.ndarray]:
    """Times and semitones, without holes: silent parts are bridged."""
    import parselmouth

    pitch = parselmouth.Sound(wave.astype(np.float64), rate).to_pitch_ac(STEP, LOW, pitch_ceiling=HIGH)
    hertz, times = pitch.selected_array["frequency"], pitch.xs()
    if not (hertz > 0).any():
        return times, np.zeros(0)
    tones = 12 * np.log2(np.where(hertz > 0, hertz, 1))
    good = hertz > 0
    good &= np.abs(tones - np.median(tones[good])) < REACH
    return times, np.interp(times, times[good], tones[good])


def pace(ours: list[Span], lengths: list[float], end: float) -> tuple[np.ndarray, np.ndarray]:
    """Old and new time of every word edge, so that each word gets the wanted length."""
    old, new = [0.0], [0.0]
    for (a, b), length in zip(ours, lengths):
        new.append(new[-1] + a - old[-1])
        new.append(new[-1] + (b - a) * float(np.clip(length / max(b - a, 0.02), *STRETCH)))
        old += [a, b]
    return np.array([*old, end]), np.array([*new, new[-1] + end - old[-1]])


def sing(wave: np.ndarray, rate: int, like: np.ndarray, pairs: list[tuple[Span, Span]],
         edges: tuple[np.ndarray, np.ndarray] | None = None) -> np.ndarray:
    """The same words with the melody of `like`, and with their length when `edges` (from `pace`) are given.

    Pairs: each sound's place here, and there.
    """
    import parselmouth
    from parselmouth.praat import call

    times, tones = melody(like, rate)
    sound = parselmouth.Sound(wave.astype(np.float64), rate)
    work = call(sound, "To Manipulation", STEP, LOW, HIGH)
    if len(tones):
        here = [t for ours, _ in pairs for t in ours]
        there = [t for _, theirs in pairs for t in theirs]
        tier = call("Create PitchTier", "melody", 0, sound.duration)
        for t in np.arange(STEP, sound.duration, STEP):
            tone = np.interp(np.interp(t, here, there), times, tones)
            call(tier, "Add point", float(t), float(2 ** (tone / 12)))
        call([work, tier], "Replace pitch tier")
    if edges is not None:
        tier = call("Create DurationTier", "length", 0, sound.duration)
        for a, b, c, d in zip(edges[0], edges[0][1:], edges[1], edges[1][1:]):
            if b - a > 0.002:
                call(tier, "Add point", float(a + 0.0005), float((d - c) / (b - a)))
                call(tier, "Add point", float(b - 0.0005), float((d - c) / (b - a)))
        call([work, tier], "Replace duration tier")
    return call(work, "Get resynthesis (overlap-add)").values[0].astype(np.float32)


def _power(mel: np.ndarray) -> np.ndarray:
    return np.logaddexp.reduce(mel, axis=0)


def _match(new: np.ndarray, words: slice, own: np.ndarray) -> np.ndarray:
    """The loudness and the tone of `own`, measured on the louder half of each."""

    def loud(mel: np.ndarray) -> np.ndarray:
        power = _power(mel)
        return mel[:, power >= np.quantile(power, 0.5)].mean(1)

    gap = loud(own) - loud(new[:, words])
    level = gap.mean()
    around = np.ones(13)
    tone = np.convolve(gap - level, around, "same") / np.convolve(np.ones(len(gap)), around, "same")
    return new + level + np.clip(tone, -TONE, TONE)[:, None]


def suit(new: np.ndarray, words: slice, own: np.ndarray, whole: np.ndarray) -> np.ndarray:
    """The new words' sound picture with the loudness, tone and room of the person's own words.

    `words` = where the words are in `new`, `own` = the same words in the take, `whole` = the full
    take. Pictures are log-mel, (bands, frames).
    """
    new = _match(new, words, own)
    # The room: the quietest moments of the take, laid under the new words.
    power = _power(whole)
    quiet = np.flatnonzero(power <= np.quantile(power, 0.05))
    room = whole[:, np.random.default_rng(0).choice(quiet, new.shape[1])]
    return _match(0.5 * np.logaddexp(2 * new, 2 * room), words, own)


def join(old: np.ndarray, new: np.ndarray, a: int, b: int, i: int, j: int) -> np.ndarray:
    """Frames i..j of `new` in place of frames a..b of `old`, with a soft change on both sides."""

    def fade(n: int) -> np.ndarray:
        return np.linspace(0, 1, n + 2)[1:-1]

    before, middle, after = old[:, :a].copy(), new[:, i:j], old[:, b:].copy()
    n = min(SOFT, a, i)
    if n:
        before[:, -n:] = before[:, -n:] * (1 - fade(n)) + new[:, i - n : i] * fade(n)
    n = min(SOFT, after.shape[1], new.shape[1] - j)
    if n > 0:
        after[:, :n] = after[:, :n] * fade(n) + new[:, j : j + n] * (1 - fade(n))
    return np.concatenate([before, middle, after], 1).astype(np.float32)
