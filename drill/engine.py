"""A take + its sentence → what to sharpen, and for each sound a small lesson in the person's own voice.

The person first reads a short text, so the voice model knows how they sound.
Their own take is always played as it was recorded. Everything said well is
made from their voice, and the ear checks it before anyone hears it.
"""

from __future__ import annotations

import os
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

import numpy as np

from drill import ear, sounds
from drill.ear import Ear, Pattern
from drill.lesson import LEADS, Lesson, Span, cut, lesson, piece
from drill.reader import RATE as GUIDE_RATE
from drill.reader import Reader
from drill.voice import RATE, Voice

HEARD = 0.5  # the ear must find the sound to learn at least this close
CLEAR = 0.3  # a piece is short and hard to judge; below this, the whole word is played slowly instead
TRIES, COPIES = 2, 2  # rounds the voice gets, and times it says a word in each round; the best one stays
CHIPS = {"mps": "the graphics chip (GPU)", "cuda": "the graphics card (GPU)", "cpu": "the processor (no GPU)"}
WHOLE = -1  # the whole sentence, where otherwise a word is named
Key = int | tuple[int, int]  # a word, or a word from one of its sounds on


class CannotSay(ValueError):
    """The voice did not get this sound right. Better no lesson than a wrong one."""


class NotTheSentence(ValueError):
    """The recording does not sound like the chosen sentence."""


@dataclass
class Take:
    text: str
    rows: list[list[str]]  # the sounds of every word
    wave: np.ndarray  # RATE, mono
    score: ear.Score
    found: list[Pattern]
    said: dict[Key, np.ndarray] = field(default_factory=dict)  # said well in the person's voice
    sure: dict[Key, float] = field(default_factory=dict)  # and how clearly the ear heard the sounds to learn there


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


def _to(wave: np.ndarray, rate: int, wanted: int) -> np.ndarray:
    import librosa

    return librosa.resample(wave.astype(np.float32), orig_sr=rate, target_sr=wanted)


