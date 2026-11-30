"""Dataset snapshots and a deterministic scikit-learn trainer."""

from __future__ import annotations

import hashlib
import json

import numpy as np

from bowlinger.audioai import CLASSES, FEATURE_NAMES
from bowlinger.audioai.metrics import confusion, score_predictions
from bowlinger.audioai.stage import score_file
from bowlinger.db import get_session, utcnow
from bowlinger.audioai.store import (
    is_fully_labelled,
    latest_test_set,
    list_datasets,
    list_labels,
    list_models,
    live_version,
    model_dir,
    save_dataset,
    save_model_card,
    test_session_ids,
)


def eligible(settings) -> list[dict]:
    held_out = test_session_ids(settings)
    rows = []
    for label in list_labels(settings):
        if label["is_illustrative"]:
            continue
        if label["label"] not in CLASSES:
            continue
        if float(label["confidence"]) <= 0.6:
            continue
        if label["session_id"] in held_out:
            continue
        rows.append(label)
    rows.sort(key=lambda item: (item["created_at"], item["id"]))
    return rows


def dataset_snapshot(settings) -> dict:
    rows = eligible(settings)
    ids = [row["id"] for row in rows]
    payload = json.dumps(ids, separators=(",", ":"))
    digest = hashlib.sha256(payload.encode()).hexdigest()
    version = save_dataset(settings, ids, digest)
    return {"version": version, "label_ids": ids, "content_hash": digest, "rows": rows}


