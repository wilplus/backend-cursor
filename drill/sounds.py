"""The sounds of English: one dictionary for listening and for speaking.

The dictionary is misaki, the one the Kokoro reader speaks from. If the ear
and the mouth used two dictionaries, the app would "correct" words that were
said right (espeak expects "faced" to end in d; it ends in t).
"""

from __future__ import annotations

import functools
import re

# Tokens of the sound model that a listener hears as the same sound share one
# class, so tiny drifts never count as a mistake.
SAME = {
    "p": "p pʰ ph pʲ", "b": "b bʲ bʰ", "t": "t ɾ ʔ tʰ th t̪ tʲ t[ ʈ t^", "d": "d d̪ dʲ d[ d^ ɖ dʰ",
    "k": "k kʰ kh kʲ q c", "ɡ": "ɡ ɡʲ ɡʰ ɟ", "f": "f fʲ", "v": "v vʲ", "θ": "θ", "ð": "ð",
    "s": "s s̪ sʲ s.", "z": "z", "ʃ": "ʃ ɕ ʂ", "ʒ": "ʒ ʑ ʐ", "tʃ": "tʃ tɕ tʃʰ tɕh ts.", "dʒ": "dʒ dʑ",
    "ts": "ts tsʲ tsh ts.h", "h": "h x χ ħ ç", "m": "m mʲ", "n": "n nʲ ɲ n̩ ɳ", "ŋ": "ŋ",
    "l": "l ɫ ɭ ʎ lː l̩", "əl": "əl", "ɹ": "ɹ r ʁ ɾʲ ɻ ɽ rʲ r̝", "w": "w ʋ", "j": "j ʝ", "β": "β ɸ",
    "iː": "iː i", "ɪ": "ɪ ᵻ", "ɨ": "ɨ y yː ʏ", "eɪ": "eɪ e eː ei", "ɛ": "ɛ ɛː e̞", "æ": "æ æː",
    "a": "a aː ä", "ɑː": "ɑː ɑ ɔː ɔ ɒ", "ʌ": "ʌ ə ɐ ɜ", "ɚ": "ɚ ɜː", "oʊ": "oʊ o oː əʊ o̞ ou",
    "uː": "uː u ʉ ɯ", "ʊ": "ʊ", "aɪ": "aɪ ai", "aʊ": "aʊ au", "ɔɪ": "ɔɪ oɪ", "ɑːɹ": "ɑːɹ",
    "ɔːɹ": "ɔːɹ oːɹ", "ɛɹ": "ɛɹ", "ɪɹ": "ɪɹ", "ʊɹ": "ʊɹ", "iə": "iə", "aɪɚ": "aɪɚ", "aɪə": "aɪə",
}
NAMES = list(SAME)
NUMBER = {name: i + 1 for i, name in enumerate(NAMES)}  # 0 is silence

# Kokoro's letters → our classes, and back.
FROM_LETTERS = {
    "A": "eɪ", "I": "aɪ", "W": "aʊ", "O": "oʊ", "Y": "ɔɪ", "i": "iː", "u": "uː", "ᵻ": "ɪ", "ɑ": "ɑː",
    "ɔ": "ɑː", "ə": "ʌ", "ᵊ": "ʌ", "ɐ": "ʌ", "ɜ": "ɚ", "ʧ": "tʃ", "ʤ": "dʒ", "T": "t", "ɾ": "t",
}
PAIRS = {"ɜɹ": "ɚ", "əɹ": "ɚ", "ᵊl": "əl", "ɑɹ": "ɑːɹ", "ɔɹ": "ɔːɹ", "ɛɹ": "ɛɹ", "ɪɹ": "ɪɹ", "ʊɹ": "ʊɹ"}
TO_LETTERS = {
    "eɪ": "A", "aɪ": "I", "aʊ": "W", "oʊ": "O", "ɔɪ": "Y", "iː": "i", "uː": "u", "ɑː": "ɑ", "tʃ": "ʧ",
    "dʒ": "ʤ", "ɚ": "ɜɹ", "əl": "ᵊl", "ɑːɹ": "ɑɹ", "ɔːɹ": "ɔɹ", "aɪɚ": "Iəɹ", "aɪə": "Iə", "a": "ɑ",
    "β": "v", "ɨ": "ɪ",
}
STRESS = "ˈˌ"
VOWELS = set("iː ɪ ɨ eɪ ɛ æ a ɑː ʌ ɚ oʊ uː ʊ aɪ aʊ ɔɪ əl ɑːɹ ɔːɹ ɛɹ ɪɹ ʊɹ iə aɪɚ aɪə".split())
WEAK = set("əᵊᵻɐ")
HARD = set("p b t d k ɡ f v θ ð s z ʃ ʒ tʃ dʒ ts".split())  # the consonants people drop when several meet

