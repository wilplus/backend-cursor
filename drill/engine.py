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
from drill.ear import Ear, Pattern, Step, steps
from drill.reader import RATE as GUIDE_RATE
from drill.reader import Reader
from drill.voice import RATE, Voice

HEARD = 0.5  # the ear must find the sound to learn at least this close
LIVELY, AROUND, MOST = 1.5, 0.4, 36.0  # dB a word may differ from the voice around it, how far that reaches (seconds), the biggest repair
LOUD, PEAK = -19.5, 0.7  # dB: how loud every clip sounds; and from which peak on it is rounded off
TRIES, COPIES = 2, 2  # rounds the voice gets, and times it says a word in each round; the best one stays
CHIPS = {"mps": "the graphics chip (GPU)", "cuda": "the graphics card (GPU)", "cpu": "the processor (no GPU)"}
WHOLE = -1  # the whole sentence, where otherwise a word is named
LONG = 12  # words; a longer text takes minutes to say, so nothing may wait for it


class CannotSay(ValueError):
    """The voice did not get this sound right. Better no lesson than a wrong one."""


class NotTheSentence(ValueError):
    """The recording does not sound like the chosen sentence."""


@dataclass(frozen=True)
class Lesson:
    wave: np.ndarray
    steps: list[Step]


@dataclass
class Take:
    text: str
    rows: list[list[str]]  # the sounds of every word
    wave: np.ndarray  # RATE, mono
    score: ear.Score
    found: list[Pattern]
    times: ear.Times = field(default_factory=list)  # when each sound of `wave` is heard
    typed: str = ""  # with its commas and full stops, so the voice can pause
    said: dict[int, np.ndarray] = field(default_factory=dict)  # said well in the person's voice
    sure: dict[int, float] = field(default_factory=dict)  # and how clearly the ear heard the sounds to learn there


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