def _split(rows: list[dict]) -> tuple[list[dict], list[dict]]:
    sessions = sorted({row["session_id"] for row in rows})
    if len(sessions) < 2:
        return rows, []
    validation_count = max(1, len(sessions) // 5)
    validation_sessions = set(sessions[-validation_count:])
    train = [row for row in rows if row["session_id"] not in validation_sessions]
    validation = [row for row in rows if row["session_id"] in validation_sessions]
    if not train:
        return rows, []
    return train, validation


def _weighted_samples(rows: list[dict]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    features = []
    targets = []
    weights = []
    for row in rows:
        vector = [float(row["features"][name]) for name in FEATURE_NAMES]
        confidence = float(row["confidence"])
        label = row["label"]
        features.append(vector)
        targets.append(label)
        weights.append(confidence)
        features.append(vector)
        targets.append("HIT" if label == "NOT_A_HIT" else "NOT_A_HIT")
        weights.append(1.0 - confidence)
    return (
        np.array(features, dtype=np.float64),
        np.array(targets),
        np.array(weights, dtype=np.float64),
    )


def _attach_features(settings, rows: list[dict]) -> list[dict]:
    """Features are recomputed from the session audio when the row does not carry them.

    Tests may pass features on the row. Those fixtures are never approved as the live model.
    """
    from pathlib import Path

    from bowlinger.audioai.stage import score_file

    cache: dict[str, list[dict]] = {}
    prepared = []
    for row in rows:
        if row.get("features"):
            prepared.append(row)
            continue
        session = get_session(settings.db_path, row["session_id"])
        if session is None or not session.get("video_path"):
            continue
        if row["session_id"] not in cache:
            audio = score_file(Path(session["video_path"]), settings, version="v0")
            cache[row["session_id"]] = audio.get("spikes") or []
        spikes = cache[row["session_id"]]
        if not spikes:
            continue
        nearest = min(spikes, key=lambda spike: abs(int(spike["time_ms"]) - int(row["spike_time_ms"])))
        copied = dict(row)
        copied["features"] = nearest["features"]
        prepared.append(copied)
    return prepared


def train_from_rows(settings, rows: list[dict], dataset_version: str) -> dict:
    from sklearn.linear_model import LogisticRegression

    train_rows, validation_rows = _split(rows)
    matrix, target, weight = _weighted_samples(train_rows)
    classifier = LogisticRegression(max_iter=500, random_state=0, solver="lbfgs")
    classifier.fit(matrix, target, sample_weight=weight)
    model = classifier
    if validation_rows and len({row["label"] for row in validation_rows}) >= 2:
        try:
            from sklearn.frozen import FrozenEstimator
            from sklearn.calibration import CalibratedClassifierCV

            validation_matrix, validation_target, _validation_weight = _weighted_samples(validation_rows)
            calibrated = CalibratedClassifierCV(FrozenEstimator(classifier), method="sigmoid")
            calibrated.fit(validation_matrix, validation_target)
            model = calibrated
        except Exception:
            model = classifier
    version = _next_version(settings)
    import joblib

    directory = model_dir(settings, version)
    joblib.dump(model, directory / "model.joblib")
    scores = _score_rows(model, validation_rows or train_rows)
    card = {
        "dataset_version": dataset_version,
        "settings": {"estimator": "logistic_regression", "random_state": 0, "classes": list(CLASSES)},
        "scores": scores,
        "date": utcnow(),
        "illustrative": False,
    }
    (directory / "card.json").write_text(json.dumps(card, indent=2))
    save_model_card(settings, version, card, "candidate")
    return {"version": version, "scores": scores, "card": card}


def _next_version(settings) -> str:
    existing = [item["version"] for item in list_models(settings) if item["version"] != "v0"]
    numbers = []
    for version in existing:
        if version.startswith("v") and version[1:].isdigit():
            numbers.append(int(version[1:]))
    return f"v{max(numbers, default=0) + 1}"


def _score_rows(model, rows: list[dict]) -> dict:
    if not rows:
        return {"macro_f1": None}
    predictions = []
    labels = []
    for index, row in enumerate(rows):
        vector = np.array([[float(row["features"][name]) for name in FEATURE_NAMES]], dtype=np.float64)
        probabilities = model.predict_proba(vector)[0]
        classes = list(model.classes_)
        raw = {name: 0.0 for name in CLASSES}
        for name, value in zip(classes, probabilities):
            if name in raw:
                raw[name] = float(value)
        total = sum(raw.values()) or 1.0
        raw = {name: raw[name] / total for name in CLASSES}
        ordered = sorted(raw.items(), key=lambda item: item[1], reverse=True)
        predictions.append(
            {
                "time_ms": int(row.get("spike_time_ms") or index),
                "prediction": ordered[0][0],
                "probabilities": raw,
                "impact_level": None,
            }
        )
        labels.append(
            {
                "time_ms": int(row.get("spike_time_ms") or index),
                "label": row["label"],
                "confidence": row["confidence"],
                "is_illustrative": False,
                "impact_level": row.get("impact_level"),
            }
        )
    scored = score_predictions(predictions, labels, duration_s=60.0, fully_labelled=True, window_ms=10**9)
    scored["confusion"] = confusion(predictions, labels, window_ms=10**9)
    return scored


def run_training_job(settings) -> dict:
    snapshot = dataset_snapshot(settings)
    rows = _attach_features(settings, snapshot["rows"])
    if len(rows) < 2 or len({row["label"] for row in rows}) < 2:
        return {
            "dataset_version": snapshot["version"],
            "content_hash": snapshot["content_hash"],
            "scores": None,
            "note": "Not enough eligible labels to train. Nothing was marked live.",
            "illustrative": False,
        }
    trained = train_from_rows(settings, rows, snapshot["version"])
    trained["content_hash"] = snapshot["content_hash"]
    test_scores = evaluate_version_on_test_set(settings, trained["version"])
    if test_scores is not None:
        card = dict(trained["card"])
        card["test_scores"] = test_scores
        directory = model_dir(settings, trained["version"])
        (directory / "card.json").write_text(json.dumps(card, indent=2))
        save_model_card(settings, trained["version"], card, "candidate")
        trained["card"] = card
        trained["test_scores"] = test_scores
    return trained


def _as_event(label: dict) -> dict:
    copied = dict(label)
    copied["time_ms"] = label.get("time_ms", label.get("spike_time_ms"))
    return copied


def evaluate_version_on_test_set(settings, version: str) -> dict | None:
    """Score one model on the current test sessions.

    This reads the video again. The scoreboard itself uses spikes already stored on a session
    so opening the page does not re-decode every clip.
    """
    current = latest_test_set(settings)
    if current is None:
        return None
    from pathlib import Path

    predictions = []
    labels = []
    duration = 0.0
    fully = True
    saw_video = False
    for session_id in current["session_ids"]:
        session = get_session(settings.db_path, session_id)
        if session is None or not session.get("video_path"):
            continue
        saw_video = True
        audio = score_file(Path(session["video_path"]), settings, version=version)
        predictions.extend(audio.get("spikes") or [])
        result = json.loads(session["result_json"] or "{}")
        duration += float((result.get("video") or {}).get("duration_s") or 0)
        fully = fully and is_fully_labelled(settings, session_id)
        for label in list_labels(settings, session_id):
            if label["is_illustrative"] or label["label"] not in CLASSES or float(label["confidence"]) <= 0.6:
                continue
            labels.append(_as_event(label))
    if not saw_video or not labels:
        return None
    scored = score_predictions(predictions, labels, duration_s=duration or 1.0, fully_labelled=fully)
    scored["confusion"] = confusion(predictions, labels)
    scored["test_set"] = current["version"]
    scored["model_version"] = version
    return scored


def _scores_from_stored_audio(settings, version: str) -> dict | None:
    current = latest_test_set(settings)
    if current is None:
        return None
    predictions = []
    labels = []
    duration = 0.0
    fully = True
    saw = False
    for session_id in current["session_ids"]:
        session = get_session(settings.db_path, session_id)
        if session is None:
            continue
        result = json.loads(session.get("result_json") or "{}")
        audio = result.get("audio_result") or {}
        if audio.get("model_version") != version:
            continue
        saw = True
        predictions.extend(audio.get("spikes") or [])
        duration += float((result.get("video") or {}).get("duration_s") or 0)
        fully = fully and is_fully_labelled(settings, session_id)
        for label in list_labels(settings, session_id):
            if label["is_illustrative"] or label["label"] not in CLASSES or float(label["confidence"]) <= 0.6:
                continue
            labels.append(_as_event(label))
    if not saw or not labels:
        return None
    scored = score_predictions(predictions, labels, duration_s=duration or 1.0, fully_labelled=fully)
    scored["confusion"] = confusion(predictions, labels)
    scored["test_set"] = current["version"]
    scored["model_version"] = version
    return scored


def score_live_on_test_set(settings) -> dict | None:
    current = latest_test_set(settings)
    scored = evaluate_version_on_test_set(settings, live_version(settings))
    if scored is None and current is not None:
        return {"test_set": current["version"], "macro_f1": None, "note": "No eligible labels on the test sessions."}
    return scored


def scoreboard(settings) -> dict:
    models = list_models(settings)
    for model in models:
        card = model.get("card") or {}
        if card.get("test_scores"):
            model["test_scores"] = card["test_scores"]
            continue
        stored = _scores_from_stored_audio(settings, model["version"])
        if stored:
            model["test_scores"] = stored
    return {
        "live": live_version(settings),
        "test_set": latest_test_set(settings),
        "models": models,
        "datasets": list_datasets(settings),
        "classes": list(CLASSES),
    }
