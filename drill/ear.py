"""What did the person say differently? Known sentence, open sound model, no list of any native language.

For every expected sound we ask how much better another sound (or silence)
explains the recording. Measured on 22 December 2026 with LEAST = 3:
  native speakers (LibriSpeech, 233 sentences)   flagged by mistake in 10% of sentences (6% at 4)
  Polish speakers (VoxPopuli, 59 sentences)      1.57 flags per 10 words, natives 0.12
  Chinese speakers marked by experts (speechocean762, 730 sentences, 61 adults)
      an expert marked the first word we pick 72% of the time; when a sentence
      has a clearly wrong sound, we point at one 88% of the time
  computer voices with 216 planted mistakes      39% found: subtle ones slip through
A limit per sound, taken from native speakers, was tried and was not better.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np

from drill import sounds

MODEL = "facebook/wav2vec2-lv-60-espeak-cv-ft"
REVISION = "ae45363bf3413b374fecd9dc8bc1df0e24c3b7f4"
RATE = 16000
STEP = 0.02  # seconds per frame of the sound model
MIDDLE = 12  # the layer used to lay two recordings on top of each other
LEAST = 3.0  # how much better the other sound must fit (log scale)
TOP = 3
UNSURE = -4.0  # above this, a sound of a word the person picked is worth a lesson
NOT_THE_SENTENCE = -0.75  # below this the person said something else
PAUSE = 0.3  # seconds between two words that are not run together
SOFT = 0.03  # seconds of the neighbour left at each end of a word, to fade in and out
NEVER = -1e18

Times = list[list[tuple[float, float]]]  # start and end, in seconds, of every sound of every word

# English accents differ here, so it is not a mistake.
_NEAR = [{"ɑː", "ʌ"}, {"ɑː", "a"}, {"æ", "a"}, {"l", "əl"}, {"ʌ", "a"}]
_NEAR_R = {
    "ɛɹ": {"ɛ", "æ", "eɪ", "ɚ", "ɪɹ", "ɹ"}, "ɪɹ": {"ɪ", "iː", "iə", "ɚ", "ɹ"}, "ɑːɹ": {"ɑː", "a", "æ", "ɹ"},
    "ɔːɹ": {"ɑː", "oʊ", "ʊɹ", "ɹ"}, "ʊɹ": {"ʊ", "uː", "ɔːɹ", "ɚ", "ɹ"},
    "ɚ": {"ɹ", "ʌ", "ʊɹ", "ɪɹ", "ɔːɹ"}, "əl": {"l", "oʊ", "ʌ", "ʊ"},
}
_NATIVES_DROP = {"t", "d", "h", "l", "ɹ"}  # but never right before the stressed vowel: "extinguisher", "behind"


@dataclass(frozen=True)
class Pattern:
    word: int
    sound: int  # which sound of the word
    want: str
    said: str | None  # None: the sound was left out
    gain: float

    def as_dict(self) -> dict:
        return asdict(self)


class Ear:
    def __init__(self, device: str) -> None:
        import json

        import torch
        from huggingface_hub import hf_hub_download
        from transformers import Wav2Vec2ForCTC

        self.device = device
        self.model = Wav2Vec2ForCTC.from_pretrained(MODEL, revision=REVISION).eval().to(torch.device(device))
        with open(hf_hub_download(MODEL, "vocab.json", revision=REVISION), encoding="utf-8") as f:
            vocab = json.load(f)
        silence = [vocab[t] for t in ("<pad>", "<s>", "</s>", "<unk>")]
        self.columns = [silence]
        for name in sounds.NAMES:
            self.columns.append(sorted({vocab[t] for t in sounds.SAME[name].split() if t in vocab}))

    def follow(self, guide: np.ndarray, times: Times, wave: np.ndarray) -> Times:
        """Where each sound of the guide is in the recording. Both 16 kHz, saying the same thing.

        The sounds the ear names are only short peaks in the middle of a sound, up
        to 0.18 s before a word really ends. Laying both recordings on top of each
        other finds the real ends.
        """
        import librosa

        ours, theirs = self._shape(guide), self._shape(wave)
        _, path = librosa.sequence.dtw(C=1 - ours @ theirs.T)
        here, there = path[::-1, 0] * STEP, path[::-1, 1] * STEP

        def place(t: float) -> float:
            return float(np.interp(t, here, there))

        return [[(place(a), place(b)) for a, b in word] for word in times]

    def _shape(self, wave: np.ndarray) -> np.ndarray:
        """What the middle of the model makes of every 20 ms: the sound, not the speaker."""
        import torch

        x = (wave - wave.mean()) / (wave.std() + 1e-7)
        with torch.inference_mode():
            batch = torch.from_numpy(x.astype(np.float32))[None].to(self.device)
            layers = self.model.wav2vec2(batch, output_hidden_states=True).hidden_states
        out = layers[MIDDLE][0].float().cpu().numpy()
        out = out - out.mean(0)
        return out / np.linalg.norm(out, axis=1, keepdims=True)

    def hear(self, wave: np.ndarray) -> np.ndarray:
        """log P(sound class) for every 20 ms of a 16 kHz mono recording."""
        import torch

        x = (wave - wave.mean()) / (wave.std() + 1e-7)
        with torch.inference_mode():
            batch = torch.from_numpy(x.astype(np.float32))[None].to(self.device)
            logits = self.model(batch).logits[0].float().cpu().numpy().astype(np.float64)
        logits -= np.logaddexp.reduce(logits, axis=1, keepdims=True)
        empty = np.full(len(logits), -30.0)
        heard = np.stack([np.logaddexp.reduce(logits[:, c], axis=1) if c else empty for c in self.columns], 1)
        return heard - np.logaddexp.reduce(heard, axis=1, keepdims=True)


def _states(seq: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """sound, silence, sound… and where silence may be skipped (not between two equal sounds)"""
    ext = np.zeros(2 * len(seq) + 1, int)
    ext[1::2] = seq
    skip = np.zeros(len(ext), bool)
    skip[3::2] = seq[1:] != seq[:-1]
    return ext, skip


def _forward(emit: np.ndarray, skip: np.ndarray) -> np.ndarray:
    a = np.full(emit.shape, NEVER)
    a[0, :2] = emit[0, :2]
    for t in range(1, len(emit)):
        v = a[t - 1].copy()
        v[1:] = np.logaddexp(v[1:], a[t - 1, :-1])
        v[2:] = np.logaddexp(v[2:], np.where(skip[2:], a[t - 1, :-2], NEVER))
        a[t] = v + emit[t]
    return a


def _backward(emit: np.ndarray, skip: np.ndarray) -> np.ndarray:
    b = np.full(emit.shape, NEVER)
    b[-1, -2:] = 0
    for t in range(len(emit) - 2, -1, -1):
        n = b[t + 1] + emit[t + 1]
        v = n.copy()
        v[:-1] = np.logaddexp(v[:-1], n[1:])
        v[:-2] = np.logaddexp(v[:-2], np.where(skip[2:], n[2:], NEVER))
        b[t] = v
    return b


def moments(heard: np.ndarray, rows: list[list[str]]) -> Times:
    """When the ear is sure of every sound of every word: the most likely way through the recording."""
    seq = np.array([sounds.NUMBER[s] for w in rows for s in w])
    ext, skip = _states(seq)
    emit = heard[:, ext]
    best = np.full(len(ext), NEVER)
    best[:2] = emit[0, :2]
    back = np.zeros((len(heard), len(ext)), int)
    for t in range(1, len(heard)):
        come = np.stack([best, np.r_[NEVER, best[:-1]], np.where(skip, np.r_[NEVER, NEVER, best[:-2]], NEVER)])
        back[t] = come.argmax(0)
        best = come.max(0) + emit[t]
    path = [len(ext) - 1 if best[-1] > best[-2] else len(ext) - 2]
    for t in range(len(heard) - 1, 0, -1):
        path.append(path[-1] - back[t, path[-1]])
    at = np.array(path[::-1])
    all_ = iter((float(np.argmax(at == s) * STEP), float((len(at) - np.argmax(at[::-1] == s)) * STEP)) for s in range(1, len(ext), 2))
    return [[next(all_) for _ in w] for w in rows]


def around(times: Times, rows: list[list[str]], word: int, end: float) -> tuple[float, float]:
    """The whole word, clean of its neighbours. `end`: how long the recording is.

    The ear is sure of a sound a little after it begins: about 0.03 s for a vowel, 0.06 s for the
    others. The cut leaves SOFT more on both sides, and the page fades that part in and out.
    Measured on 228 words of people who run their words together (borders marked by hand): the
    word before is clearly heard in 4% (47% with the same 0.12 s everywhere), the word after in
    7% (56%), and 1% of the words lose more than 15%.
    """

    def border(k: int) -> tuple[float, bool]:
        """Where word k begins, and if it is run together with the one before."""
        first = times[k][0][0]
        if not k or first - times[k - 1][-1][1] > PAUSE:
            return first - 0.09, False
        return first - (0.03 if rows[k][0] in sounds.VOWELS else 0.06), True

    # In fast speech two sounds can be closer than that: then the last one before the border has its say.
    start = border(word)[0] - SOFT
    if word:
        start = max(start, times[word - 1][-1][0])
    stop = times[word][-1][1] + 0.22
    if word + 1 < len(times) and border(word + 1)[1]:
        stop = min(stop, max(border(word + 1)[0], times[word][-1][0] + SOFT) + SOFT)
    return max(start, 0.0), min(stop, end)


def _without(seq: np.ndarray, emit: np.ndarray, a: np.ndarray, b: np.ndarray, first: int, last: int) -> float:
    """log P(recording) with the sounds first..last left out: every way jumps once from before them to after them."""
    quiet, after = 2 * first, 2 * last + 3
    if last == len(seq) - 1:
        return float(np.logaddexp(a[-1, quiet], a[-1, quiet - 1])) if first else NEVER
    come = a[:-1, quiet]
    if first and seq[first - 1] != seq[last + 1]:
        come = np.logaddexp(come, a[:-1, quiet - 1])
    ways = np.logaddexp.reduce(come + emit[1:, after] + b[1:, after])
    return float(ways if first else np.logaddexp(ways, emit[0, after] + b[0, after]))


def _swaps(heard: np.ndarray, seq: np.ndarray, emit: np.ndarray, a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """log P(recording) with sound i replaced by class k, for every i and k, in one pass each way."""
    n, top, frames = len(seq), 2 * len(seq), len(heard)
    ks, s = np.arange(1, heard.shape[1]), 2 * np.arange(n) + 1
    from_sound = (ks[None] != np.r_[-1, seq[:-1]][:, None]) & (np.arange(n) > 0)[:, None]
    to_sound = (ks[None] != np.r_[seq[1:], -1][:, None]) & (np.arange(n) < n - 1)[:, None]
    here = np.where((s == 1)[:, None], 0.0, NEVER) + heard[0, ks][None]
    total = np.full(here.shape, NEVER)
    for t in range(1, frames):
        ahead = emit[t] + b[t]
        jump = np.where(s + 2 <= top, ahead[np.minimum(s + 2, top)], NEVER)[:, None]
        out = np.logaddexp(ahead[s + 1][:, None], np.where(to_sound, jump, NEVER))
        total = np.logaddexp(total, here + out)
        come = np.where(s > 1, a[t - 1, np.maximum(s - 2, 0)], NEVER)[:, None]
        enter = np.logaddexp(a[t - 1, s - 1][:, None], np.where(from_sound, come, NEVER))
        here = np.logaddexp(here, enter) + heard[t, ks][None]
    return np.logaddexp(total, np.where((s == top - 1)[:, None], here, NEVER))


@dataclass(frozen=True)
class Score:
    """gain[i, k]: how much better class k+1 fits than sound i; drop[i]: the same for leaving it out"""

    gain: np.ndarray
    drop: np.ndarray
    fit: float  # per frame
    gone: np.ndarray  # gone[w]: how much better it fits that word w was never said


def score(heard: np.ndarray, rows: list[list[str]]) -> Score:
    """`rows`: the sounds of every word, from `sounds.expected`."""
    seq = np.array([sounds.NUMBER[s] for w in rows for s in w])
    ext, skip = _states(seq)
    emit = heard[:, ext]
    a, b = _forward(emit, skip), _backward(emit, skip)
    base = float(np.logaddexp(a[-1, -1], a[-1, -2]))
    drop = np.array([_without(seq, emit, a, b, i, i) for i in range(len(seq))])
    ends = np.cumsum([len(w) for w in rows])
    gone = np.array([_without(seq, emit, a, b, end - len(w), end - 1) for w, end in zip(rows, ends)])
    return Score(_swaps(heard, seq, emit, a, b) - base, drop - base, base / len(heard), gone - base)


def _counts(want: str, said: str | None, word: str, last: bool, strong: bool = False) -> bool:
    """Would a listener care? Left out: what native speakers do themselves. `strong`: the stressed vowel comes next."""
    if said is None:
        return not (last or (want in _NATIVES_DROP and not strong) or word in sounds.SMALL)
    return said != want and {want, said} not in _NEAR and said not in _NEAR_R.get(want, set())


def _skip(letter: str, want: str, word: str, k: int) -> bool:
    """The weak vowel, the vowels of small words and the e of "extinguisher" have no single right sound."""
    small = word in sounds.SMALL or len(word) == 1
    first_e = k == 0 and want == "ɪ" and word.startswith("e")
    return first_e or letter in sounds.WEAK or (want in sounds.VOWELS and small)


def _best(s: Score, i: int, want: str, word: str, last: bool, strong: bool, squeezed: bool) -> tuple[float, str | None] | None:
    options: list[tuple[float, str | None]] = [] if squeezed else [(float(s.drop[i]), None)]
    options += [(float(s.gain[i, k]), name) for k, name in enumerate(sounds.NAMES) if sounds.mixed_up(want, name)]
    options = [o for o in options if _counts(want, o[1], word, last, strong)]
    return max(options, key=lambda o: o[0]) if options else None


def _said(s: Score, words: int) -> int:
    """How many words the person got to before the recording ended.

    Only words missing at the end count. In the middle, a "missing" word is mostly one said
    badly, and leaving those out hid one in ten of the mistakes that experts marked.
    """
    while words and s.gone[words - 1] > 0:
        words -= 1
    return words


def _candidates(s: Score, text: str) -> list[Pattern]:
    """For every sound that counts: what it sounded most like instead, and how much better that fits. Clearest first."""
    found, i = [], 0
    names, said = sounds.guessed(text), _said(s, len(text.split()))
    for w, (word, said_as) in enumerate(zip(text.lower().split(), sounds.letters(text))):
        row = sounds.units(said_as)
        silent = sounds.glides(word, [str(want) for _, want in row])
        for k, (mark, want) in enumerate(row):
            here = i
            i += 1
            if w in names or w >= said:
                continue  # nobody corrects a name, or a word that was not said
            if want is None or k in silent or _skip(mark.lstrip(sounds.STRESS)[:2].rstrip("ɹl") or mark, want, word, k):
                continue
            strong = k + 1 < len(row) and "ˈ" in row[k + 1][0]
            # Between two consonants everybody drops one: the k of "asked", the f of "fifth" before its th.
            squeezed = 0 < k < len(row) - 1 and not {row[k - 1][1], want, row[k + 1][1]} & sounds.VOWELS
            best = _best(s, here, want, word, k == len(row) - 1, strong, squeezed)
            if best:
                found.append(Pattern(w, k, want, best[1], round(best[0], 2)))
    return sorted(found, key=lambda p: -p.gain)


def _apart(found: list[Pattern], top: int) -> list[Pattern]:
    """One slip often shows on both neighbours, so two sounds next to each other count once."""
    kept: list[Pattern] = []
    for p in found:
        if len(kept) < top and all(p.word != q.word or abs(p.sound - q.sound) > 1 for q in kept):
            kept.append(p)
    return kept


def patterns(s: Score, text: str, least: float = LEAST, top: int = TOP) -> list[Pattern]:
    """The strongest differences. The word with the clearest one comes first, and its sounds in the order they are said."""
    kept = _apart([p for p in _candidates(s, text) if p.gain > least], top)
    order = list(dict.fromkeys(p.word for p in kept))
    return sorted(kept, key=lambda p: (order.index(p.word), p.sound))


def weakest(s: Score, text: str, word: int) -> list[Pattern]:
    """The person wants to practise this word: its least clear sounds, also when nothing was wrong."""
    mine = [p for p in _candidates(s, text) if p.word == word]
    unsure = [p for p in mine if p.gain > UNSURE] or mine[:1]
    return sorted(_apart(unsure, 2), key=lambda p: p.sound)


def closeness(s: Score, rows: list[list[str]], p: Pattern) -> float:
    """0 = still the old sound, 1 = clearly the target sound."""
    i = sum(len(w) for w in rows[: p.word]) + p.sound
    against = [float(s.gain[i, k]) for k, name in enumerate(sounds.NAMES) if _counts(p.want, name, "", False)]
    worst = max(against + [float(s.drop[i])])
    return float(1 / (1 + np.exp(np.clip(worst / 2, -20, 20))))
