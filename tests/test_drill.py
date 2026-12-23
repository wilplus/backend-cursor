"""
STORY    As a speaker, I want to say one sentence and learn one sound of it at a
         time, in my own voice, so that I can say it right on my next try.
OUTCOME
  O1  A sentence said right gets nothing to fix. A wrong sound is named with
      its word, and the weak vowel is never called a mistake.
  O2  For each sound I hear my whole word, then the whole word said right. The
      letters and the pronunciation follow what is being said.
  O3  A word that came out wrong is said again before I hear it.
  O4  I read a text once so the drill knows my voice. I get the first lesson
      before the rest is made, and I can play my take, each lesson, the whole
      sentence and every try. I can also pick a word myself.
  O5  A better try shows as closer. A take that cannot be used says why.
"""

from __future__ import annotations

import io
import json
import tempfile
import unittest
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

import numpy as np

from drill import ear, server, sounds
from drill.ear import Pattern
from drill.engine import CannotSay, WHOLE, Engine, NotTheSentence, Take, even, matched, shown

LETTERS = {"i": "ˌI", "think": "θˈɪŋk", "the": "ðə", "pencil": "pˈɛnsᵊl", "extinguisher": "ɪkstˈɪŋɡwɪʃəɹ", "pawel": "pˈɑvɛl"}
TEXT = "I think the pencil"
RATE = 24000


def _dictionary(text: str) -> tuple[tuple[str, bool], ...]:
    for word in text.split():
        if word.lower() not in LETTERS:
            raise sounds.UnknownWord(word)
    return tuple((LETTERS[w.lower()], w == "Pawel") for w in text.split())


def _heard(said: list[str]) -> np.ndarray:
    """a clean recording of these sounds: three frames each, silence between"""
    rows = []
    for sound in said:
        for column in (sounds.NUMBER[sound],) * 3 + (0,):
            row = np.full(len(sounds.NAMES) + 1, np.log(0.02 / len(sounds.NAMES)))
            row[column] = np.log(0.98)
            rows.append(row)
    return np.array(rows)


class TheEar(unittest.TestCase):
    def setUp(self) -> None:
        patch = mock.patch.object(sounds, "_looked_up", _dictionary)
        patch.start()
        self.addCleanup(patch.stop)
        self.right = [s for w in sounds.expected(TEXT) for s in w]

    def found(self, said: list[str]) -> list[tuple[int, str, str | None]]:
        return [(p.word, p.want, p.said) for p in ear.patterns(ear.score(_heard(said), sounds.expected(TEXT)), TEXT)]

    def test_a_sentence_said_right_gets_nothing_to_fix(self) -> None:
        self.assertEqual(self.found(self.right), [])

    def test_one_wrong_sound_is_named_with_its_word(self) -> None:
        said = ["f" if s == "θ" else s for s in self.right]
        self.assertEqual(self.found(said), [(1, "θ", "f")])

    def test_the_weak_vowel_is_never_a_mistake(self) -> None:
        said = list(self.right)
        said[self.right.index("ð") + 1] = "iː"  # "thee pencil"
        self.assertEqual(self.found(said), [])

    def test_a_left_out_sound_counts_right_before_the_stressed_vowel(self) -> None:
        said = [s for s in sounds.expected("extinguisher")[0] if s != "t"]
        found = ear.patterns(ear.score(_heard(said), sounds.expected("extinguisher")), "extinguisher")
        self.assertEqual([(p.want, p.said) for p in found], [("t", None)])

    def test_the_person_can_pick_a_word_that_was_said_right(self) -> None:
        score = ear.score(_heard(self.right), sounds.expected(TEXT))
        self.assertEqual({p.word for p in ear.weakest(score, TEXT, 3)}, {3})

    def test_a_better_try_scores_closer(self) -> None:
        p, rows = Pattern(1, 0, "θ", "f", 9.0), sounds.expected(TEXT)
        wrong = ear.score(_heard(["f" if s == "θ" else s for s in self.right]), rows)
        self.assertLess(ear.closeness(wrong, rows, p), 0.3)
        self.assertGreater(ear.closeness(ear.score(_heard(self.right), rows), rows, p), 0.7)

    def test_a_name_is_never_corrected(self) -> None:
        text = "I think Pawel"
        rows = sounds.expected(text)
        heard = _heard(["aɪ", "f", "ɪ", "ŋ", "k", "p", "a", "v", "uː"])  # "fink", and the name in its own way
        score = ear.score(heard, rows)
        self.assertEqual({p.word for p in ear.patterns(score, text)}, {1})
        self.assertEqual(ear.weakest(score, text, 2), [])

    def test_a_word_i_did_not_say_is_not_corrected(self) -> None:
        rows = sounds.expected("I think the extinguisher")
        heard = _heard([x for w in rows[:3] for x in w])  # stopped too early
        self.assertEqual(ear.patterns(ear.score(heard, rows), "I think the extinguisher"), [])

    def test_a_missing_sound_or_word_is_judged_like_a_sentence_without_it(self) -> None:
        rows = sounds.expected("I think the extinguisher")
        heard = np.log(np.random.default_rng(0).dirichlet(np.full(len(sounds.NAMES) + 1, 0.3), 70) + 1e-9)
        whole = ear.score(heard, rows)
        better = lambda fewer: (ear.score(heard, fewer).fit - whole.fit) * len(heard)  # noqa: E731
        for w, row in enumerate(rows):
            self.assertAlmostEqual(whole.gone[w], better(rows[:w] + rows[w + 1 :]), places=6)
            for k in range(len(row)) if len(row) > 1 else ():
                i = sum(map(len, rows[:w])) + k
                self.assertAlmostEqual(whole.drop[i], better([*rows[:w], row[:k] + row[k + 1 :], *rows[w + 1 :]]), places=6)

    def test_the_voice_gets_my_commas_and_full_stops(self) -> None:
        mine = "  I’m Pawel, and I'm here (now). Before 2020 , I left -"
        self.assertEqual(sounds.typed(mine), "I'm Pawel, and I'm here now. Before, I left")
        self.assertEqual(sounds.tidy(sounds.typed(mine)), sounds.tidy(mine))


