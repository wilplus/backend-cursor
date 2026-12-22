"""A take + its sentence → what to sharpen, and the same take with ONE pattern fixed.

The fix covers three words: the word itself and its neighbours, so the sounds
run into each other the way they do in real speech. The rest is the person's
own recording. Both go through the vocoder together, once, so there is no join
to hear.
"""

from __future__ import annotations

import os
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from drill import blend, ear, sounds
from drill.ear import Ear, Pattern
from drill.reader import RATE as GUIDE_RATE
from drill.reader import Reader, Spoken, voice_for, with_kept
from drill.voice import HOP, RATE, Person, Voice

EDGE = 0.12  # seconds of air kept before the first and after the last word
MARGIN = 0.25  # seconds of guide around the new words, so they start and end naturally


class NotTheSentence(ValueError):
    """The recording does not sound like the chosen sentence."""


@dataclass(frozen=True)
class Clip:
    wave: np.ndarray
    words: list[dict]  # {"text", "start", "end", "syllables": [{"text", "start", "end", "target"}]}


@dataclass
class Take:
    text: str
    wave: np.ndarray  # RATE, mono
    heard: np.ndarray
    score: ear.Score
    found: list[Pattern]
    spans: list[tuple[float, float]]
    person: Person | None = None
    guide_voice: str = ""
    clips: dict[int, Clip] = field(default_factory=dict)


@dataclass(frozen=True)
class Window:
    """Where the new words start and end, in seconds: in the take, and in the guide."""

    first: int
    last: int
    take: tuple[float, float]
    guide: tuple[float, float]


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


def quietest(wave: np.ndarray, rate: int, start: float, end: float) -> float:
    """The quietest moment between two words, where a change is least heard."""
    n = int(0.012 * rate)
    a = max(0, int(start * rate))
    b = min(len(wave) - n, max(int(end * rate), a + 1))
    spots = np.arange(a, max(b, a + 1), max(1, int(0.002 * rate)))
    energy = [float(np.sum(wave[i : i + n] ** 2)) for i in spots]
    return float((spots[int(np.argmin(energy))] + n / 2) / rate)


def edges(wave: np.ndarray, rate: int, spans: list[tuple[float, float]], first: int, last: int) -> tuple[float, float]:
    if first == 0:
        start = max(0.0, spans[0][0] - EDGE)
    else:
        start = quietest(wave, rate, spans[first - 1][1] - 0.03, spans[first][0] + 0.03)
    if last == len(spans) - 1:
        end = min(len(wave) / rate, spans[last][1] + EDGE)
    else:
        end = quietest(wave, rate, spans[last][1] - 0.03, spans[last + 1][0] + 0.03)
    return start, max(end, start + 0.05)


def windows(words: list[int], count: int) -> list[tuple[int, int]]:
    """Each word with its neighbours; windows that touch become one."""
    out: list[tuple[int, int]] = []
    for w in sorted(words):
        first, last = max(0, w - 1), min(count - 1, w + 1)
        if out and first <= out[-1][1] + 1:
            out[-1] = (out[-1][0], last)
        else:
            out.append((first, last))
    return out


