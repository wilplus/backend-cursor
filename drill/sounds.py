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

# Small words have many correct vowels in real speech, so only their consonants count.
SMALL = set(
    "a an the and or of to for from at in on as is it its he him his her she we you your i are was were "
    "be been has have had can could would should do does did but that than them they their there with "
    "will us our my me so if".split()
)

Unit = tuple[str, str | None]  # (Kokoro's letters, our class; None when the sound is left out)


class UnknownWord(ValueError):
    """The dictionary does not know a word, so nobody can say what is right."""


@functools.lru_cache(maxsize=1)
def _dictionary():
    from misaki import en

    return en.G2P(trf=False, british=False, fallback=None)


def tidy(text: str) -> str:
    words = re.sub(r"[^A-Za-z' ]", " ", text.replace("’", "'")).split()
    return " ".join("I" if w.lower() == "i" else w for w in words)


def _bare(text: str) -> str:
    return re.sub(r"[^a-z']", "", text.lower())


@functools.lru_cache(maxsize=512)
def letters(text: str) -> tuple[str, ...]:
    """Kokoro's letters for every word of a tidy sentence."""
    _, tokens = _dictionary()(text)
    out, k = [], 0
    for word in text.split():
        have = said = ""
        while k < len(tokens) and len(have) < len(_bare(word)):
            token = tokens[k]
            k += 1
            have += _bare(token.text)
            if token.phonemes is None:
                raise UnknownWord(word)
            said += token.phonemes if re.search(r"\w|'", token.text) else ""
        if have != _bare(word) or not units(said):
            raise UnknownWord(word)
        out.append(said)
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


def syllables(sounds: list[str]) -> list[list[int]]:
    """Which sounds belong to which syllable: one vowel each, a consonant goes to the next one."""
    peaks = [i for i, s in enumerate(sounds) if s in VOWELS]
    if len(peaks) < 2:
        return [list(range(len(sounds)))]
    cuts = [0]
    for left, right in zip(peaks, peaks[1:]):
        between = right - left - 1
        cuts.append(right if between == 0 else right - 1 if between < 3 else right - 2)
    cuts.append(len(sounds))
    return [list(range(a, b)) for a, b in zip(cuts, cuts[1:])]


def spelled(word: str, count: int) -> list[str]:
    """The written word in `count` pieces, or the whole word when the split is not clear."""
    import pyphen

    pieces = pyphen.Pyphen(lang="en_US").inserted(word, "\n").split("\n")
    return pieces if len(pieces) == count else [word]