class TheLesson(unittest.TestCase):
    def setUp(self) -> None:
        patch = mock.patch.object(sounds, "_looked_up", _dictionary)
        patch.start()
        self.addCleanup(patch.stop)
        self.rows = sounds.expected("extinguisher")

    def test_the_letters_and_the_pronunciation_know_their_sounds(self) -> None:
        seen = shown("extinguisher", self.rows, Pattern(0, 6, "ɡ", None, 9.0))
        self.assertEqual("".join(x["text"] for x in seen["letters"]), "extinguisher")
        self.assertEqual([x["text"] for x in seen["letters"] if x["target"]], ["g"])
        self.assertEqual([x["text"] for x in seen["letters"] if x["sounds"] == [1, 2]], ["x"])  # k and s
        self.assertEqual("".join(seen["ipa"]), "ɪkˈstɪŋɡwɪʃɚ")
        self.assertEqual(len(seen["ipa"]), len(self.rows[0]))

    def test_a_word_said_right_is_not_called_wrong(self) -> None:
        for gain, said in ((9.0, True), (-2.0, False)):
            self.assertEqual("said" in shown("extinguisher", self.rows, Pattern(0, 6, "ɡ", "k", gain)), said)

    def test_the_word_said_right_plays_once_exactly_as_the_voice_said_it(self) -> None:
        word = np.random.default_rng(1).normal(0, 0.1, RATE).astype(np.float32)
        engine = Engine.__new__(Engine)
        engine.when = lambda wave, rows: [[(0.1 * k, 0.1 * k + 0.02) for k in range(len(rows[0]))]]
        take = Take("extinguisher", self.rows, np.zeros(1), mock.Mock(), [], said={0: word}, sure={0: 0.9})
        made = engine.learn(take, "me", Pattern(0, 6, "ɡ", None, 9.0))
        np.testing.assert_array_equal(made.wave, word)  # no syllable cut out or repeated: that can sound like a jump
        self.assertEqual([(a, b) for _, a, b in made.steps], [(0, k) for k in range(len(self.rows[0]))])  # and the letters follow

    def test_my_own_word_is_whole_and_clean_of_its_neighbours(self) -> None:
        cut = lambda times, rows, word: [round(t, 2) for t in ear.around(times, rows, word, 2.0)]  # noqa: E731
        paused = [[(0.2, 0.22)], [(0.7, 0.72), (0.9, 0.96)], [(1.6, 1.64)]]
        self.assertEqual(cut(paused, [["ð"], ["ʌ", "n"], ["t"]], 1), [0.58, 1.18])  # nothing to keep out: room on both sides
        self.assertEqual(cut(paused, [["ð"], ["ʌ", "n"], ["t"]], 2), [1.48, 1.86])
        fast = [[(0.5, 0.52)], [(0.7, 0.72), (0.8, 0.82)], [(0.95, 0.97)]]
        self.assertEqual(cut(fast, [["ð"], ["ʌ", "n"], ["t"]], 1), [0.64, 0.92])  # only the edges, and they are faded
        self.assertEqual(cut(fast, [["ð"], ["s", "n"], ["ɪ"]], 1), [0.61, 0.95])  # a consonant begins earlier than a vowel

    def test_my_voice_and_the_voice_said_right_are_equally_loud(self) -> None:
        t = np.arange(2 * RATE) / RATE
        voice = (0.1 * np.sin(2 * np.pi * 300 * t) * (t % 1 > 0.3)).astype(np.float32)
        clicked = voice.copy()
        clicked[-1000:-930] = 0.95  # the mouse on "Stop"
        loud = lambda x: 20 * np.log10(np.sqrt(np.mean(matched(x)[: RATE] ** 2)))  # noqa: E731
        for name, mine in (("a quiet microphone", 0.03 * voice), ("a click", clicked), ("a quiet one with a click", 0.1 * clicked)):
            self.assertAlmostEqual(loud(mine), loud(voice), delta=1.0, msg=name)
            self.assertLessEqual(np.abs(matched(mine)).max(), 1.0)

    def test_the_first_words_are_as_loud_as_the_rest_and_no_word_is_bent(self) -> None:
        t = np.arange(4 * RATE) / RATE
        times = [[(k / 2 + 0.1, k / 2 + 0.15), (k / 2 + 0.35, k / 2 + 0.4)] for k in range(8)]  # eight words, two a second
        starts_loud = np.array([0.3, 0.28, 0.2, 0.17, 0.16, 0.18, 0.15, 0.16])[(t * 2).astype(int)]
        spoken = (np.sin(2 * np.pi * 300 * t) * (t % 0.5 > 0.08) * (t % 0.5 < 0.42) * starts_loud).astype(np.float32)
        calm = even(spoken, RATE, times)
        heard = lambda w, a, b: 20 * np.log10(np.sqrt(np.mean(w[int(a * RATE) : int(b * RATE)] ** 2)))  # noqa: E731
        words = [heard(calm, w[0][0], w[-1][1]) for w in times]
        self.assertGreater(heard(spoken, *times[0][0]) - heard(spoken, *times[-1][0]), 5)
        self.assertLess(max(words) - min(words), 3)
        for w in times:
            louder = [heard(calm, a, b) - heard(spoken, a, b) for a, b in w]
            self.assertAlmostEqual(louder[0], louder[1], delta=0.5)

    def test_my_own_recording_has_no_volume_jumps(self) -> None:
        t = np.arange(4 * RATE) / RATE
        times = [[(k + 0.3, k + 0.35), (k + 0.6, k + 0.65)] for k in range(4)]  # four words, one every second
        spoken = np.sin(2 * np.pi * 150 * t) * ((t % 1 > 0.2) & (t % 1 < 0.75))
        loud = lambda w, k: float(np.sqrt(np.mean(w[int((k + 0.3) * RATE) : int((k + 0.65) * RATE)] ** 2)))  # noqa: E731
        for first in (0.2, 0.05, 0.02):  # the first word 14, 26 and 34 dB too quiet
            voice = (spoken * np.where(t < 1, first, 1.0) * 0.3).astype(np.float32)
            calm = even(voice, RATE, times)
            for k in (1, 2, 3):
                self.assertLess(loud(calm, k) / loud(calm, 0), 1.6)
                self.assertGreater(loud(calm, k) / loud(calm, 0), 0.7)
            self.assertEqual(len(calm), len(voice))  # so the letters still follow

    def test_the_ear_knows_when_each_sound_was_said(self) -> None:
        heard = np.full((60, len(sounds.NAMES) + 1), -9.0)
        heard[:, 0] = -0.1
        for at, sound in ((10, "θ"), (20, "ɪ"), (40, "n")):
            heard[at : at + 2, 0], heard[at : at + 2, sounds.NUMBER[sound]] = -9.0, -0.1
        found = ear.moments(heard, [["θ", "ɪ"], ["n"]])
        self.assertEqual([[(round(a, 2), round(b, 2)) for a, b in w] for w in found], [[(0.2, 0.24), (0.4, 0.44)], [(0.8, 0.84)]])

    def test_only_mix_ups_that_people_make_are_named(self) -> None:
        for want, said, yes in (("θ", "f", True), ("k", "m", False), ("ɪ", "iː", True), ("t", "uː", False), ("w", "v", True)):
            self.assertEqual(sounds.mixed_up(want, said), yes, (want, said))

    def test_nobody_is_blamed_for_a_sound_that_only_the_dictionary_has(self) -> None:
        usually = ["j", "uː", "ʒ", "ʌ", "w", "ʌ", "l", "iː"]
        self.assertEqual(sounds.glides("usually", usually), {4})
        self.assertEqual(sounds.glides("one", ["w", "ʌ", "n"]), set())
        self.assertEqual(sounds.glides("away", ["ʌ", "w", "eɪ"]), set())

    def test_a_word_that_came_out_wrong_is_said_again(self) -> None:
        engine = Engine.__new__(Engine)
        engine.voice = mock.Mock()
        engine.voice.say.side_effect = lambda texts, person, seed: [np.full(RATE, seed + 1.0) for _ in texts]
        rows = sounds.expected("I think the extinguisher")
        take = Take("I think the extinguisher", rows, np.zeros(1), mock.Mock(), [])
        heard = {(11, 1): 0.1, (11, 2): 0.9, (sum(map(len, rows)), 1): 0.8}  # how many sounds, which try
        with mock.patch.object(Engine, "_heard", lambda self, wave, rows, learn: heard[sum(map(len, rows)), int(wave[0])]), \
                mock.patch("drill.engine.level", lambda wave, rate: wave):
            engine.say(take, "me", [3, WHOLE])
        self.assertEqual([c.args[0] for c in engine.voice.say.call_args_list],
                         [["extinguisher"] * 2 + ["I think the extinguisher"], ["extinguisher"] * 2])
        self.assertEqual([take.said[k][0] for k in (3, WHOLE)], [2, 1])

    def test_a_difficult_word_never_waits_for_a_long_text(self) -> None:
        engine = Engine.__new__(Engine)
        engine.voice = mock.Mock()
        engine.voice.say.side_effect = lambda texts, person, seed=0: [np.ones(RATE, np.float32) for _ in texts]
        engine.when = lambda wave, rows: [[(0.1 * k, 0.1 * k + 0.02)] for k in range(len(rows))]
        text = " ".join([TEXT] * 5)
        take = Take(text, sounds.expected(text), np.zeros(1), mock.Mock(), [Pattern(9, 0, "θ", "t", 9.0)])
        with mock.patch.object(Engine, "_heard", return_value=0.0), self.assertRaises(CannotSay):
            engine.learn(take, "me", take.found[0])
        self.assertLess(max(len(t.split()) for c in engine.voice.say.call_args_list for t in c.args[0]), 8)


