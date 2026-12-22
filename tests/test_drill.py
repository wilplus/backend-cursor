"""
STORY    As a speaker, I want to say one sentence and hear it in my own voice
         with one thing fixed, so that I can copy it on my next try.
OUTCOME
  O1  A sentence said right gets nothing to fix. A wrong sound is named with
      its word, and the weak vowel is never called a mistake.
  O2  I get the first fix before the others are made, and I can play my take,
      each fix, the full target and every try.
  O3  Only the one wrong sound is changed; the rest stays my own recording.
      The word I tap plays whole, and it lasts as long as I made it.
  O4  A better try shows as closer. A take that cannot be used says why.
"""

from __future__ import annotations

import io
import json
import tempfile
import unittest
import wave
from concurrent.futures import Future
from pathlib import Path
from unittest import mock

import numpy as np

from drill import blend, ear, server, sounds
from drill.ear import Pattern
from drill.engine import Change, Engine, NotTheSentence, Take, frame
from drill.voice import AIR, HOP, pieces

LETTERS = {"i": "ˌI", "think": "θˈɪŋk", "the": "ðə", "pencil": "pˈɛnsᵊl"}
TEXT = "I think the pencil"


def _dictionary(text: str) -> tuple[str, ...]:
    for word in text.split():
        if word.lower() not in LETTERS:
            raise sounds.UnknownWord(word)
    return tuple(LETTERS[w.lower()] for w in text.split())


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
        patch = mock.patch.object(sounds, "letters", _dictionary)
        patch.start()
        self.addCleanup(patch.stop)
        self.right = [s for w in sounds.expected(TEXT) for s in w]

    def found(self, said: list[str]) -> list[tuple[int, str, str | None]]:
        return [(p.word, p.want, p.said) for p in ear.patterns(ear.score(_heard(said), TEXT), TEXT)]

    def test_a_sentence_said_right_gets_nothing_to_fix(self) -> None:
        self.assertEqual(self.found(self.right), [])

    def test_one_wrong_sound_is_named_with_its_word(self) -> None:
        said = ["f" if s == "θ" else s for s in self.right]
        self.assertEqual(self.found(said), [(1, "θ", "f")])

    def test_the_weak_vowel_is_never_a_mistake(self) -> None:
        said = list(self.right)
        said[self.right.index("ð") + 1] = "iː"  # "thee pencil"
        self.assertEqual(self.found(said), [])

    def test_a_better_try_scores_closer(self) -> None:
        p = Pattern(1, 0, "θ", "f", 9.0)
        wrong = ear.score(_heard(["f" if s == "θ" else s for s in self.right]), TEXT)
        right = ear.score(_heard(self.right), TEXT)
        self.assertLess(ear.closeness(wrong, TEXT, p), 0.3)
        self.assertGreater(ear.closeness(right, TEXT, p), 0.7)

    def test_words_are_cut_into_syllables(self) -> None:
        self.assertEqual(sounds.syllables(["p", "ɛ", "n", "s", "əl"]), [[0, 1, 2], [3, 4]])


