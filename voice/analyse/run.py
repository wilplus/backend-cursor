"""One recording in, analysis out."""
from __future__ import annotations

from pathlib import Path

from voice.analyse.align import align_sentence
from voice.analyse.detect import analyse_words
from voice.config import load_config
from voice.content import sentence_by_id
from voice.measure.clean import clean_wav
from voice.measure.signal import read_wav, snr_db


def run_analysis(audio_path: Path, sentence_id: str, out_dir: Path) -> dict:
    config = load_config()
    sentence = sentence_by_id(sentence_id)
    if sentence is None:
        return {"status": "unknown_sentence", "sentence_id": sentence_id}
    cleaned = clean_wav(audio_path, out_dir / "steps" / "clean.wav", int(config["sample_rate"]))
    audio, rate = read_wav(cleaned)
    noise = snr_db(audio)
    if noise < float(config["noise_snr_db"]):
        return {"status": "too_noisy", "snr_db": noise, "sentence_id": sentence_id}
    aligned = align_sentence(cleaned, str(sentence["text"]), out_dir / "align")
    if not aligned["ok"]:
        return {
            "status": "alignment_failed",
            "snr_db": noise,
            "sentence_id": sentence_id,
            "text": sentence["text"],
        }
    measured = analyse_words(audio, rate, aligned["words"], sentence, config)
    return {
        "status": "ok",
        "snr_db": noise,
        "sentence_id": sentence_id,
        "text": sentence["text"],
        "sentence_status": sentence.get("status"),
        **measured,
    }
