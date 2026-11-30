"""Spike finder, features, and the v0 onset baseline.

v0 reuses the librosa onsets in ``bowlinger.pipeline.audio``. A louder spike is
more likely a hit. Later versions replace only the probability function.
"""

from __future__ import annotations

import time
from pathlib import Path

import librosa
import numpy as np

from bowlinger.audioai import CLASSES, FEATURE_NAMES, UNCERTAIN_MARGIN, UNCERTAIN_TOP
from bowlinger.media import load_audio
from bowlinger.pipeline.audio import inspect_audio

WINDOW_S = 0.08


def load_samples(path: Path) -> tuple[np.ndarray, int] | None:
    """Video sessions use the existing decoder. A bare WAV or MP3 is accepted too."""
    try:
        loaded = load_audio(path)
    except RuntimeError:
        loaded = None
    if loaded is not None:
        return loaded
    import subprocess

    proc = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", "22050", "-f", "f32le", "pipe:1"],
        check=False,
        capture_output=True,
    )
    if proc.returncode != 0 or not proc.stdout:
        return None
    samples = np.frombuffer(proc.stdout, dtype=np.float32).copy()
    if samples.size == 0:
        return None
    return samples, 22050


def _merge_times(times: list[float], loudness_at, gap_s: float = 0.03) -> list[float]:
    ordered = sorted(times)
    kept: list[float] = []
    for time_s in ordered:
        if not kept or time_s - kept[-1] > gap_s:
            kept.append(time_s)
            continue
        if loudness_at(time_s) > loudness_at(kept[-1]):
            kept[-1] = time_s
    return kept


def _window(samples: np.ndarray, sample_rate: int, time_s: float) -> np.ndarray:
    centre = int(time_s * sample_rate)
    half = int(WINDOW_S * sample_rate)
    start = max(0, centre - half)
    end = min(samples.size, centre + half)
    clip = samples[start:end]
    if clip.size < 8:
        clip = np.zeros(8, dtype=np.float32)
    return clip.astype(np.float32)


