"""The drill on your own computer: http://localhost:8600. Nothing leaves the machine.

Recordings and clips live in memory only and go when the program stops. The
one file it writes is the answer to the last question (`drill-answers.jsonl`).
Only when DRILL_KEEP names a folder, recordings and clips are saved there too.
"""

from __future__ import annotations

import io
import json
import os
import threading
import time
import uuid
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from flask import Flask, Response, abort, jsonify, request, send_from_directory

HERE = Path(__file__).resolve().parent
ANSWERS = Path(os.getenv("DRILL_ANSWERS") or "drill-answers.jsonl")
KEEP_IN = os.getenv("DRILL_KEEP")
READY = os.getenv("DRILL_READY")  # a file that says: everything is downloaded, later starts need no internet
SENTENCES = json.loads((HERE / "sentences.json").read_text(encoding="utf-8"))
READ = "Today I want to hear my own voice at its best. I read this slowly and clearly, the way I talk to a good friend. Then I will learn one small sound at a time."
LONGEST = 120  # seconds. The page never stops a recording by itself; this only protects the memory.
KEEP = 20  # takes and voices held in memory

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024
# One job at a time in each: the next clips are made in one, and the person is heard in the other, without waiting.
_making = ThreadPoolExecutor(max_workers=1)
_hearing = ThreadPoolExecutor(max_workers=1)


@dataclass
class Session:
    take: Any
    person: Any
    clips: dict[str, Future] = field(default_factory=dict)


class Host:
    """Loads the models once, in the background, the first time anyone asks."""

    def __init__(self) -> None:
        self.engine: Any = None
        self.lock = threading.Lock()
        self.one_load = threading.Lock()
        self.loading: Future | None = None
        self.sessions: OrderedDict[str, Session] = OrderedDict()
        self.voices: OrderedDict[str, Any] = OrderedDict()

    def _load(self) -> Any:
        from drill.engine import Engine

        with self.one_load:
            if self.engine is None:
                self.engine = Engine()
                if READY:
                    Path(READY).touch()
        return self.engine

    def warm(self) -> bool:
        with self.lock:
            if self.loading is None or (self.loading.done() and self.loading.exception()):
                self.loading = _making.submit(self._load)
        return self.engine is not None

    def hear(self, job: Any) -> Any:
        self.warm()
        return _hearing.submit(lambda: self._load().do(job)).result()

    def make(self, job: Any) -> Future:
        return _making.submit(lambda: self._load().do(job))

    @staticmethod
    def keep(shelf: OrderedDict[str, Any], thing: Any) -> str:
        key = uuid.uuid4().hex
        shelf[key] = thing
        while len(shelf) > KEEP:
            shelf.popitem(last=False)
        return key


host = Host()


class BadTake(ValueError):
    pass


def read_wave() -> tuple[np.ndarray, int]:
    import soundfile as sf

    upload = request.files.get("audio")
    if upload is None:
        raise BadTake("no_audio")
    try:
        wave, rate = sf.read(io.BytesIO(upload.read()), dtype="float32", always_2d=True)
    except (sf.LibsndfileError, RuntimeError) as exc:
        raise BadTake("no_audio") from exc
    if not 0.4 * rate <= len(wave) <= LONGEST * rate:
        raise BadTake("length")
    return wave.mean(1), int(rate)


def ask(job: Any) -> Any:
    """Run a job that listens to a person, and say in one word why a recording cannot be used."""
    from drill.engine import NotTheSentence
    from drill.sounds import UnknownWord

    try:
        return host.hear(job)
    except UnknownWord as exc:
        raise BadTake(f"unknown_word:{exc}") from exc
    except NotTheSentence as exc:
        raise BadTake("not_the_sentence") from exc


@app.errorhandler(BadTake)
def bad_take(exc: BadTake) -> tuple[Response, int]:
    code, _, word = str(exc).partition(":")
    return jsonify(error=code, word=word), 422


@app.get("/")
def page() -> Response:
    return send_from_directory(HERE, "page.html")


@app.get("/warm")
def warm() -> Response:
    """The page asks this when it opens, so the models load while the person reads."""
    return jsonify(ready=host.warm(), sentences=SENTENCES, read=READ, known=request.args.get("voice", "") in host.voices)


def keep(name: str, wave: np.ndarray, rate: int | None = None) -> None:
    """For the founder's own tests: a copy of the sound in the chosen folder. It never stops the drill."""
    if not KEEP_IN:
        return
    import soundfile as sf

    from drill.voice import RATE

    folder = Path(KEEP_IN).expanduser()
    try:
        folder.mkdir(parents=True, exist_ok=True)
        sf.write(folder / f"{name[:80].strip()}.wav", np.clip(wave, -1, 1), rate or RATE, subtype="PCM_16")
    except (OSError, sf.LibsndfileError) as exc:
        print(f"[drill] could not save a sound: {exc}", flush=True)


def _ready(thing: Any) -> Future:
    done: Future = Future()
    done.set_result(thing)
    return done


def _found(shelf: OrderedDict[str, Any], key: str) -> Any:
    if key not in shelf:
        abort(404)
    return shelf[key]


@app.post("/voices")
def new_voice() -> Response:
    """The person reads a short text once, so everything after it can be said in their voice."""
    wave, rate = read_wave()

    ask(lambda e: e.listen(wave, rate, READ))
    person = host.make(lambda e: e.person(wave, rate)).result()
    keep(f"{time.strftime('%H-%M-%S')} your voice", wave, rate)
    return jsonify(id=host.keep(host.voices, person))