class TheStart(unittest.TestCase):
    def test_a_chip_that_makes_noise_is_swapped_for_the_processor(self) -> None:
        used: list[str] = []

        def warm(engine: Engine) -> None:
            used.append(engine.device)
            if engine.device == "mps":
                raise RuntimeError("mps did not make a clear clip")

        with mock.patch("drill.engine.Reader"), mock.patch("drill.engine.Ear"), mock.patch("drill.engine.Voice"), \
                mock.patch.object(Engine, "warm", warm), mock.patch("builtins.print"):
            self.assertEqual(Engine("mps").device, "cpu")
        self.assertEqual(used, ["mps", "cpu"])

    def test_a_chip_that_fails_on_a_real_take_still_gives_the_clip(self) -> None:
        with mock.patch("drill.engine.Reader"), mock.patch("drill.engine.Ear"), mock.patch("drill.engine.Voice"), \
                mock.patch.object(Engine, "warm"), mock.patch("builtins.print"), mock.patch("traceback.print_exc"):
            engine = Engine("mps")

            def job(e: Engine) -> str:
                if e.device == "mps":
                    raise NotImplementedError("Output channels > 65536 not supported at the MPS device.")
                return "clip"

            self.assertEqual(engine.do(job), "clip")
            self.assertEqual(engine.device, "cpu")