def shown(text: str, rows: list[list[str]], p: Pattern) -> dict:
    """The word for the page: its letters in parts, with the piece to practise and the sound itself marked."""
    word, row = text.split()[p.word], rows[p.word]
    spans = sounds.written(word, row)
    first, last = piece(row, p.sound)
    a, b = spans[first][0], spans[last][1]
    c, d = spans[p.sound]
    cuts = sorted({0, a, b, c, d, len(word)})
    parts = [
        {"text": word[i:j], "piece": a <= i and j <= b, "target": c <= i and j <= d} for i, j in zip(cuts, cuts[1:])
    ]
    # Only a clear mistake is called one. A word the person picked may be right.
    wrong = {"said": sounds.plain(p.said)} if p.gain > ear.LEAST else {}
    return {"word": word, "parts": parts, "want": sounds.plain(p.want), **wrong}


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
        print(f"[drill] ready, running on {CHIPS.get(self.device, self.device)}", flush=True)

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
        # Apple's chip does not like two jobs at once, and the ear must listen while the voice is busy.
        self.ear = Ear("cpu" if self.device == "mps" else self.device)
        self.voice = Voice(self.device)

    def warm(self) -> None:
        """One full run on a made-up voice, so the first person does not wait. The ear checks the result."""
        text = "This is a test of the whole machine before anyone speaks"
        guide = self.reader.say([sounds.units(w) for w in sounds.letters(text)])
        try:
            take = self.listen(guide.wave, GUIDE_RATE, text)
            self.say(take, self.person(guide.wave, GUIDE_RATE), [7])
            self.listen(take.said[7], RATE, "machine")
        except NotTheSentence as exc:
            # Some chips finish without an error and return noise.
            raise RuntimeError(f"{self.device} did not make a clear clip") from exc

    def person(self, wave: np.ndarray, rate: int) -> Any:
        """How this person sounds. About ten seconds of any clear speech."""
        return self.voice.person(level(_to(wave, rate, RATE), RATE))

    def listen(self, wave: np.ndarray, rate: int, sentence: str, rows: list[list[str]] | None = None) -> Take:
        text = sounds.tidy(sentence)
        rows = rows or sounds.expected(text)  # an unknown word stops here, before any work
        wave = level(_to(wave, rate, RATE), RATE)
        heard = self.ear.hear(_to(wave, RATE, ear.RATE))
        if len(heard) < 1.2 * sum(len(w) for w in rows):
            raise NotTheSentence("too short")
        score = ear.score(heard, rows)
        if score.fit < ear.NOT_THE_SENTENCE:
            raise NotTheSentence("something else")
        return Take(text, rows, wave, score, ear.patterns(score, text) if len(rows) > 1 else [])

    def say(self, take: Take, person: Any, which: list[Key]) -> None:
        """These words (or WHOLE, or the rest of a word), said well in the person's voice. Said again if the ear is not sure."""
        for seed in range(TRIES):
            todo = [w for w in dict.fromkeys(which) if take.sure.get(w, -1.0) < HEARD]
            if not todo:
                return
            todo = [w for w in todo for _ in range(1 if w == WHOLE else COPIES)]
            for w, wave in zip(todo, self.voice.say([self._text(take, w) for w in todo], person, seed)):
                self._keep(take, w, wave)

    @staticmethod
    def _text(take: Take, key: Key) -> str:
        if key == WHOLE:
            return take.text
        word, first = (key, 0) if isinstance(key, int) else key
        text = take.text.split()[word].lower()
        return text[sounds.written(text, take.rows[word])[first][0] :]

    def _keep(self, take: Take, key: Key, wave: np.ndarray) -> None:
        """Keep it when it is clearer than the last one. The weakest of the sounds to learn counts."""
        if key == WHOLE:
            rows, learn = take.rows, take.found
        else:
            word, first = (key, 0) if isinstance(key, int) else key
            rows = [take.rows[word][first:]]
            learn = [replace(p, word=0, sound=p.sound - first) for p in take.found if p.word == word and p.sound >= first]
        heard = self._heard(wave, rows, learn)
        if heard > take.sure.get(key, -1.0):
            take.sure[key], take.said[key] = heard, level(wave, RATE)

    def _heard(self, wave: np.ndarray, rows: list[list[str]], learn: list[Pattern]) -> float:
        heard = self.ear.hear(_to(np.pad(wave, RATE // 10), RATE, ear.RATE))
        if len(heard) < 1.2 * sum(len(w) for w in rows):
            return 0.0
        score = ear.score(heard, rows)
        return min([ear.closeness(score, rows, p) for p in learn], default=1.0) if score.fit > ear.NOT_THE_SENTENCE else 0.0

    def learn(self, take: Take, person: Any, p: Pattern) -> Lesson:
        """The word, the piece three times, the word again."""
        first, last = piece(take.rows[p.word], p.sound)
        # In the middle of a word a "g" has no clean start. So "extinguisher" is also said from there on: "guisher".
        rest = [(p.word, first)] if first and take.rows[p.word][first] in sounds.HARD else []
        self.say(take, person, [p.word, *rest])
        if take.sure[p.word] < HEARD:  # some words fail alone and are right in the sentence: "fifth"
            self.say(take, person, [WHOLE])
            word = self._times(take.said[WHOLE], take, list(range(len(take.rows))))[p.word]
            self._keep(take, p.word, take.said[WHOLE][int(max(0, word[0][0] - 0.05) * RATE) : int((word[-1][1] + 0.05) * RATE)])
        if take.sure[p.word] < HEARD:
            raise CannotSay(take.text.split()[p.word])
        times = self._times(take.said[p.word], take, [p.word])[0]
        options = [(take.said[p.word], times[first : last + 1])]
        for key in rest:
            options.append((take.said[key], self._times(take.said[key], take, [p.word], first)[0][: last + 1 - first]))
        row, mine = [take.rows[p.word][first : last + 1]], replace(p, word=0, sound=p.sound - first)
        parts = [cut(wave, RATE, spans, mine.sound, lead) for wave, spans in options for lead in LEADS]
        clear = [self._heard(x, row, [mine]) for x in parts]
        part = parts[int(np.argmax(clear))] if max(clear) >= CLEAR else cut(take.said[p.word], RATE, times, p.sound, LEADS[0])
        return lesson(take.said[p.word], RATE, times, p.sound, part)

    def place(self, take: Take, p: Pattern) -> Span:
        """Where the person said this word in their own take."""
        word = self._times(take.wave, take, list(range(len(take.rows))))[p.word]
        return max(0.0, word[0][0] - 0.06), word[-1][1] + 0.1

    def _times(self, wave: np.ndarray, take: Take, words: list[int], first: int = 0) -> ear.Times:
        """Start and end of every sound of these words in the recording. `first`: only from this sound on."""
        units = [sounds.units(w) for w in sounds.letters(take.text)]
        guide = self.reader.say([units[w][first:] for w in words])
        return self.ear.follow(_to(guide.wave, GUIDE_RATE, ear.RATE), guide.times, _to(wave, RATE, ear.RATE))

    def again(self, take: Take, wave: np.ndarray, rate: int, p: Pattern) -> tuple[np.ndarray, dict]:
        """The person says only the word. Soft on purpose: the ear is not a judge."""
        rows = [take.rows[p.word]]
        tried = self.listen(wave, rate, take.text.split()[p.word], rows)
        before = ear.closeness(take.score, take.rows, p)
        now = ear.closeness(tried.score, rows, replace(p, word=0))
        return tried.wave, {"before": round(before, 2), "now": round(now, 2)}