def _lesson(e: Any, session: Session, i: int) -> dict:
    from drill.engine import CannotSay

    take = session.take
    p = take.found[i]
    try:
        made = e.learn(take, session.person, p)
    except CannotSay:
        return {}  # no sound: the page goes on with the next one
    keep(f"{time.strftime('%H-%M-%S')} {i + 1} {take.text.split()[p.word]}", made.wave)
    return {"wave": made.wave, "steps": made.steps}


def _found_words(session: Session, first: int) -> list[dict]:
    """The words to practise, for the page. The person's own word is there at once: it needs no voice."""
    from drill.engine import Engine, shown

    take, out = session.take, []
    for i, p in enumerate(take.found[first:], first):
        mine, name = Engine.mine(take, session.clips["take"].result()["wave"], p), f"{i}-you"
        session.clips[name] = _ready({"wave": mine.wave})
        keep(f"{time.strftime('%H-%M-%S')} {i + 1} {take.text.split()[p.word]} - you", mine.wave)
        out.append({**shown(take.text, take.rows, p), "mine": {"clip": name, "steps": mine.steps}})
    return out


@app.post("/takes")
def new_take() -> Response:
    from drill.engine import LONG, RATE, WHOLE, Engine, even
    from drill.sounds import SMALL, guessed

    person = _found(host.voices, request.form.get("voice", ""))
    wave, rate = read_wave()
    text = request.form.get("text", "")[:300]
    take = ask(lambda e: e.listen(wave, rate, text))
    session, found, stamp = Session(take, person), take.found, time.strftime("%H-%M-%S")
    session.clips["take"] = _ready({"wave": even(take.wave, RATE, take.times), "steps": Engine.words(take.times)})
    keep(f"{stamp} 0 your take - {take.text}", take.wave)

    def whole(e: Any) -> dict:
        e.say(take, person, [WHOLE])
        keep(f"{stamp} 9 whole sentence", take.said[WHOLE])
        times = e.when(take.said[WHOLE], take.rows)
        return {"wave": even(take.said[WHOLE], RATE, times), "steps": e.words(times)}

    # The first lesson alone, so it is there soon. All the rest is said in one go while the person practises.
    for i in range(len(found)):
        if i == 1:
            # A long sentence takes long, so then the words do not wait for it.
            rest = [*dict.fromkeys(p.word for p in found), *([WHOLE] if len(take.rows) <= LONG else [])]
            host.make(lambda e: e.say(take, person, rest))
        session.clips[str(i)] = host.make(lambda e, i=i: _lesson(e, session, i))
    session.clips["whole"] = host.make(whole)
    names = guessed(take.text)
    return jsonify(
        id=host.keep(host.sessions, session),
        words=[{"text": w, "pick": w.lower() not in SMALL and k not in names} for k, w in enumerate(take.text.split())],
        found=_found_words(session, 0),
    )


@app.post("/takes/<key>/words/<int:word>")
def pick_word(key: str, word: int) -> Response:
    """The ear misses things, so the person can pick a word too."""
    from drill.ear import weakest

    session = _found(host.sessions, key)
    take = session.take
    first = len(take.found)
    take.found += weakest(take.score, take.text, word)
    for i in range(first, len(take.found)):
        session.clips[str(i)] = host.make(lambda e, i=i: _lesson(e, session, i))
    return jsonify(found=_found_words(session, first))


def _clip(key: str, which: str) -> dict:
    """Waits until the clip is made."""
    return _found(_found(host.sessions, key).clips, which).result()


@app.get("/takes/<key>/<which>.json")
def about(key: str, which: str) -> Response:
    """What is playing when."""
    made = _clip(key, which)
    return jsonify(ok="wave" in made, steps=made.get("steps", []))


@app.get("/takes/<key>/<which>.wav")
def audio(key: str, which: str) -> Response:
    import soundfile as sf

    from drill.engine import RATE, matched

    out = io.BytesIO()
    made = _clip(key, which)
    if "wave" not in made:
        abort(404)
    sf.write(out, matched(made["wave"]), RATE, format="WAV", subtype="PCM_16")
    return Response(out.getvalue(), mimetype="audio/wav")


def _tried(session: Session, tried: Any, steps: list, **more: Any) -> Response:
    from drill.engine import RATE, even

    name = f"try-{uuid.uuid4().hex[:8]}"
    session.clips[name] = _ready({"wave": even(tried.wave, RATE, tried.times), "steps": steps})
    keep(f"{time.strftime('%H-%M-%S')} {name}", tried.wave)
    return jsonify(clip=name, **more)


@app.post("/takes/<key>/tries/<int:which>")
def try_word(key: str, which: int) -> Response:
    """The person says only the word."""
    session = _found(host.sessions, key)
    if which >= len(session.take.found):
        abort(404)
    wave, rate = read_wave()
    tried, close = ask(lambda e: e.again(session.take, wave, rate, session.take.found[which]))
    return _tried(session, tried, **close)


@app.post("/takes/<key>/tries/whole")
def try_whole(key: str) -> Response:
    from drill.engine import Engine

    session = _found(host.sessions, key)
    wave, rate = read_wave()
    tried = ask(lambda e: e.listen(wave, rate, session.take.text))
    return _tried(session, tried, Engine.words(tried.times))


@app.post("/answers")
def answer() -> Response:
    body = request.get_json(silent=True) or {}
    line = {"at": int(time.time()), "helped": str(body.get("helped", ""))[:20], "text": str(body.get("text", ""))[:2000]}
    with ANSWERS.open("a", encoding="utf-8") as f:
        f.write(json.dumps(line, ensure_ascii=False) + "\n")
    return jsonify(ok=True)


if __name__ == "__main__":
    print("Open http://localhost:8600 (the first start downloads about 4 GB)", flush=True)
    host.warm()
    app.run(host="127.0.0.1", port=int(os.getenv("PORT") or 8600), threaded=True)
