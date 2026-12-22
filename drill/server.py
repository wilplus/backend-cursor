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
SENTENCES = json.loads((HERE / "sentences.json").read_text(encoding="utf-8"))
MAX_SECONDS = 12
KEEP = 20  # takes held in memory

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 * 1024
_worker = ThreadPoolExecutor(max_workers=1)  # one model, one job at a time, in order


@dataclass
class Session:
    take: Any
    clips: dict[str, Future] = field(default_factory=dict)


class Host:
    """Loads the models once, in the background, the first time anyone asks."""

    def __init__(self) -> None:
        self.engine: Any = None
        self.lock = threading.Lock()
        self.loading: Future | None = None
        self.sessions: OrderedDict[str, Session] = OrderedDict()

    def _load(self) -> Any:
        from drill.engine import Engine

        self.engine = self.engine or Engine()
        return self.engine

    def warm(self) -> bool:
        with self.lock:
            if self.loading is None or (self.loading.done() and self.loading.exception()):
                self.loading = _worker.submit(self._load)
        return self.engine is not None

    def run(self, job: Any) -> Any:
        self.warm()
        return _worker.submit(lambda: self._load().do(job)).result()

    def later(self, job: Any) -> Future:
        return _worker.submit(lambda: self._load().do(job))

    def keep(self, session: Session) -> str:
        key = uuid.uuid4().hex
        self.sessions[key] = session
        while len(self.sessions) > KEEP:
            self.sessions.popitem(last=False)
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
    if not 0.4 * rate <= len(wave) <= MAX_SECONDS * rate:
        raise BadTake("length")
    return wave.mean(1), int(rate)


def listen(text: str) -> Any:
    from drill.engine import NotTheSentence
    from drill.sounds import UnknownWord

    wave, rate = read_wave()
    try:
        return host.run(lambda e: e.listen(wave, rate, text))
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
    return jsonify(ready=host.warm(), sentences=SENTENCES)


def keep(name: str, wave: np.ndarray) -> None:
    """For the founder's own tests: a copy of the sound in the chosen folder."""
    if not KEEP_IN:
        return
    import soundfile as sf

    from drill.voice import RATE

    folder = Path(KEEP_IN).expanduser()
    folder.mkdir(parents=True, exist_ok=True)
    sf.write(folder / f"{name}.wav", np.clip(wave, -1, 1), RATE, subtype="PCM_16")


@app.post("/takes")
def new_take() -> Response:
    take = listen(request.form.get("text", "")[:200])
    session = Session(take)
    found, words = take.found, take.text.split()
    stamp = time.strftime("%H-%M-%S")
    keep(f"{stamp} 0 recording - {take.text}", take.wave)

    def make(which: str, name: str, job: Any) -> None:
        def run(e: Any) -> Any:
            clip = job(e)
            keep(f"{stamp} {name}", clip.wave)
            return clip

        session.clips[which] = host.later(run)

    make("take", "1 your take", lambda e: e.as_said(take))
    # Pattern 1 first; the others are made while the person practises.
    for i, p in enumerate(found):
        make(str(i), f"2 fixed {words[p.word]}", lambda e, i=i: e.fix(take, found, i))
    if found:
        make("full", "3 all fixed", lambda e: e.fix(take, found, None))
    return jsonify(id=host.keep(session), text=take.text, found=[words[p.word] for p in found])


def _session(key: str) -> Session:
    session = host.sessions.get(key)
    if session is None:
        abort(404)
    return session


@app.get("/takes/<key>/<which>.json")
def about(key: str, which: str) -> Response:
    """Waits until the clip is made, then says where every word and syllable is."""
    clip = _session(key).clips.get(which)
    if clip is None:
        abort(404)
    return jsonify(words=getattr(clip.result(), "words", []))


@app.get("/takes/<key>/<which>.wav")
def audio(key: str, which: str) -> Response:
    import soundfile as sf

    from drill.voice import RATE

    clip = _session(key).clips.get(which)
    if clip is None:
        abort(404)
    made = clip.result()
    out = io.BytesIO()
    sf.write(out, np.clip(getattr(made, "wave", made), -1, 1), RATE, format="WAV", subtype="PCM_16")
    return Response(out.getvalue(), mimetype="audio/wav")


@app.post("/takes/<key>/tries/<int:which>")
def try_again(key: str, which: int) -> Response:
    session = _session(key)
    if which >= len(session.take.found):
        abort(404)
    again = listen(session.take.text)
    pattern = session.take.found[which]
    name = f"try-{uuid.uuid4().hex[:8]}"
    done: Future = Future()
    done.set_result(again.wave)
    session.clips[name] = done
    return jsonify(clip=name, **host.run(lambda e: e.compare(session.take, again, pattern)))


@app.post("/answers")
def answer() -> Response:
    body = request.get_json(silent=True) or {}
    line = {"at": int(time.time()), "helped": str(body.get("helped", ""))[:20], "text": str(body.get("text", ""))[:2000]}
    with ANSWERS.open("a", encoding="utf-8") as f:
        f.write(json.dumps(line, ensure_ascii=False) + "\n")
    return jsonify(ok=True)


if __name__ == "__main__":
    print("Open http://localhost:8600 (the first start downloads about 3.5 GB)", flush=True)
    app.run(host="127.0.0.1", port=int(os.getenv("PORT") or 8600), threaded=True)