# Small words have many correct vowels in real speech, so only their consonants count.
SMALL = set(
    "a an the and or of to for from at in on as is it its he him his her she we you your i are was were "
    "be been has have had can could would should do does did but that than them they their there with "
    "will us our my me so if".split()
)

Unit = tuple[str, str | None]  # (Kokoro's letters, our class; None when the sound is left out)


class UnknownWord(ValueError):
    """Not a word at all."""


@functools.lru_cache(maxsize=1)
def _dictionary():
    from misaki import en

    return en.G2P(trf=False, british=False, fallback=None)


def tidy(text: str) -> str:
    words = re.sub(r"[^A-Za-z' ]", " ", text.replace("’", "'")).split()
    return " ".join("I" if w.lower() == "i" else w for w in words)


@functools.lru_cache(maxsize=1)
def _guesser():
    """Reads a word the dictionary does not know from its letters. It comes with the dictionary."""
    from misaki import espeak

    return espeak.EspeakFallback(british=False)


def typed(text: str) -> str:
    """The same words as `tidy`, with the commas and full stops the person wrote."""
    text = re.sub(r"[^A-Za-z',.!? ]", " ", text.replace("’", "'"))
    return re.sub(r"\s+([,.!?])", r"\1", " ".join(text.split())).lstrip(",.!? ").rstrip(", ")


def _bare(text: str) -> str:
    return re.sub(r"[^a-z']", "", text.lower())


def letters(text: str) -> tuple[str, ...]:
    """Kokoro's letters for every word of a tidy sentence."""
    return tuple(said for said, _ in _looked_up(text))


def guessed(text: str) -> set[int]:
    """The words the dictionary does not know, mostly names. The person knows better how to say them."""
    return {k for k, (_, guess) in enumerate(_looked_up(text)) if guess}


@functools.lru_cache(maxsize=512)
def _looked_up(text: str) -> tuple[tuple[str, bool], ...]:
    """Every word in Kokoro's letters, and if that is only a guess."""
    _, tokens = _dictionary()(text)
    out, k = [], 0
    for word in text.split():
        have, said, guess = "", "", False
        while k < len(tokens) and len(have) < len(_bare(word)):
            token = tokens[k]
            k += 1
            have += _bare(token.text)
            letters_ = token.phonemes
            if letters_ is None:
                try:
                    letters_, guess = _guesser()(token)[0] or "", True
                except Exception as exc:  # it is a program of its own; without it, only known words work
                    raise UnknownWord(word) from exc
            said += letters_ if re.search(r"\w|'", token.text) else ""
        if have != _bare(word) or not units(said):
            raise UnknownWord(word)
        out.append((said, guess))
    return tuple(out)


def units(word: str) -> list[Unit]:
    """One word in Kokoro's letters → its sounds, with stress marks kept in front."""
    out: list[Unit] = []
    mark, i = "", 0
    while i < len(word):
        two, one = word[i : i + 2], word[i]
        if one in STRESS:
            mark += one
            i += 1
            continue
        if two in PAIRS:
            out.append((mark + two, PAIRS[two]))
            i += 2
        else:
            i += 1
            sound = FROM_LETTERS.get(one, one)
            if sound not in NUMBER:
                continue
            out.append((mark + one, sound))
        mark = ""
    return out


