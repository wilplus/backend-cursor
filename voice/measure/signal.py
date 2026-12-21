"""Read a wav and measure pitch, intensity and duration."""
from __future__ import annotations

import wave
from pathlib import Path

import numpy as np


def read_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as handle:
        rate = handle.getframerate()
        frames = handle.readframes(handle.getnframes())
        width = handle.getsampwidth()
    if width != 2:
        raise ValueError("expected 16-bit wav")
    audio = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    return audio, rate


def write_wav(path: Path, audio: np.ndarray, rate: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    clipped = np.clip(audio, -1.0, 1.0)
    pcm = (clipped * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(pcm.tobytes())


def snr_db(audio: np.ndarray) -> float:
    if audio.size == 0:
        return 0.0
    level = np.abs(audio.astype(np.float64))
    floor = float(np.percentile(level, 10)) or 1e-6
    peak = float(np.percentile(level, 90)) or 1e-6
    return 20.0 * np.log10(peak / floor)


def frame_pitch_hz(audio: np.ndarray, rate: int) -> np.ndarray:
    try:
        import parselmouth
    except ImportError:
        return _autocorr_pitch(audio, rate)
    sound = parselmouth.Sound(audio.astype(np.float64), sampling_frequency=rate)
    pitch = sound.to_pitch()
    values = pitch.selected_array["frequency"]
    return np.array([value if value > 0 else np.nan for value in values], dtype=np.float64)


def _autocorr_pitch(audio: np.ndarray, rate: int) -> np.ndarray:
    hop = max(rate // 100, 1)
    window = max(rate // 40, hop)
    out = []
    for start in range(0, max(len(audio) - window, 1), hop):
        frame = audio[start:start + window]
        out.append(_frame_hz(frame, rate))
    return np.array(out, dtype=np.float64)


def _frame_hz(frame: np.ndarray, rate: int) -> float:
    if frame.size < 8 or float(np.max(np.abs(frame))) < 0.01:
        return float("nan")
    corr = np.correlate(frame, frame, mode="full")[frame.size - 1:]
    min_lag = max(rate // 400, 1)
    max_lag = min(rate // 70, corr.size - 1)
    if max_lag <= min_lag:
        return float("nan")
    lag = int(np.argmax(corr[min_lag:max_lag]) + min_lag)
    return float(rate / lag) if lag else float("nan")


def median_pitch(pitch: np.ndarray) -> float:
    voiced = pitch[np.isfinite(pitch)]
    if voiced.size == 0:
        return 0.0
    return float(np.median(voiced))


def hz_to_st(hz: float, median: float) -> float:
    if hz <= 0 or median <= 0:
        return 0.0
    return float(12.0 * np.log2(hz / median))
