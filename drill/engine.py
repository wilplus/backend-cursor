"""A take + its sentence → what to sharpen, and the same take with ONE sound changed.

The person's own recording stays. Only the wrong sound is cut out and replaced
by the right one, made in their voice. Clip 1 (unchanged) and clip 2 (one sound
changed) go through the same vocoder, so that sound is all that differs. If the
ear does not hear the new sound, the whole word is replaced instead.
"""

from __future__ import annotations

import os
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from drill import blend, ear, sounds
from drill.ear import Ear, Pattern, Times
from drill.reader import RATE as GUIDE_RATE
from drill.reader import Reader, Spoken, voice_for, with_kept
from drill.voice import HOP, RATE, Person, Voice

MARGIN = 0.25  # seconds of guide around the new words, so they start and end naturally
AROUND = 0.06  # seconds taken along on each side of a new sound: it colours its neighbours
HEARD = 0.5  # the ear must find the new sound at least this close
TRIES = 2  # times the voice may say it; the best one stays


class NotTheSentence(ValueError):
    """The recording does not sound like the chosen sentence."""


@dataclass(frozen=True)
class Clip:
    wave: np.ndarray
    words: list[dict]  # {"text", "start", "end", "syllables": [{"text", "start", "end", "target"}]}


@dataclass(frozen=True)
class Change:
    """Frames i..j of a new sound picture, in place of frames a..b of the take."""

    mel: np.ndarray
    a: int
    b: int
    i: int
    j: int


@dataclass
class Take:
    text: str
    wave: np.ndarray  # RATE, mono
    heard: np.ndarray
    score: ear.Score
    found: list[Pattern]
    person: Person | None = None
    guide_voice: str = ""
    times: Times = field(default_factory=list)
    changes: dict[Pattern, Change] = field(default_factory=dict)
    made: dict[tuple, Clip] = field(default_factory=dict)


def pick_device() -> str:
    import torch

    wanted = os.getenv("DRILL_DEVICE")
    if wanted:
        return wanted
    if torch.cuda.is_available():
        return "cuda"
    return "mps" if torch.backends.mps.is_available() else "cpu"


def level(wave: np.ndarray, rate: int) -> np.ndarray:
    """Cut the silence at both ends and bring every recording to the same loudness."""
    import librosa

    wave = wave - wave.mean()
    _, (a, b) = librosa.effects.trim(wave, top_db=35)
    air = int(0.15 * rate)
    wave = wave[max(0, a - air) : b + air]
    loud = np.sqrt(np.mean(wave**2)) + 1e-9
    return (wave * min(0.08 / loud, 0.95 / (np.abs(wave).max() + 1e-9))).astype(np.float32)


def frame(seconds: float) -> int:
    return int(round(seconds * RATE / HOP))


def moved(times: Times, changes: list[Change]) -> Times:
    """The times of the take, in a clip where some sounds became longer or shorter."""

    def move(t: float) -> float:
        out = t
        for c in changes:
            a, b, new = c.a * HOP / RATE, c.b * HOP / RATE, (c.j - c.i) * HOP / RATE
            out += min(max((t - a) / max(b - a, 1e-6), 0.0), 1.0) * (new - (b - a))
        return out

    return [[(move(a), move(b)) for a, b in word] for word in times]


def cut_out(index: int, times: Times, text: str, targets: set[tuple[int, int]]) -> dict:
    """One word for the page: its times and its syllables, with the target one marked."""
    word, row, mine = text.split()[index], sounds.expected(text)[index], times[index]
    groups = sounds.syllables(row)
    pieces = sounds.spelled(word, len(groups))
    if len(pieces) != len(groups):
        groups = [list(range(len(row)))]
    parts = [
        {"text": piece, "target": any((index, i) in targets for i in group)} for piece, group in zip(pieces, groups)
    ]
    return {"text": word, "start": round(mine[0][0], 3), "end": round(mine[-1][1], 3), "syllables": parts}


def _pairs(ours: dict[int, list[tuple[float, float]]], theirs: Times) -> list:
    return [pair for w in ours for pair in zip(ours[w], theirs[w])]