def expected(text: str) -> list[list[str]]:
    """The class of every sound of every word."""
    return [[str(sound) for _, sound in units(word)] for word in letters(text)]


# How each sound is usually written. "x" is two sounds at once.
SPELLED = {
    "p": "p pp", "b": "b bb", "t": "t tt ed", "d": "d dd ed", "k": "k c ck ch cc q x", "ɡ": "g gg gh x", "f": "f ff ph gh",
    "v": "v ve f", "θ": "th", "ð": "th", "s": "s ss c sc ce se", "z": "z zz s se ze", "ʃ": "sh ti ci ss s ch si",
    "ʒ": "s si g ge", "tʃ": "ch tch t", "dʒ": "j g dg dge ge", "ts": "ts", "h": "h wh", "m": "m mm mb mn", "n": "n nn kn gn",
    "ŋ": "n ng", "l": "l ll", "əl": "le el al il ol ul", "ɹ": "r rr wr", "w": "w wh u", "j": "y i u",
}
_VOWEL = re.compile(r"[aeiouy]+(?:w|gh|ugh)?")
_VOWEL_R = re.compile(r"[aeiouy]+(?:rr|r)e?|re")


def _cost(sound: str, part: str) -> float:
    """How odd it is to write this sound this way. Nothing written costs the most that is still possible."""
    if not part:
        return 1.0 if sound in "jw" else 3.0
    if sound in SPELLED:
        return 0.1 * len(part) if part in SPELLED[sound].split() else 9.0
    with_r = sound == "ɚ" or sound.endswith(("ɹ", "ɚ"))
    fits = (_VOWEL_R if with_r else _VOWEL).fullmatch(part)
    return 0.1 * len(part) if fits else 9.0


def written(word: str, row: list[str]) -> list[tuple[int, int]]:
    """Which letters of the word write each of its sounds: "th" of "think" for θ."""
    text = word.lower()
    best = {(0, 0): (0.0, (0, 0), (0, 0))}  # (sounds done, letters done) → cost, where from, which letters
    for i in range(len(row) + 1):
        for j in range(len(text) + 1):
            if (i, j) not in best:
                continue
            so_far = best[i, j][0]
            steps = [(i, j + 1, 0.9 if text[j : j + 1] in "e'" else 1.5, (j, j))]  # a silent letter
            if i < len(row):
                steps += [(i + 1, j + n, _cost(row[i], text[j : j + n]), (j, j + n)) for n in range(5)]
                if row[i] in ("s", "z") and j and text[j - 1] == "x":
                    steps.append((i + 1, j, 0.0, (j - 1, j)))
            for ni, nj, cost, span in steps:
                if nj <= len(text) and ((ni, nj) not in best or so_far + cost < best[ni, nj][0]):
                    best[ni, nj] = (so_far + cost, (i, j), span)
    spans, at = [], (len(row), len(text))
    while at != (0, 0):
        _, back, span = best[at]
        if back[0] != at[0]:
            spans.append(span)
        at = back
    return spans[::-1]


def glides(word: str, row: list[str]) -> set[int]:
    """The dictionary's "w" in "usually", "actually" and "situation": no letter, between two vowels, and nobody misses it."""
    return {
        k
        for k, (a, b) in enumerate(written(word, row))
        if a == b and 0 < k < len(row) - 1 and row[k - 1] in VOWELS and row[k + 1] in VOWELS
    }


# The consonants that people really mix up, in any language. "k, not m" is a slip of the ear, not of the person.
MIXED = {
    "p": "b f", "b": "p v β", "t": "d θ ts tʃ", "d": "t ð dʒ", "k": "ɡ", "ɡ": "k", "f": "v p θ", "v": "f w b β",
    "θ": "t s f ð", "ð": "d z v θ", "s": "z ʃ θ ts", "z": "s ʒ ð", "ʃ": "s tʃ ʒ", "ʒ": "ʃ z dʒ", "tʃ": "ʃ ts t dʒ",
    "dʒ": "tʃ ʒ d j z", "m": "n", "n": "m ŋ l", "ŋ": "n ɡ k", "l": "ɹ w n", "ɹ": "l w", "w": "v β ɡ", "j": "dʒ ʒ",
}