def even(wave: np.ndarray, rate: int, times: ear.Times) -> np.ndarray:
    """The same sentence with every word about as loud as the others, the first ones too.

    People, and the voice, start a sentence 4 dB louder than they go on, and a microphone that
    sets its own volume can make it 30. The volume follows that slowly and leaves each word its
    small emphasis. It is steady inside a word and glides between words: a volume that moves
    within a word is what makes a voice sound processed, and like someone else.
    """
    db = _loudness(_as_heard(wave, rate), 480)
    # Close around the word: the edge of a loud neighbour would hide how quiet it is.
    spans = [(max(0, int(w[0][0] * 100) - 2), int(w[-1][1] * 100) + 4) for w in times]
    words = np.array([np.percentile(db[min(a, len(db) - 1) : max(b, a + 1)], 80) for a, b in spans])
    there = np.flatnonzero(words >= np.percentile(db, 8) + 6)  # nothing to hear in the others: they were left out
    if len(there) < 2:
        return wave
    loud = words[there]
    start, end = np.array([(times[w][0][0], times[w][-1][1]) for w in there]).T
    middle = (start + end) / 2
    near = np.exp(-0.5 * ((middle[:, None] - middle) / AROUND) ** 2)
    drift = near @ loud / near.sum(axis=1)
    gains = np.clip(np.median(loud) + np.clip(loud - drift, -LIVELY, LIVELY) - loud, -MOST, MOST)
    edge = 0.1 * (end - start)
    at = np.column_stack([start + edge, end - edge]).ravel() * 100
    wave = wave * _curve(at, np.repeat(gains, 2), len(wave), rate // 100)
    return (wave * min(1.0, 0.95 / (np.abs(wave).max() + 1e-9))).astype(np.float32)


def matched(wave: np.ndarray) -> np.ndarray:
    """The same clip, as loud as every other one. All that anyone hears goes through here.

    The volume follows how loud the voice sounds (weighted as in broadcasting, ITU BS.1770), not
    the highest peak: one mouse click made the person's whole recording 6 to 15 dB quieter than
    the clip next to it. A peak that does not fit is rounded off on its own.
    """
    db = _loudness(_as_heard(wave, RATE), 480)
    top = np.percentile(db, 95)
    voice = np.minimum(db[db > top - 15], top)  # not the pauses, and no click counts for more than the voice
    if top < -80:
        return wave
    out = wave * 10 ** ((LOUD - 10 * np.log10(np.mean(10 ** (voice / 10)))) / 20)
    over = np.maximum(np.abs(out) - PEAK, 0) / (1 - PEAK)
    return np.where(over > 0, np.sign(out) * (PEAK + (1 - PEAK) * np.tanh(over)), out).astype(np.float32)


def _as_heard(wave: np.ndarray, rate: int) -> np.ndarray:
    """At 48000, which the published filters are for: what the ear hears less of is quieter here too."""
    from scipy.signal import lfilter

    heard = _to(wave, rate, 48000).astype(np.float64)
    heard = lfilter([1.53512485958697, -2.69169618940638, 1.19839281085285], [1, -1.69065929318241, 0.73248077421585], heard)
    return lfilter([1, -2, 1], [1, -1.99004745483398, 0.99007225036621], heard)


def _loudness(wave: np.ndarray, step: int) -> np.ndarray:
    """dB, for every step of the recording."""
    return 10 * np.log10(np.convolve(wave.astype(np.float64) ** 2, np.ones(5 * step) / (5 * step), "same")[::step] + 1e-10)


def _faded(wave: np.ndarray) -> np.ndarray:
    """A word cut out of a sentence, without the edges of its neighbours."""
    n = min(int(0.05 * RATE), len(wave) // 2)
    out, rise = wave.copy(), 0.5 - 0.5 * np.cos(np.pi * np.arange(n) / max(n, 1))
    out[:n] *= rise
    out[len(out) - n :] *= rise[::-1]
    return out


def _curve(at: np.ndarray, gains: np.ndarray, length: int, step: int) -> np.ndarray:
    """A volume that glides from one point to the next."""
    return 10 ** (np.interp(np.arange(length) / step, at, gains) / 20)


def _to(wave: np.ndarray, rate: int, wanted: int) -> np.ndarray:
    import librosa

    return librosa.resample(wave.astype(np.float32), orig_sr=rate, target_sr=wanted)


def shown(text: str, rows: list[list[str]], p: Pattern) -> dict:
    """The word for the page: its letters and its pronunciation, each with the sounds it stands for."""
    word, row = text.split()[p.word], rows[p.word]
    spans = sounds.written(word, row)
    edges = sorted({0, len(word), *(x for span in spans for x in span)})
    letters: list[dict] = []
    for a, b in zip(edges, edges[1:]):
        here = [k for k, (c, d) in enumerate(spans) if c <= a and b <= d]
        # A silent letter goes with the one before it.
        letters.append({"text": word[a:b], "sounds": here or (letters[-1]["sounds"] if letters else [0]), "target": p.sound in here})
    ipa = sounds.ipa(word.lower(), sounds.units(sounds.letters(text)[p.word]))
    # Only a clear mistake is called one. A word the person picked may be right.
    wrong = {"said": sounds.plain(p.said)} if p.gain > ear.LEAST else {}
    return {"word": word, "letters": letters, "ipa": ipa, "want": sounds.plain(p.want), **wrong}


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
        guide = self.reader.say(["".join(u[0] for u in sounds.units(w)) for w in sounds.letters(text)])
        try:
            take = self.listen(guide, GUIDE_RATE, text)
            self.say(take, self.person(guide, GUIDE_RATE), [7])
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
        return Take(text, rows, wave, score, ear.patterns(score, text) if len(rows) > 1 else [], ear.moments(heard, rows), sounds.typed(sentence))

    def say(self, take: Take, person: Any, which: list[int]) -> None:
        """These words (or WHOLE), said well in the person's voice. Said again if the ear is not sure."""
        for seed in range(TRIES):
            todo = [w for w in dict.fromkeys(which) if take.sure.get(w, -1.0) < HEARD]
            if not todo:
                return
            todo = [w for w in todo for _ in range(1 if w == WHOLE else COPIES)]
            texts = [take.typed or take.text if w == WHOLE else take.text.split()[w].lower() for w in todo]
            for w, wave in zip(todo, self.voice.say(texts, person, seed)):
                self._keep(take, w, wave)

    def _keep(self, take: Take, w: int, wave: np.ndarray) -> None:
        """Keep it when it is clearer than the last one. The weakest of the sounds to learn counts."""
        rows, learn = take.rows, take.found
        if w != WHOLE:
            rows, learn = [take.rows[w]], [replace(p, word=0) for p in take.found if p.word == w]
        heard = self._heard(wave, rows, learn)
        if heard > take.sure.get(w, -1.0):
            take.sure[w], take.said[w] = heard, level(wave, RATE)

    def _heard(self, wave: np.ndarray, rows: list[list[str]], learn: list[Pattern]) -> float:
        heard = self.ear.hear(_to(np.pad(wave, RATE // 10), RATE, ear.RATE))
        if len(heard) < 1.2 * sum(len(w) for w in rows):
            return 0.0
        score = ear.score(heard, rows)
        return min([ear.closeness(score, rows, p) for p in learn], default=1.0) if score.fit > ear.NOT_THE_SENTENCE else 0.0

    def learn(self, take: Take, person: Any, p: Pattern) -> Lesson:
        """The word said right, once, just as the voice said it: nothing cut out, repeated, louder or longer."""
        self.say(take, person, [p.word])
        if take.sure[p.word] < HEARD:  # some words fail alone and are right in the sentence: "fifth"
            self._from_sentence(take, person, p.word)
        if take.sure[p.word] < HEARD:
            raise CannotSay(take.text.split()[p.word])
        said = take.said[p.word]
        return Lesson(said, steps(self.when(said, [take.rows[p.word]])[0]))

    def _from_sentence(self, take: Take, person: Any, word: int) -> None:
        """The word cut out of the whole sentence, or in a long text out of the few words around it."""
        if len(take.rows) <= LONG:
            self.say(take, person, [WHOLE])
            first, last, said = 0, len(take.rows), [take.said[WHOLE]]
        else:
            first, last = max(0, word - 3), min(len(take.rows), word + 4)
            text = " ".join(take.text.split()[first:last])
            said = [level(w, RATE) for w in self.voice.say([text] * COPIES, person)]
        rows = take.rows[first:last]
        for wave in said:
            start, end = ear.around(self.when(wave, rows), rows, word - first, len(wave) / RATE)
            self._keep(take, word, _faded(wave[int(start * RATE) : int(end * RATE)]))

    def when(self, wave: np.ndarray, rows: list[list[str]]) -> ear.Times:
        """When each sound of a RATE recording is heard."""
        return ear.moments(self.ear.hear(_to(wave, RATE, ear.RATE)), rows)

    @staticmethod
    def words(times: ear.Times) -> list[Step]:
        """For a whole sentence: from which second on each word is being said."""
        return steps([(w[0][0], w[-1][1]) for w in times])

    @staticmethod
    def mine(take: Take, wave: np.ndarray, p: Pattern) -> Lesson:
        """The whole word out of `wave`, the person's own take."""
        start, end = ear.around(take.times, take.rows, p.word, len(wave) / RATE)
        return Lesson(_faded(wave[int(start * RATE) : int(end * RATE)]), steps(take.times[p.word], start))

    def again(self, take: Take, wave: np.ndarray, rate: int, p: Pattern) -> tuple[Take, dict]:
        """The person says only the word. Soft on purpose: the ear is not a judge."""
        rows = [take.rows[p.word]]
        tried = self.listen(wave, rate, take.text.split()[p.word], rows)
        before = ear.closeness(take.score, take.rows, p)
        now = ear.closeness(tried.score, rows, replace(p, word=0))
        return tried, {"before": round(before, 2), "now": round(now, 2), "steps": steps(tried.times[0])}
