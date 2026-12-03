"""Run the analysis job for one session.

GB stores a readable-video result. Later goals add fields to the same dict.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from bowlinger import __version__
from bowlinger.config import Settings
from bowlinger.db import get_session, set_session_progress, set_session_status
from bowlinger.media import probe
from bowlinger.pipeline.areas import (
    apply_marks,
    attach_delivery_rules,
    box_from_center,
    clip_result_to_box,
    empty_geometry,
    lock_stump_box,
)
from bowlinger.pipeline.audio import inspect_audio
from bowlinger.pipeline.deliveries import build_deliveries
from bowlinger.pipeline.detect import scan_video
from bowlinger.pipeline.footage import analyze_footage, footage_texture
from bowlinger.pipeline.preanalysis import summarise
from bowlinger.pipeline.quality import assess_quality
from bowlinger.pipeline.registry import register_analyzer


@register_analyzer("classic")
def analyze_classic(path: Path, settings: Settings, info: dict, audio: dict, progress=None, roi=None) -> dict:
    if progress:
        progress("Analysing the clip", 20)
    scan = scan_video(path, roi)
    deliveries, scale = build_deliveries(scan, audio, info["fps"] or 1.0, settings)
    preanalysis = summarise(scan, audio)
    tracked_colors = [row["ball_color"] for row in deliveries if row.get("ball_color") in {"red", "white"}]
    if tracked_colors:
        preanalysis["ball_type"] = max(set(tracked_colors), key=tracked_colors.count)
    else:
        # Loose red and white specks are not a ball. Say so instead of voting on them.
        preanalysis["ball_type"] = "unknown"
    return {
        "pipeline_version": __version__,
        "video": {
            "fps": info["fps"],
            "width": info["width"],
            "height": info["height"],
            "frame_count": info["frame_count"],
            "duration_s": round(info["duration_s"], 3),
            "has_audio_stream": info["has_audio_stream"],
        },
        "quality": assess_quality(info, settings),
        "preanalysis": preanalysis,
        "calibration": {
            "method": scale["method"],
            "meters_per_pixel": None if scale["meters_per_pixel"] is None else round(scale["meters_per_pixel"], 6),
            "stump_height_px": None if scale["stump_height_px"] is None else round(scale["stump_height_px"], 2),
        },
        "deliveries": deliveries,
        "geometry": _classic_geometry(scan, info, deliveries, audio),
    }


def _classic_geometry(scan: dict, info: dict, deliveries: list[dict], audio: dict) -> dict:
    width = int(info.get("width") or 0)
    height = int(info.get("height") or 0)
    sightings = []
    for stump in scan["stumps"]:
        if stump.get("n", 0) < 2 or stump.get("h", 0) < 8:
            continue
        sightings.append(
            {
                "frame": 0,
                "box": box_from_center(stump["x"], stump["y"], max(6.0, float(stump.get("w", 8))), float(stump["h"])),
            }
        )
    stumps = lock_stump_box(sightings, width, height)
    for delivery in deliveries:
        attach_delivery_rules(delivery, stumps.get("box"), None, bool(audio.get("present")))
    geometry = empty_geometry(width, height)
    geometry["stumps"] = stumps
    return geometry


def _use_footage(path: Path, settings: Settings) -> bool:
    if settings.detector == "classic":
        return False
    if settings.detector == "footage":
        return True
    # One textured frame means a camera, not the flat synthetic pitch.
    return footage_texture(path) >= 300


def analyze_video(path: Path, settings: Settings, progress=None, roi=None) -> dict:
    info = probe(path)
    audio = inspect_audio(path)
    if _use_footage(path, settings):
        try:
            return analyze_footage(path, settings, info, audio, progress, roi)
        except FileNotFoundError:
            if settings.detector == "yolo":
                raise
            # The configured weights are not on disk. Classic CV is the fallback.
            return analyze_classic(path, settings, info, audio, progress, roi)
    return analyze_classic(path, settings, info, audio, progress, roi)


def _audio_result(settings: Settings, path: Path) -> dict:
    from bowlinger.audioai.stage import score_file

    try:
        return score_file(path, settings)
    except Exception as exc:
        return {"ok": False, "error": str(exc), "model_version": "v0", "spikes": [], "seconds": 0.0}


def process_audio_rerun(settings: Settings, job: dict) -> None:
    """Score audio again. Every video field already stored is copied through unchanged."""
    session = get_session(settings.db_path, job["session_id"])
    if session is None:
        raise RuntimeError(f"session {job['session_id']} not found")
    set_session_status(settings.db_path, session["id"], "running", error=None)
    set_session_progress(settings.db_path, session["id"], "Scoring audio", 10)
    stored = json.loads(session["result_json"]) if session.get("result_json") else {}
    video = {key: value for key, value in stored.items() if key != "audio_result"}
    video["audio_result"] = _audio_result(settings, Path(session["video_path"]))
    set_session_progress(settings.db_path, session["id"], None, None)
    set_session_status(
        settings.db_path,
        session["id"],
        "completed",
        error=None,
        result_json=json.dumps(video),
    )


def process_job(settings: Settings, job: dict) -> None:
    kind = job.get("kind") or "analysis"
    if kind == "train_audio":
        from bowlinger.audioai.train import run_training_job

        run_training_job(settings)
        return
    if kind == "audio":
        process_audio_rerun(settings, job)
        return
    session = get_session(settings.db_path, job["session_id"])
    if session is None:
        raise RuntimeError(f"session {job['session_id']} not found")
    set_session_status(settings.db_path, session["id"], "running", error=None)
    last_progress = {"at": 0.0}

    def report(stage: str, percent: float) -> None:
        now = time.perf_counter()
        bounded = max(0, min(99, int(percent)))
        if bounded < 99 and now - last_progress["at"] < 0.4:
            return
        last_progress["at"] = now
        set_session_progress(settings.db_path, session["id"], stage, bounded)

    try:
        report("Starting", 0)
        overrides = json.loads(session["overrides_json"]) if session.get("overrides_json") else {}
        roi = overrides.get("detection_box")
        result = analyze_video(Path(session["video_path"]), settings, report, roi)
        if overrides:
            result = apply_marks(result, overrides)
        if roi:
            result = clip_result_to_box(result, roi)
        report("Scoring audio", 97)
        result["audio_result"] = _audio_result(settings, Path(session["video_path"]))
    except Exception as exc:
        set_session_status(settings.db_path, session["id"], "failed", error=str(exc))
        raise
    set_session_progress(settings.db_path, session["id"], None, None)
    set_session_status(
        settings.db_path,
        session["id"],
        "completed",
        error=None,
        result_json=json.dumps(result),
    )