def mixed_up(want: str, said: str) -> bool:
    return said in VOWELS if want in VOWELS else said in MIXED.get(want, "").split()


# How a dictionary for learners writes Kokoro's letters.
_IPA = {
    "A": "eɪ", "I": "aɪ", "W": "aʊ", "O": "oʊ", "Y": "ɔɪ", "ᵻ": "ɪ", "ᵊ": "ə", "ɐ": "ə", "ɑ": "ɑː", "ɔ": "ɔː", "ɜɹ": "ɝː",
    "əɹ": "ɚ", "ᵊl": "əl", "ɑɹ": "ɑːr", "ɔɹ": "ɔːr", "ɹ": "r", "ʧ": "tʃ", "ʤ": "dʒ", "T": "t", "ɾ": "t",
}
_STARTS = {f"{a} {b}" for a in "p b t d k ɡ f θ ʃ v".split() for b in "l ɹ w j".split()} | {
    f"s {b}" for b in "p t k f m n l w".split()
} | {f"s {a} {b}" for a in "p t k".split() for b in "l ɹ w j".split()}


def ipa(word: str, row: list[Unit]) -> list[str]:
    """The pronunciation as in a dictionary, one text for every sound: ɪ k ˈs t ɪ ŋ ɡ w ɪ ʃ ɚ."""
    names = [str(name) for _, name in row]
    out = []
    for letters_, _ in row:
        bare = letters_.lstrip(STRESS)
        long = bare in ("i", "u") and bare != letters_
        out.append(bare + "ː" if long else _IPA.get(bare) or "".join(_IPA.get(c, c) for c in bare))
    for k in glides(word, names):  # "usually" is ʒuəli in a dictionary, not ʒəwəli
        if names[k] == "w" and out[k - 1] == "ə":
            out[k - 1], out[k] = "u", ""
    if sum(name in VOWELS for name in names) < 2:
        return out
    for k, (letters_, _) in enumerate(row):
        if letters_[0] not in STRESS:
            continue
        start = k  # the mark stands before the whole syllable
        while start and names[start - 1] not in VOWELS and names[start - 1] != "ŋ" and (
            start == k or " ".join(names[start - 1 : k]) in _STARTS
        ):
            start -= 1
        if all(name not in VOWELS for name in names[:k]):
            start = 0
        out[start] = letters_[0] + out[start]
    return out


# How a sound is written for the person: letters, and a word everybody knows.
PLAIN = {
    "p": "p pen", "b": "b bed", "t": "t ten", "d": "d dog", "k": "k key", "ɡ": "g go", "f": "f fish", "v": "v very",
    "θ": "th think", "ð": "th this", "s": "s sun", "z": "z zoo", "ʃ": "sh she", "ʒ": "s pleasure", "tʃ": "ch chair",
    "dʒ": "j job", "ts": "ts cats", "h": "h hat", "m": "m man", "n": "n no", "ŋ": "ng sing", "l": "l leg",
    "əl": "le table", "ɹ": "r red", "w": "w we", "j": "y yes", "β": "v very", "iː": "ee see", "ɪ": "i sit",
    "ɨ": "i sit", "eɪ": "ay day", "ɛ": "e bed", "æ": "a cat", "a": "a father", "ɑː": "o hot", "ʌ": "u cup",
    "ɚ": "er her", "oʊ": "o go", "uː": "oo food", "ʊ": "oo good", "aɪ": "i my", "aʊ": "ow now", "ɔɪ": "oy boy",
    "ɑːɹ": "ar car", "ɔːɹ": "or for", "ɛɹ": "air hair", "ɪɹ": "ear near", "ʊɹ": "our tour", "iə": "ear near",
    "aɪɚ": "ire fire", "aɪə": "ire fire",
}


def plain(sound: str | None) -> list[str] | None:
    """["th", "think"] for θ; None when nothing was heard."""
    return PLAIN[sound].split() if sound else None
