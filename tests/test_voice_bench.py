"""
STORY    As the founder, I want one recording to become an analysis and a
         clip offline, so that I can listen before the chat uses the worker.
OUTCOME
  O1  The bench writes analysis.json. A draft sentence is never treated as
      approved.
  O2  A quiet or unalignable recording is named too_noisy or
      alignment_failed, and no pattern is chosen.
PROVES   O1 -> test_the_bench_writes_analysis_for_a_draft_sentence
         O2 -> test_an_unalignable_tone_is_alignment_failed
WHY      The accent loop stays off the chat until this offline proof can run.
"""
import json
import wave
from pathlib import Path

import pytest

pytest.importorskip("numpy")

from bench.run import main
from voice.content import approved_sentences, sentence_by_id


def _tone(path: Path) -> None:
    rate = 16000
    frames = bytearray()
    for index in range(rate):
        sample = 8000 if (index // 40) % 2 == 0 else -8000
        frames += int(sample).to_bytes(2, "little", signed=True)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(bytes(frames))


def test_the_bench_writes_analysis_for_a_draft_sentence(tmp_path):
    audio = tmp_path / "in.wav"
    _tone(audio)
    out = tmp_path / "out"
    assert main([
        "--audio", str(audio),
        "--sentence-id", "ws_01",
        "--variant", "contrast",
        "--out", str(out),
    ]) == 0
    analysis = json.loads((out / "analysis.json").read_text(encoding="utf-8"))
    assert analysis["sentence_id"] == "ws_01"
    assert sentence_by_id("ws_01")["status"] == "draft"
    assert approved_sentences() == []
    assert (out / "listening_sheet.csv").is_file()


def test_an_unalignable_tone_is_alignment_failed(tmp_path):
    audio = tmp_path / "in.wav"
    _tone(audio)
    out = tmp_path / "out"
    main([
        "--audio", str(audio),
        "--sentence-id", "ws_01",
        "--out", str(out),
    ])
    analysis = json.loads((out / "analysis.json").read_text(encoding="utf-8"))
    assert analysis["status"] in {"alignment_failed", "too_noisy"}
    assert analysis.get("chosen") is None
