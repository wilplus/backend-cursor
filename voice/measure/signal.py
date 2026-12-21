"""Pitch, intensity and duration from Praat."""

from __future__ import annotations

import math

import numpy as np
import parselmouth

from voice.settings import load

MEASURE_VERSION = "voice-1"


def _pitch_bounds(sound: parselmouth.Sound) -> tuple[float, float]:
    pitch = sound.to_pitch_ac(time_step=0.01, pitch_floor=60, pitch_ceiling=500)
    values = pitch.selected_array["frequency"]
    voiced = values[values > 0]
    if len(voiced) == 0:
        return 60.0, 300.0
    median = float(np.median(voiced))
    if median < 150:
        return 60.0, 300.0
    return 100.0, 500.0


def measure_wav(path: str) -> dict:
    sound = parselmouth.Sound(path)
    floor, ceiling = _pitch_bounds(sound)
    pitch = sound.to_pitch_ac(time_step=0.01, pitch_floor=floor, pitch_ceiling=ceiling)
    intensity = sound.to_intensity()
    freqs = pitch.selected_array["frequency"]
    times = pitch.xs()
    voiced = freqs[freqs > 0]
    median_hz = float(np.median(voiced)) if len(voiced) else 0.0
    points = []
    for time, hz in zip(times, freqs):
        if hz <= 0 or median_hz <= 0:
            continue
        semitones = 12 * math.log2(hz / median_hz)
        points.append(
            {
                "time": float(time),
                "semitones": float(semitones),
                "intensity": float(intensity.get_value(time) or 0.0),
            }
        )
    return {
        "measure_version": load().get("measure_version", MEASURE_VERSION),
        "median_hz": median_hz,
        "duration": float(sound.duration),
        "points": points,
    }


def prominence(duration_z: float, pitch_z: float, intensity_z: float) -> float:
    return 0.4 * duration_z + 0.4 * pitch_z + 0.2 * intensity_z
