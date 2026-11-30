"""A0–A4. Fixtures are synthetic and are not a live model."""

import json

from fastapi.testclient import TestClient

from bowlinger.api import create_app
from bowlinger.audioai import FEATURE_NAMES
from bowlinger.audioai.metrics import score_predictions
from bowlinger.audioai.stage import features_at, find_spikes, v0_probabilities
from bowlinger.audioai.store import live_version
from bowlinger.audioai.train import dataset_snapshot, train_from_rows
from bowlinger.db import claim_next_job, create_job, get_session, init_db
from bowlinger.pipeline.analyze import _audio_result, process_job
from bowlinger.synthetic import ClipSpec, write_clip
import numpy as np


def _row(label, loudness, session_id="train-session", time_ms=1000):
    features = {name: 0.0 for name in FEATURE_NAMES}
    features["peak_loudness"] = loudness
    return {
        "session_id": session_id,
        "label": label,
        "confidence": 0.9,
        "features": features,
        "spike_time_ms": time_ms,
        "impact_level": None,
        "is_illustrative": False,
    }


def test_twenty_labels_reload_and_an_edit_keeps_history(settings):
    init_db(settings.db_path)
    with TestClient(create_app(settings)) as client:
        ids = []
        for index in range(20):
            response = client.post(
                "/api/train/audio/labels",
                json={
                    "session_id": "clip-a",
                    "time_ms": 1000 + index * 100,
                    "label": "HIT",
                    "confidence": 0.9,
                    "model_prediction": "HIT",
                    "model_version": "v0",
                    "reviewer": "coach",
                },
            )
            assert response.status_code == 201
            ids.append(response.json()["id"])
        loaded = client.get("/api/train/audio/labels", params={"session_id": "clip-a"}).json()["labels"]
        assert len(loaded) == 20
        assert all(row["confidence"] == 0.9 for row in loaded)
        edited = client.post(
            "/api/train/audio/labels",
            json={
                "session_id": "clip-a",
                "time_ms": 1000,
                "label": "EDGE",
                "confidence": 0.8,
                "model_prediction": "HIT",
                "model_version": "v0",
                "supersedes_id": ids[0],
            },
        )
        assert edited.status_code == 201
        again = client.get("/api/train/audio/labels", params={"session_id": "clip-a"}).json()["labels"]
        assert len(again) == 21
        original = next(row for row in again if row["id"] == ids[0])
        assert original["label"] == "HIT"
        assert any(row["supersedes_id"] == ids[0] and row["label"] == "EDGE" for row in again)


def test_rerun_audio_keeps_the_video_result(settings, tmp_path, monkeypatch):
    clip = tmp_path / "hit.mp4"
    write_clip(clip, ClipSpec(shot="defence", include_audio=True, hold_frames=0, pre_frames=4, post_frames=2))
    with TestClient(create_app(settings)) as client:
        with clip.open("rb") as handle:
            uploaded = client.post(
                "/api/sessions",
                files={"video": ("hit.mp4", handle, "video/mp4")},
                data={"user_key": "coach_1"},
            )
        body = uploaded.json()
        assert body["status"] == "completed"
        assert body["result"]["audio_result"]["ok"] is True
        video = {key: value for key, value in body["result"].items() if key != "audio_result"}
        again = client.post(f"/api/sessions/{body['session_id']}/audio/rerun")
        rerun = again.json()
        assert rerun["status"] == "completed"
        assert {key: value for key, value in rerun["result"].items() if key != "audio_result"} == video

    def explode(path, settings, version=None):
        raise RuntimeError("audio broke")

    monkeypatch.setattr("bowlinger.audioai.stage.score_file", explode)
    session = get_session(settings.db_path, body["session_id"])
    job = {"id": "job", "session_id": session["id"], "kind": "analysis"}
    process_job(settings, job)
    failed_audio = get_session(settings.db_path, session["id"])
    assert failed_audio["status"] == "completed"
    stored = json.loads(failed_audio["result_json"])
    assert stored["audio_result"]["ok"] is False
    assert "audio broke" in stored["audio_result"]["error"]
    assert stored["deliveries"] == video["deliveries"]


def test_known_answer_metrics_are_exact():
    predictions = [
        {"time_ms": 1000, "prediction": "HIT", "probabilities": {"HIT": 0.8, "EDGE": 0.05, "PAD": 0.05, "BOUNCE": 0.05, "NOT_A_HIT": 0.05}, "impact_level": 3},
        {"time_ms": 2000, "prediction": "HIT", "probabilities": {"HIT": 0.7, "EDGE": 0.05, "PAD": 0.05, "BOUNCE": 0.05, "NOT_A_HIT": 0.15}, "impact_level": None},
        {"time_ms": 3000, "prediction": "NOT_A_HIT", "probabilities": {"HIT": 0.1, "EDGE": 0.05, "PAD": 0.05, "BOUNCE": 0.05, "NOT_A_HIT": 0.75}, "impact_level": 2},
    ]
    labels = [
        {"time_ms": 1020, "label": "HIT", "confidence": 0.9, "impact_level": 3},
        {"time_ms": 2500, "label": "EDGE", "confidence": 1.0, "impact_level": None},
        {"time_ms": 3000, "label": "NOT_A_HIT", "confidence": 1.0, "impact_level": 2},
    ]
    scored = score_predictions(predictions, labels, duration_s=60.0, fully_labelled=True, window_ms=50)
    assert scored["per_class"]["HIT"]["precision"] == 0.5
    assert scored["per_class"]["HIT"]["recall"] == 1.0
    assert scored["per_class"]["NOT_A_HIT"]["precision"] == 1.0
    assert scored["per_class"]["NOT_A_HIT"]["recall"] == 1.0
    assert scored["missed"] == 1
    assert scored["false_positives_per_minute"] == 1.0
    assert scored["timing_median_ms"] == 10.0
    assert scored["timing_p90_ms"] == 18.0
    assert scored["impact"]["exact"] == 1.0
    quiet = score_predictions(predictions, labels, duration_s=60.0, fully_labelled=False, window_ms=50)
    assert quiet["false_positives_per_minute"] is None