def _to(wave: np.ndarray, rate: int, wanted: int) -> np.ndarray:
    import librosa

    return librosa.resample(wave, orig_sr=rate, target_sr=wanted)


class Engine:
    def __init__(self, device: str | None = None) -> None:
        self.device = device or pick_device()
        self.reader = Reader()
        try:
            self._load()
            self.warm()
        except (RuntimeError, NotImplementedError, TypeError):
            if self.device == "cpu":
                raise
            self._use_processor()
            self.warm()

    def _use_processor(self) -> None:
        print(f"[drill] {self.device} cannot run every step here; using the processor", flush=True)
        self.device = "cpu"
        self._load()

    def do(self, job: Callable[[Engine], Any]) -> Any:
        """Run one job. If the graphics chip fails, do it again on the processor: slower, but it works."""
        try:
            return job(self)
        except (RuntimeError, NotImplementedError, TypeError):
            if self.device == "cpu":
                raise
            traceback.print_exc()
            self._use_processor()
            return job(self)

    def _load(self) -> None:
        self.ear = Ear(self.device)
        self.voice = Voice(self.device)

    def warm(self) -> None:
        """One full run on a made-up voice, so the first person does not wait. The ear checks the result."""
        import librosa

        text = "This is a test of the whole machine before anyone speaks"  # as long as a real sentence
        guide = self.reader.say(with_kept(text, []), "af_heart")
        wave = librosa.resample(guide.wave, orig_sr=GUIDE_RATE, target_sr=RATE)
        try:
            clip = self.fix(self.listen(wave, RATE, text), [Pattern(3, 0, "t", "d", 9.0)], 0)
            self.listen(clip.wave, RATE, text)
        except NotTheSentence as exc:
            # Some chips finish without an error and return noise.
            raise RuntimeError(f"{self.device} did not make a clear clip") from exc

    def listen(self, wave: np.ndarray, rate: int, sentence: str) -> Take:
        import librosa

        text = sounds.tidy(sentence)
        sounds.letters(text)  # an unknown word stops here, before any work
        wave = level(librosa.resample(wave.astype(np.float32), orig_sr=rate, target_sr=RATE), RATE)
        heard = self.ear.hear(librosa.resample(wave, orig_sr=RATE, target_sr=ear.RATE))
        if len(heard) < 1.2 * sum(len(w) for w in sounds.expected(text)):
            raise NotTheSentence("too short")
        score = ear.score(heard, text)
        if score.fit < ear.NOT_THE_SENTENCE:
            raise NotTheSentence("something else")
        return Take(text, wave, heard, score, ear.patterns(score, text))

    def _person(self, take: Take) -> Person:
        if take.person is None or take.person.mel.device.type != self.voice.device.type:
            take.person = self.voice.person(take.wave)
            take.guide_voice = voice_for(take.wave, RATE)
            said = self.reader.say(with_kept(take.text, take.found), take.guide_voice)
            take.times = self.ear.follow(_to(said.wave, GUIDE_RATE, ear.RATE), said.times, _to(take.wave, RATE, ear.RATE))
        return take.person

    def as_said(self, take: Take) -> Clip:
        """Clip 1: the person's own take, nothing changed, through the same vocoder as clip 2."""
        return self._clip(take, [], take.found)

    def fix(self, take: Take, found: list[Pattern], which: int | None) -> Clip:
        """Clip 2: the same take with one sound changed. `which` = None changes all of them."""
        chosen = found if which is None else [found[which]]
        return self._clip(take, [self._change(take, found, p) for p in chosen], chosen)

    def _clip(self, take: Take, changes: list[Change], marked: list[Pattern]) -> Clip:
        key = tuple(sorted((c.a, c.b, id(c.mel)) for c in changes))
        if key in take.made:
            return take.made[key]
        mel = self._person(take).mel[0].cpu().numpy()
        # From the end to the start, so a change never moves the sounds still to come.
        edge = mel.shape[1]
        for c in sorted(changes, key=lambda c: -c.a):
            over = max(0, c.b - edge)
            mel, edge = blend.join(mel, c.mel, c.a, c.b - over, c.i, c.j - over), c.a
        times = moved(take.times, changes)
        targets = {(p.word, p.sound) for p in marked}
        words = [cut_out(w, times, take.text, targets) for w in range(len(times))]
        take.made[key] = Clip(self.voice.sound(mel[None]), words)
        return take.made[key]

    def _change(self, take: Take, found: list[Pattern], p: Pattern) -> Change:
        """Only the sound, if the ear then hears the right one; else the whole word."""
        if p not in take.changes:
            best = -1.0
            for seed in range(TRIES):
                for change in self._ways(take, [q for q in found if q != p], p, seed):
                    heard = self._heard(take, change, p)
                    if heard > best:
                        best, take.changes[p] = heard, change
                    if best >= HEARD:
                        return change
        return take.changes[p]

    def _heard(self, take: Take, change: Change, p: Pattern) -> float:
        wave = self._clip(take, [change], [p]).wave
        return ear.closeness(ear.score(self.ear.hear(_to(wave, RATE, ear.RATE)), take.text), take.text, p)

    def _ways(self, take: Take, keep: list[Pattern], p: Pattern, seed: int) -> tuple[Change, Change]:
        """The word and its neighbours once more, in the person's voice and with their melody.

        Said together, so the new sound fits between its neighbours. Then only the
        sound (first way) or the word (second way) is used.
        """
        person = self._person(take)
        first, last = max(0, p.word - 1), min(len(take.times) - 1, p.word + 1)
        said = self._guide(take, keep, first, last)
        guide = _to(said.wave, GUIDE_RATE, RATE)
        lead = max(0.0, said.times[first][0][0] - MARGIN)
        guide = guide[int(lead * RATE) : int((said.times[last][-1][1] + MARGIN) * RATE)]
        near = range(first, last + 1)
        ours = {w: [(a - lead, b - lead) for a, b in said.times[w]] for w in near}
        spans = [(ours[w][0][0], ours[w][-1][1]) for w in near]
        lengths = [take.times[w][-1][1] - take.times[w][0][0] for w in near]
        # The new sound needs its room: the word may become longer than theirs, never squeezed.
        lengths[p.word - first] = max(lengths[p.word - first], spans[p.word - first][1] - spans[p.word - first][0])
        edges = blend.pace(spans, lengths, len(guide) / RATE)
        guide = blend.sing(guide, RATE, take.wave, _pairs(ours, take.times), edges)
        ours = {w: [(float(np.interp(a, *edges)), float(np.interp(b, *edges))) for a, b in ours[w]] for w in near}
        # The voice follows the melody, but often a few semitones too low or too high. So once more on the result.
        wave = blend.sing(self.voice.sound(self.voice.say(guide, person, seed)), RATE, take.wave, _pairs(ours, take.times))
        whole = person.mel[0].cpu().numpy()
        theirs, new = take.times[p.word], ours[p.word]
        own = whole[:, frame(theirs[0][0]) : frame(theirs[-1][1])]
        mel = blend.suit(self.voice.mel(wave)[0].cpu().numpy(), slice(frame(new[0][0]), frame(new[-1][1])), own, whole)

        def change(k: int, n: int) -> Change:
            return Change(mel, max(0, frame(theirs[k][0] - AROUND)), min(whole.shape[1], frame(theirs[n][1] + AROUND)),
                          max(0, frame(new[k][0] - AROUND)), min(mel.shape[1], frame(new[n][1] + AROUND)))

        return change(p.sound, p.sound), change(0, len(new) - 1)

    def _guide(self, take: Take, keep: list[Pattern], first: int, last: int) -> Spoken:
        """The guide at the person's own speed for these words."""
        words = with_kept(take.text, keep)
        said = self.reader.say(words, take.guide_voice)
        theirs = take.times[last][-1][1] - take.times[first][0][0]
        ours = said.times[last][-1][1] - said.times[first][0][0]
        speed = float(np.clip(ours / max(theirs, 0.05), 0.75, 1.25))
        return said if abs(speed - 1) < 0.05 else self.reader.say(words, take.guide_voice, speed)

    def compare(self, first: Take, again: Take, p: Pattern) -> dict:
        """How close each try came to the target sound. Soft on purpose: the ear is not a judge."""
        then, now = (ear.closeness(t.score, t.text, p) for t in (first, again))
        return {"before": round(then, 2), "now": round(now, 2)}