def features_at(samples: np.ndarray, sample_rate: int, time_s: float) -> dict[str, float]:
    clip = _window(samples, sample_rate, time_s)
    peak = float(np.max(np.abs(clip)))
    rms = float(np.sqrt(np.mean(np.square(clip))))
    envelope = np.abs(clip)
    peak_index = int(np.argmax(envelope))
    attack = peak_index / max(1, envelope.size)
    after = envelope[peak_index:]
    decay = float(after[-1] / (peak + 1e-8)) if after.size else 0.0
    spectrum = np.abs(np.fft.rfft(clip))
    split = max(1, spectrum.size // 2)
    high = float(np.sum(spectrum[split:]) / (np.sum(spectrum) + 1e-8))
    centroid = librosa.feature.spectral_centroid(y=clip, sr=sample_rate)
    bandwidth = librosa.feature.spectral_bandwidth(y=clip, sr=sample_rate)
    mfcc = librosa.feature.mfcc(y=clip, sr=sample_rate, n_mfcc=13)
    values = {
        "peak_loudness": peak,
        "rms": rms,
        "attack": float(attack),
        "decay": float(decay),
        "high_freq_energy": high,
        "spectral_centroid": float(np.mean(centroid)),
        "spectral_bandwidth": float(np.mean(bandwidth)),
    }
    for index, row in enumerate(mfcc, start=1):
        values[f"mfcc_{index:02d}"] = float(np.mean(row))
    return {name: float(values[name]) for name in FEATURE_NAMES}


def find_spikes(samples: np.ndarray, sample_rate: int) -> list[dict]:
    """Onsets plus energy peaks. Nearby spikes collapse to the louder one."""
    inspected = inspect_audio_from_samples(samples, sample_rate)
    hop = 256
    rms = librosa.feature.rms(y=samples, frame_length=1024, hop_length=hop)[0]
    frame_times = librosa.frames_to_time(np.arange(rms.size), sr=sample_rate, hop_length=hop)
    threshold = float(np.percentile(rms, 40)) if rms.size else 0.0
    threshold = max(threshold, 1e-4)
    energy = []
    for index in range(1, rms.size - 1):
        if rms[index] >= rms[index - 1] and rms[index] >= rms[index + 1] and rms[index] >= threshold:
            energy.append(float(frame_times[index]))

    def loudness_at(time_s: float) -> float:
        return features_at(samples, sample_rate, time_s)["peak_loudness"]

    times = _merge_times(list(inspected) + energy, loudness_at)
    spikes = []
    for index, time_s in enumerate(times):
        feats = features_at(samples, sample_rate, time_s)
        spikes.append(
            {
                "id": f"s{index:04d}",
                "time_ms": int(round(time_s * 1000)),
                "loudness": round(feats["peak_loudness"], 6),
                "features": {name: round(feats[name], 6) for name in FEATURE_NAMES},
            }
        )
    return spikes


def inspect_audio_from_samples(samples: np.ndarray, sample_rate: int) -> list[float]:
    if samples.size == 0:
        return []
    rms = float(np.sqrt(np.mean(np.square(samples))))
    if rms <= 0.005:
        return []
    onsets = librosa.onset.onset_detect(y=samples, sr=sample_rate, units="time")
    return [float(value) for value in onsets]


def v0_probabilities(features: dict[str, float]) -> dict[str, float]:
    """Onset baseline. Louder spikes lean HIT. The five classes sum to 1."""
    loud = float(features.get("peak_loudness") or 0.0)
    hit = 1.0 / (1.0 + np.exp(-(loud - 0.15) * 10.0))
    hit = float(np.clip(hit, 0.02, 0.98))
    rest = 1.0 - hit
    raw = {
        "HIT": hit * 0.8,
        "EDGE": rest * 0.08,
        "PAD": rest * 0.07,
        "BOUNCE": rest * 0.05,
        "NOT_A_HIT": hit * 0.2 + rest * 0.8,
    }
    total = sum(raw.values())
    return {name: raw[name] / total for name in CLASSES}


def decide(probabilities: dict[str, float]) -> tuple[str, bool]:
    ordered = sorted(probabilities.items(), key=lambda item: item[1], reverse=True)
    top_name, top = ordered[0]
    second = ordered[1][1]
    uncertain = top < UNCERTAIN_TOP or (top - second) < UNCERTAIN_MARGIN
    return ("UNCERTAIN" if uncertain else top_name), uncertain


def score_spikes(spikes: list[dict], probability_fn) -> list[dict]:
    scored = []
    for spike in spikes:
        probabilities = probability_fn(spike["features"])
        label, uncertain = decide(probabilities)
        scored.append(
            {
                **spike,
                "probabilities": {name: round(probabilities[name], 6) for name in CLASSES},
                "prediction": label,
                "uncertain": uncertain,
            }
        )
    return scored


def probability_fn_for(settings, version: str | None = None):
    from bowlinger.audioai.store import live_version, load_model

    chosen = version or live_version(settings)
    if chosen == "v0":
        return v0_probabilities, "v0"
    model = load_model(settings, chosen)
    if model is None:
        return v0_probabilities, "v0"

    def predict(features: dict[str, float]) -> dict[str, float]:
        row = np.array([[features[name] for name in FEATURE_NAMES]], dtype=np.float64)
        probabilities = model.predict_proba(row)[0]
        classes = list(model.classes_)
        raw = {name: 0.0 for name in CLASSES}
        for name, value in zip(classes, probabilities):
            if name in raw:
                raw[name] = float(value)
        total = sum(raw.values()) or 1.0
        return {name: raw[name] / total for name in CLASSES}

    return predict, chosen


def score_file(path: Path, settings, version: str | None = None) -> dict:
    started = time.perf_counter()
    loaded = load_samples(path)
    if loaded is None:
        return {
            "ok": True,
            "model_version": version or "v0",
            "seconds": 0.0,
            "spikes": [],
            "note": "No audio track",
        }
    samples, sample_rate = loaded
    spikes = find_spikes(samples, sample_rate)
    probability_fn, used = probability_fn_for(settings, version)
    scored = score_spikes(spikes, probability_fn)
    return {
        "ok": True,
        "model_version": used,
        "seconds": round(time.perf_counter() - started, 3),
        "spikes": scored,
    }


def baseline_onsets(path: Path) -> dict:
    """The existing video-pipeline helper, kept as the v0 description."""
    return inspect_audio(path)