class TheClip(unittest.TestCase):
    def setUp(self) -> None:
        for name, new in (("letters", _dictionary), ("spelled", lambda word, count: [word])):
            patch = mock.patch.object(sounds, name, new)
            patch.start()
            self.addCleanup(patch.stop)
        self.p = Pattern(1, 0, "θ", "f", 9.0)
        times = [[(0.1, 0.2)], [(0.3, 0.4), (0.4, 0.5), (0.5, 0.6), (0.6, 0.7)], [(0.7, 0.8)] * 2, [(0.9, 1.0)] * 5]
        noise = np.random.default_rng(1).normal(-2, 0.2, (80, 120)).astype(np.float32)
        self.take = Take(TEXT, np.zeros(1), np.zeros(1), mock.Mock(), [self.p], mock.Mock(), "", times)
        self.take.person.mel = mock.MagicMock()
        self.take.person.mel.__getitem__.return_value.cpu.return_value.numpy.return_value = noise
        self.own = noise
        self.engine = Engine.__new__(Engine)
        self.engine.voice = mock.Mock(sound=lambda mel: mel[0])
        self.engine._person = lambda take: take.person  # type: ignore[method-assign]
        new = np.full((80, 60), 5.0)
        a, b = frame(0.3), frame(0.4)
        self.sound, self.word = Change(new, a, b, 10, 10 + b - a + 6), Change(new, a, frame(0.7), 10, 50)

    def test_only_the_one_sound_is_different(self) -> None:
        with mock.patch.object(Engine, "_ways", return_value=(self.sound, self.word)), \
                mock.patch.object(Engine, "_heard", return_value=0.8):
            clip = self.engine.fix(self.take, [self.p], 0)
        a, b = self.sound.a, self.sound.b
        np.testing.assert_allclose(clip.wave[:, : a - 3], self.own[:, : a - 3])
        np.testing.assert_allclose(clip.wave[:, b + 6 + 3 :], self.own[:, b + 3 :])
        self.assertTrue((clip.wave[:, a : b + 6] == 5).all())

    def test_the_whole_word_is_used_when_the_new_sound_is_not_heard(self) -> None:
        heard = mock.patch.object(Engine, "_heard", side_effect=lambda take, change, p: 0.9 if change is self.word else 0.1)
        with heard, mock.patch.object(Engine, "_ways", return_value=(self.sound, self.word)):
            self.engine.fix(self.take, [self.p], 0)
        self.assertIs(self.take.changes[self.p], self.word)

    def test_the_word_plays_whole_and_later_words_move_along(self) -> None:
        with mock.patch.object(Engine, "_ways", return_value=(self.sound, self.word)), \
                mock.patch.object(Engine, "_heard", return_value=0.8):
            mine, fixed = self.engine.as_said(self.take).words, self.engine.fix(self.take, [self.p], 0).words
        longer = 6 * HOP / 22050
        self.assertEqual((mine[1]["start"], mine[1]["end"]), (0.3, 0.7))
        self.assertAlmostEqual(fixed[1]["end"], 0.7 + longer, places=2)
        self.assertAlmostEqual(fixed[3]["start"], 0.9 + longer, places=2)
        self.assertTrue(fixed[1]["syllables"][0]["target"])

    def test_a_word_keeps_its_length(self) -> None:
        old, new = blend.pace([(0.2, 0.5), (0.5, 0.9)], [0.45, 0.2], 1.2)
        self.assertAlmostEqual(float(np.interp(0.5, old, new) - np.interp(0.2, old, new)), 0.45)
        self.assertAlmostEqual(float(np.interp(0.9, old, new) - np.interp(0.5, old, new)), 0.24)  # not squeezed further

    def test_new_words_are_as_loud_as_the_words_they_replace(self) -> None:
        noise = np.random.default_rng(1)
        take = noise.normal(-2, 0.2, (80, 200))
        take[:, :20] -= 6  # the empty room before the first word
        new = noise.normal(-5, 0.2, (80, 60))  # much too quiet
        new[:, :10] -= 20  # and silent between the words, with no room to hear
        made = blend.join(take, blend.suit(new, slice(10, 50), take[:, 80:120], take), 80, 120, 10, 50)
        self.assertEqual(made.shape, (80, 200))
        self.assertAlmostEqual(float(made[:, 80:120].mean()), float(take[:, 80:120].mean()), delta=0.3)
        self.assertGreater(float(blend.suit(new, slice(10, 50), take[:, 80:120], take)[:, :10].mean()), -11)
        np.testing.assert_allclose(made[:, 130:], take[:, 130:], rtol=1e-5)
        np.testing.assert_allclose(made[:, :70], take[:, :70], rtol=1e-5)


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

    def test_audio_is_made_in_pieces_the_mac_chip_accepts(self) -> None:
        for frames in (1, 72, 73, 300, 862):
            made = pieces(frames)
            self.assertEqual([i for a, b, _, _ in made for i in range(a, b)], list(range(frames)))
            for start, end, first, last in made:
                self.assertLess(2 * HOP * (last - first), 1 << 16)
                self.assertTrue(first == 0 or start - first >= AIR)
                self.assertTrue(last == frames or last - end >= AIR)