def cut_out(index: int, person: list[tuple[float, float]], text: str, targets: set[tuple[int, int]],
            times: list[tuple[float, float]] | None = None) -> dict:
    """One word for the page: its times and its syllables, with the target one marked."""
    word = text.split()[index]
    start, end = person[index]
    row = sounds.expected(text)[index]
    groups = sounds.syllables(row)
    pieces = sounds.spelled(word, len(groups))
    if len(pieces) != len(groups):
        groups = [list(range(len(row)))]
    parts = []
    for piece, group in zip(pieces, groups):
        a, b = (times[group[0]][0], times[group[-1]][1]) if times else (start, end)
        hit = any((index, i) in targets for i in group)
        parts.append({"text": piece, "start": round(a, 3), "end": round(b, 3), "target": hit})
    return {"text": word, "start": round(start, 3), "end": round(end, 3), "syllables": parts}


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
        return Take(text, wave, heard, score, ear.patterns(score, text), ear.spans(heard, text))

    def _person(self, take: Take) -> Person:
        if take.person is None or take.person.mel.device.type != self.voice.device.type:
            take.person = self.voice.person(take.wave)
            take.guide_voice = voice_for(take.wave, RATE)
        return take.person

    def as_said(self, take: Take) -> np.ndarray:
        """The person's own take through the same vocoder, so only the fix sounds different."""
        return self.voice.sound(self._person(take).mel)

    def _guide(self, take: Take, keep: list[Pattern], first: int, last: int) -> Spoken:
        """The guide at the person's own speed for these words."""
        words = with_kept(take.text, keep)
        said = self.reader.say(words, take.guide_voice)
        theirs = take.spans[last][1] - take.spans[first][0]
        ours = said.times[last][-1][1] - said.times[first][0][0]
        speed = float(np.clip(ours / max(theirs, 0.05), 0.75, 1.25))
        return said if abs(speed - 1) < 0.05 else self.reader.say(words, take.guide_voice, speed)

    def fix(self, take: Take, found: list[Pattern], which: int | None) -> Clip:
        """`which` = the one pattern to fix, the others stay as said. None = all of them.

        Only the words around a fix are made again. A whole new sentence sounds
        much less like the person (0.51 against 0.69 on the speaker check, three takes).
        """
        person = self._person(take)
        chosen = found if which is None else [found[which]]
        keep = [p for p in found if p not in chosen]
        mel, new = person.mel[0].cpu().numpy(), []
        # From the end to the start, so a change never moves the words still to come.
        for first, last in reversed(windows([p.word for p in chosen], len(take.spans))):
            said, place, lead, fresh = self._again(take, person, keep, first, last)
            mel = self._join(mel, fresh, place, lead)
            new.append((said, place))
        wave = self.voice.sound(mel[None])
        targets = {(p.word, p.sound) for p in chosen}
        return Clip(wave, self._words(take, new[::-1], targets, len(wave) / RATE))

    def _again(self, take: Take, person: Person, keep: list[Pattern], first: int, last: int):
        """These words once more, in the person's voice."""
        import librosa

        said = self._guide(take, keep, first, last)
        guide = librosa.resample(said.wave, orig_sr=GUIDE_RATE, target_sr=RATE)
        spans = [(w[0][0], w[-1][1]) for w in said.times]
        place = Window(first, last, edges(take.wave, RATE, take.spans, first, last),
                       edges(guide, RATE, spans, first, last))
        start = max(0, int((place.guide[0] - MARGIN) * RATE))
        end = min(len(guide), int((place.guide[1] + MARGIN) * RATE))
        lead = start / RATE
        fresh = self.voice.say(self._sung(guide, 0, take, spans, first, last)[start:end], person)
        # The voice follows the melody, but often a few semitones too low or too high. So once more on the result.
        wave = self._sung(self.voice.sound(fresh), lead, take, spans, first, last)
        return said, place, lead, self.voice.mel(wave)[0].cpu().numpy()

    @staticmethod
    def _sung(wave: np.ndarray, lead: float, take: Take, spans: list[tuple[float, float]], first: int, last: int):
        """With the melody the person used on these words."""
        pairs = [((spans[w][0] - lead, spans[w][1] - lead), take.spans[w]) for w in range(first, last + 1)]
        return blend.sing(wave, RATE, take.wave, pairs)

    @staticmethod
    def _join(old, new, place: Window, lead: float):
        """The new words in their place, made to sound like the words around them."""

        def frame(seconds: float) -> int:
            return int(round(seconds * RATE / HOP))

        a, b = frame(place.take[0]), frame(place.take[1])
        i, j = max(0, frame(place.guide[0] - lead)), frame(place.guide[1] - lead)
        return blend.join(old, blend.suit(new, old[:, a:b], old), a, b, i, j)

    @staticmethod
    def _words(take: Take, new: list[tuple[Spoken, Window]], targets: set[tuple[int, int]], total: float) -> list[dict]:
        """Times in the finished clip: new words from their guide, the others from the take."""
        spans = [(a, b) for a, b in take.spans]
        inside: dict[int, list[tuple[float, float]]] = {}
        shift = 0.0
        for said, place in new:
            move = place.take[0] + shift - place.guide[0]
            for w in range(place.first, place.last + 1):
                inside[w] = [(x + move, y + move) for x, y in said.times[w]]
                spans[w] = (inside[w][0][0], inside[w][-1][1])
            longer = (place.guide[1] - place.guide[0]) - (place.take[1] - place.take[0])
            shift += longer
            for w in range(place.last + 1, len(spans)):
                spans[w] = (min(total, spans[w][0] + longer), min(total, spans[w][1] + longer))
        return [cut_out(w, spans, take.text, targets, inside.get(w)) for w in range(len(spans))]

    def compare(self, first: Take, again: Take, p: Pattern) -> dict:
        """How close each try came to the target sound. Soft on purpose: the ear is not a judge."""
        then, now = (ear.closeness(t.score, t.text, p) for t in (first, again))
        return {"before": round(then, 2), "now": round(now, 2)}