class FakeEngine:
    def __init__(self) -> None:
        self.made: list[object] = []
        self.people: list[str] = []  # whose voice each clip was made in
        self.known = 0

    def do(self, job):
        return job(self)

    def person(self, wave_: np.ndarray, rate: int) -> str:
        self.known += 1
        return f"person {self.known}"

    def listen(self, wave_: np.ndarray, rate: int, text: str):
        if text == "something else":
            raise NotTheSentence("something else")
        if "Willonsky" in text:
            raise sounds.UnknownWord("Willonsky")
        found = [Pattern(1, 0, "θ", "f", 9.0), Pattern(3, 1, "ɛ", "æ", 5.0)]
        said = mock.MagicMock()
        said.__getitem__.return_value = np.zeros(2400, np.float32)
        rows = [] if text == server.READ else sounds.expected(text)
        times = [[(0.1 * k, 0.1 * k + 0.05)] for k in range(len(rows))]
        return mock.Mock(text=text, rows=rows, found=found, wave=np.zeros(RATE, np.float32), said=said, times=times)

    def say(self, take, person, which) -> None:
        self.made.append(which)
        self.people.append(person)

    def learn(self, take, person, p):
        self.made.append(p.word)
        self.people.append(person)
        return mock.Mock(wave=np.zeros(2400, np.float32), steps=[(0.0, 0, 0), (0.1, 0, 1)])

    def when(self, wave_, rows):
        return [[(0.1 * k, 0.1 * k + 0.05)] for k in range(len(rows))]

    words = staticmethod(Engine.words)

    def again(self, take, wave_, rate, p):
        return self.listen(wave_, rate, "think"), {"before": 0.1, "now": 0.8, "steps": [(0.0, 0, 0)]}