class FakeEngine:
    def __init__(self) -> None:
        self.fixed: list[int | None] = []

    def do(self, job):
        return job(self)

    def listen(self, wave_: np.ndarray, rate: int, text: str):
        if text == "something else":
            raise NotTheSentence("something else")
        if "Willonsky" in text:
            raise sounds.UnknownWord("Willonsky")
        found = [Pattern(1, 0, "θ", "f", 9.0), Pattern(3, 1, "ɛ", "æ", 5.0)]
        return mock.Mock(text=text, found=found, wave=np.zeros(2205, np.float32))

    def as_said(self, take):
        return mock.Mock(wave=np.zeros(2205, np.float32), words=[{"text": "think"}])

    def fix(self, take, found, which):
        self.fixed.append(which)
        return mock.Mock(wave=np.zeros(2205, np.float32), words=[{"text": "think"}])

    def compare(self, first, again, pattern) -> dict:
        return {"before": 0.1, "now": 0.8}


class Now:
    """runs each job at once"""

    def submit(self, job, *args):
        done: Future = Future()
        try:
            done.set_result(job(*args))
        except Exception as exc:  # handed to whoever waits, as a real pool does
            done.set_exception(exc)
        return done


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
        for name, value in (("host", host), ("_worker", Now())):
            patch = mock.patch.object(server, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.web = server.app.test_client()

    def record(self, text: str, seconds: float = 1.0):
        return self.web.post("/takes", data={"text": text, "audio": (_wav(seconds), "take.wav")})

    def test_a_take_comes_back_with_its_patterns_and_the_first_is_made_first(self) -> None:
        body = self.record(TEXT).get_json()
        self.assertEqual(body["found"], ["think", "pencil"])
        self.assertEqual(self.engine.fixed, [0, 1, None])
        for clip in ("take", "0", "1", "full"):
            self.assertEqual(self.web.get(f"/takes/{body['id']}/{clip}.wav").mimetype, "audio/wav")
        self.assertEqual(self.web.get(f"/takes/{body['id']}/0.json").get_json()["words"], [{"text": "think"}])

    def test_a_second_try_is_compared_and_can_be_heard(self) -> None:
        key = self.record(TEXT).get_json()["id"]
        body = self.web.post(f"/takes/{key}/tries/0", data={"audio": (_wav(), "take.wav")}).get_json()
        self.assertGreater(body["now"], body["before"])
        self.assertEqual(self.web.get(f"/takes/{key}/{body['clip']}.wav").status_code, 200)

    def test_a_take_that_cannot_be_used_says_why(self) -> None:
        for text, seconds, code in (("something else", 1, "not_the_sentence"), (TEXT, 0.1, "length"),
                                    ("My name is Willonsky", 1, "unknown_word")):
            answer = self.record(text, seconds)
            self.assertEqual((answer.status_code, answer.get_json()["error"]), (422, code))
        self.assertEqual(self.web.post("/takes", data={"text": TEXT}).get_json()["error"], "no_audio")

    def test_sounds_are_saved_only_when_a_folder_is_named(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            self.record(TEXT)
            self.assertEqual(list(Path(folder).iterdir()), [])
            with mock.patch.object(server, "KEEP_IN", folder):
                self.record(TEXT)
            self.assertEqual(len(list(Path(folder).iterdir())), 5)

    def test_the_last_answer_is_kept(self) -> None:
        with mock.patch.object(server, "ANSWERS", mock.MagicMock()) as file:
            self.assertEqual(self.web.post("/answers", json={"helped": "Yes", "text": "wow"}).status_code, 200)
        line = file.open.return_value.__enter__.return_value.write.call_args.args[0]
        self.assertEqual((json.loads(line)["helped"], json.loads(line)["text"]), ("Yes", "wow"))


if __name__ == "__main__":
    unittest.main()