def test_same_dataset_scores_match_and_excluded_labels_stay_out(settings):
    init_db(settings.db_path)
    from bowlinger.audioai.store import insert_label, save_test_set

    insert_label(settings, {"session_id": "keep", "time_ms": 10, "label": "HIT", "confidence": 0.9, "is_illustrative": False, "model_version": "v0"})
    insert_label(settings, {"session_id": "keep", "time_ms": 20, "label": "HIT", "confidence": 0.55, "is_illustrative": False, "model_version": "v0"})
    insert_label(settings, {"session_id": "show", "time_ms": 30, "label": "EDGE", "confidence": 0.95, "is_illustrative": True, "model_version": "v0"})
    insert_label(settings, {"session_id": "held", "time_ms": 40, "label": "PAD", "confidence": 0.95, "is_illustrative": False, "model_version": "v0"})
    save_test_set(settings, ["held"])
    snapshot = dataset_snapshot(settings)
    assert len(snapshot["label_ids"]) == 1
    first = train_from_rows(settings, [_row("HIT", 0.8, time_ms=1), _row("NOT_A_HIT", 0.02, time_ms=2), _row("HIT", 0.6, time_ms=3), _row("NOT_A_HIT", 0.01, time_ms=4)], snapshot["version"])
    second = train_from_rows(settings, [_row("HIT", 0.8, time_ms=1), _row("NOT_A_HIT", 0.02, time_ms=2), _row("HIT", 0.6, time_ms=3), _row("NOT_A_HIT", 0.01, time_ms=4)], snapshot["version"])
    assert first["scores"]["macro_f1"] == second["scores"]["macro_f1"]
    assert first["version"] == "v1"
    assert second["version"] == "v2"
    assert live_version(settings) == "v0"


def test_approve_and_rollback_do_not_rewrite_old_results(settings, tmp_path):
    init_db(settings.db_path)
    from bowlinger.audioai.stage import score_file
    from bowlinger.audioai.store import approve, rollback

    clip = tmp_path / "tone.mp4"
    write_clip(clip, ClipSpec(shot="defence", include_audio=True, hold_frames=0, pre_frames=6, post_frames=4))
    before = score_file(clip, settings)
    assert before["model_version"] == "v0"
    train_from_rows(
        settings,
        [_row("HIT", 0.9, time_ms=1), _row("NOT_A_HIT", 0.01, time_ms=2)],
        "d-test",
    )
    approve(settings, "v1")
    after = score_file(clip, settings)
    assert after["model_version"] == "v1"
    assert before["model_version"] == "v0"
    rolled = rollback(settings)
    assert rolled["live"] == "v0"
    assert score_file(clip, settings)["model_version"] == "v0"


def test_scoreboard_lists_the_v0_baseline_and_dataset_versions(settings):
    init_db(settings.db_path)
    from bowlinger.audioai.train import scoreboard

    board = scoreboard(settings)
    assert board["live"] == "v0"
    assert board["datasets"] == []
    assert board["models"][0]["version"] == "v0"
    assert board["models"][0]["status"] == "live"
    with TestClient(create_app(settings)) as client:
        page = client.get("/train/audio/scoreboard")
        assert page.status_code == 200
        assert "Macro F1" in page.text
        assert "Calibration" in page.text
        payload = client.get("/api/train/audio/scoreboard").json()
        assert payload["models"][0]["version"] == "v0"


def test_training_waits_until_the_analysis_queue_is_empty(settings):
    init_db(settings.db_path)
    create_job(settings.db_path, "audio-train", "train_audio")
    create_job(settings.db_path, "video-session", "analysis")
    first = claim_next_job(settings.db_path)
    assert first["session_id"] == "video-session"
    assert first["kind"] == "analysis"
    second = claim_next_job(settings.db_path)
    assert second["kind"] == "train_audio"


def test_each_spike_has_twenty_features():
    samples = np.sin(2 * np.pi * 440 * np.arange(22050) / 22050).astype(np.float32) * 0.2
    spikes = find_spikes(samples, 22050)
    assert spikes
    assert len(spikes[0]["features"]) == 20
    probs = v0_probabilities(features_at(samples, 22050, 0.5))
    assert abs(sum(probs.values()) - 1) < 1e-6


def test_audio_failure_helper_does_not_raise(settings, tmp_path, monkeypatch):
    def explode(path, settings, version=None):
        raise RuntimeError("audio broke")

    monkeypatch.setattr("bowlinger.audioai.stage.score_file", explode)
    result = _audio_result(settings, tmp_path / "missing.mp4")
    assert result["ok"] is False
    assert "audio broke" in result["error"]
