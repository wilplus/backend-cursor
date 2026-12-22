"""Makes the new words sit in the person's recording without a jump.

The new words take over what the person did there: the melody, the loudness,
the tone of the microphone and the noise of the room. Only the sound that was
wrong is different.
"""

from __future__ import annotations

import numpy as np

STEP = 0.01  # seconds between two pitch points
LOW, HIGH = 60, 420  # Hz, the pitch of a voice
REACH = 7  # semitones around the person's middle pitch; further away is a measuring error
SOFT = 5  # frames of cross-fade on each side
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


def sing(wave: np.ndarray, rate: int, like: np.ndarray, pairs: list[tuple[Span, Span]]) -> np.ndarray:
    """The same words with the melody of `like`. Pairs: each word's place here, and there."""
    import parselmouth
    from parselmouth.praat import call

    times, tones = melody(like, rate)
    if not len(tones):
        return wave
    here = [t for ours, _ in pairs for t in ours]
    there = [t for _, theirs in pairs for t in theirs]
    sound = parselmouth.Sound(wave.astype(np.float64), rate)
    work = call(sound, "To Manipulation", STEP, LOW, HIGH)
    tier = call("Create PitchTier", "melody", 0, sound.duration)
    for t in np.arange(STEP, sound.duration, STEP):
        tone = np.interp(np.interp(t, here, there), times, tones)
        call(tier, "Add point", float(t), float(2 ** (tone / 12)))
    call([work, tier], "Replace pitch tier")
    return call(work, "Get resynthesis (overlap-add)").values[0].astype(np.float32)


def _power(mel: np.ndarray) -> np.ndarray:
    return np.logaddexp.reduce(mel, axis=0)


def _match(new: np.ndarray, own: np.ndarray) -> np.ndarray:
    """The loudness and the tone of `own`, measured on the louder half of each."""

    def loud(mel: np.ndarray) -> np.ndarray:
        power = _power(mel)
        return mel[:, power >= np.quantile(power, 0.5)].mean(1)

    gap = loud(own) - loud(new)
    level = gap.mean()
    around = np.ones(13)
    tone = np.convolve(gap - level, around, "same") / np.convolve(np.ones(len(gap)), around, "same")
    return new + level + np.clip(tone, -TONE, TONE)[:, None]


def suit(new: np.ndarray, own: np.ndarray, whole: np.ndarray) -> np.ndarray:
    """The new words' sound picture with the loudness, tone and room of the person's own words.

    `own` = the words they replace, `whole` = the full take. Pictures are log-mel, (bands, frames).
    """
    new = _match(new, own)
    # The room: the quietest moments of the take, laid under the new words.
    power = _power(whole)
    quiet = np.flatnonzero(power <= np.quantile(power, 0.05))
    room = whole[:, np.random.default_rng(0).choice(quiet, new.shape[1])]
    return _match(0.5 * np.logaddexp(2 * new, 2 * room), own)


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