class Now:
    """runs each job at once, but in another thread, as the real drill does"""

    def submit(self, job, *args):
        with ThreadPoolExecutor(1) as other:
            return other.submit(job, *args)


def _wav(seconds: float = 1.0) -> io.BytesIO:
    out = io.BytesIO()
    with wave.open(out, "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(16000)
        f.writeframes(b"\x00\x00" * int(16000 * seconds))
    out.seek(0)
    return out


class ThePage(unittest.TestCase):
    def setUp(self) -> None:
        host = server.Host()
        host.engine = self.engine = FakeEngine()
        for thing, name, value in ((server, "host", host), (server, "_making", Now()), (server, "_hearing", Now()),
                                   (sounds, "_looked_up", _dictionary)):
            patch = mock.patch.object(thing, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.web = server.app.test_client()
        self.voice = self.web.post("/voices", data={"audio": (_wav(), "voice.wav")}).get_json()["id"]

    def record(self, text: str, seconds: float = 1.0):
        return self.web.post("/takes", data={"voice": self.voice, "text": text, "audio": (_wav(seconds), "take.wav")})

    def test_a_take_comes_back_with_its_sounds_and_the_first_lesson_is_made_first(self) -> None:
        body = self.record(TEXT).get_json()
        self.assertEqual([(f["word"], f["want"][0], f["said"][0]) for f in body["found"]], [("think", "th", "f"), ("pencil", "e", "a")])
        self.assertEqual(self.engine.made, [1, [1, 3, WHOLE], 3, [WHOLE]])
        for clip in ("take", "0", "1", "whole"):
            self.assertEqual(self.web.get(f"/takes/{body['id']}/{clip}.wav").mimetype, "audio/wav")
        about = self.web.get(f"/takes/{body['id']}/0.json").get_json()
        self.assertEqual((about["ok"], about["steps"]), (True, [[0.0, 0, 0], [0.1, 0, 1]]))
        for f in body["found"]:  # my own word can be heard at once, before any clip is made
            self.assertEqual(self.web.get(f"/takes/{body['id']}/{f['mine']['clip']}.wav").mimetype, "audio/wav")
        for clip in ("take", "whole"):  # word by word
            follow = self.web.get(f"/takes/{body['id']}/{clip}.json").get_json()["steps"]
            self.assertEqual([s[1:] for s in follow], [[0, k] for k in range(len(TEXT.split()))])

    def test_a_word_we_cannot_say_well_has_no_clip_and_the_page_is_told(self) -> None:
        self.engine.learn = mock.Mock(side_effect=CannotSay("think"))
        key = self.record(TEXT).get_json()["id"]
        self.assertEqual(self.web.get(f"/takes/{key}/0.wav").status_code, 404)
        self.assertFalse(self.web.get(f"/takes/{key}/0.json").get_json()["ok"])

    def test_the_drill_must_know_the_voice_first(self) -> None:
        known = lambda: self.web.get(f"/warm?voice={self.voice}").get_json()["known"]  # noqa: E731
        self.assertTrue(known())
        self.voice = "gone"  # the program was started again: the page asks for the voice before any sentence
        self.assertFalse(known())
        self.assertEqual(self.record(TEXT).status_code, 404)

    def test_two_people_at_one_computer_each_hear_their_own_voice(self) -> None:
        self.record(TEXT)
        self.assertEqual(set(self.engine.people), {"person 1"})
        first, self.engine.people = self.voice, []
        self.voice = self.web.post("/voices", data={"audio": (_wav(), "voice.wav")}).get_json()["id"]
        self.record(TEXT)
        self.assertEqual(set(self.engine.people), {"person 2"})
        self.voice, self.engine.people = first, []
        self.record(TEXT)
        self.assertEqual(set(self.engine.people), {"person 1"})

    def test_the_person_can_pick_a_word(self) -> None:
        key = self.record(TEXT).get_json()["id"]
        with mock.patch("drill.ear.weakest", return_value=[Pattern(3, 0, "p", "b", -2.0)]):
            body = self.web.post(f"/takes/{key}/words/3").get_json()
        self.assertEqual([f["word"] for f in body["found"]], ["pencil"])
        self.assertEqual(self.web.get(f"/takes/{key}/2.wav").status_code, 200)

    def test_a_second_try_is_compared_and_can_be_heard(self) -> None:
        key = self.record(TEXT).get_json()["id"]
        body = self.web.post(f"/takes/{key}/tries/0", data={"audio": (_wav(), "take.wav")}).get_json()
        self.assertGreater(body["now"], body["before"])
        last = self.web.post(f"/takes/{key}/tries/whole", data={"audio": (_wav(), "take.wav")}).get_json()
        for clip, parts in ((body["clip"], 1), (last["clip"], len(TEXT.split()))):  # and from any part on
            self.assertEqual(self.web.get(f"/takes/{key}/{clip}.wav").status_code, 200)
            self.assertEqual(len(self.web.get(f"/takes/{key}/{clip}.json").get_json()["steps"]), parts)

    def test_a_take_that_cannot_be_used_says_why(self) -> None:
        for text, seconds, code in (("something else", 1, "not_the_sentence"), (TEXT, 0.1, "length"),
                                    ("My name is Willonsky", 1, "unknown_word")):
            answer = self.record(text, seconds)
            self.assertEqual((answer.status_code, answer.get_json()["error"]), (422, code))
        self.assertEqual(self.web.post("/takes", data={"voice": self.voice, "text": TEXT}).get_json()["error"], "no_audio")

    def test_sounds_are_saved_only_when_a_folder_is_named(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            self.record(TEXT)
            self.assertEqual(list(Path(folder).iterdir()), [])
            with mock.patch.object(server, "KEEP_IN", folder):
                self.record(TEXT)
            # the take, the whole sentence, and for each of two words the lesson and what "You" plays
            self.assertEqual(len(list(Path(folder).iterdir())), 6)

    def test_a_long_text_can_be_saved_and_saving_never_stops_the_drill(self) -> None:
        text = " ".join([TEXT] * 15)  # 284 letters: more than a file name may have
        with tempfile.TemporaryDirectory() as folder:
            with mock.patch.object(server, "KEEP_IN", folder):
                self.assertEqual(self.record(text).status_code, 200)
            self.assertEqual(len(list(Path(folder).glob("*your take*"))), 1)
            blocked = Path(folder, "a file, not a folder")
            blocked.touch()
            with mock.patch.object(server, "KEEP_IN", str(blocked)):
                self.assertEqual(self.record(TEXT).status_code, 200)

    def test_the_last_answer_is_kept(self) -> None:
        with mock.patch.object(server, "ANSWERS", mock.MagicMock()) as file:
            self.assertEqual(self.web.post("/answers", json={"helped": "Yes", "text": "wow"}).status_code, 200)
        line = file.open.return_value.__enter__.return_value.write.call_args.args[0]
        self.assertEqual((json.loads(line)["helped"], json.loads(line)["text"]), ("Yes", "wow"))


if __name__ == "__main__":
    unittest.main()
