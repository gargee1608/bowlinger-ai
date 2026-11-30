"""SQLite rows for audio labels, dataset versions, and the live model pointer."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

from bowlinger.db import connect, utcnow


def live_version(settings) -> str:
    with connect(settings.db_path) as conn:
        row = conn.execute("SELECT version FROM audio_pointer WHERE id = 1").fetchone()
    if row is None:
        return "v0"
    return row["version"] or "v0"


def set_pointer(settings, version: str, previous: str | None) -> None:
    with connect(settings.db_path) as conn:
        conn.execute(
            """
            INSERT INTO audio_pointer (id, version, previous_version) VALUES (1, ?, ?)
            ON CONFLICT(id) DO UPDATE SET version = excluded.version, previous_version = excluded.previous_version
            """,
            (version, previous),
        )
        conn.execute("UPDATE audio_models SET status = 'retired' WHERE status = 'live'")
        conn.execute("UPDATE audio_models SET status = 'live' WHERE version = ?", (version,))


def approve(settings, version: str) -> dict:
    current = live_version(settings)
    set_pointer(settings, version, current)
    return {"live": version, "previous": current}


def rollback(settings) -> dict:
    with connect(settings.db_path) as conn:
        row = conn.execute("SELECT version, previous_version FROM audio_pointer WHERE id = 1").fetchone()
    if row is None or not row["previous_version"]:
        set_pointer(settings, "v0", live_version(settings) if live_version(settings) != "v0" else None)
        return {"live": "v0", "previous": None}
    current = row["version"]
    previous = row["previous_version"]
    set_pointer(settings, previous, current)
    return {"live": previous, "previous": current}


def insert_label(settings, row: dict) -> str:
    label_id = str(uuid4())
    with connect(settings.db_path) as conn:
        conn.execute(
            """
            INSERT INTO audio_labels (
                id, session_id, spike_time_ms, label, confidence, impact_level,
                model_prediction, model_probabilities, model_version, reviewer,
                created_at, is_illustrative, supersedes_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                label_id,
                row["session_id"],
                int(row["time_ms"]),
                row["label"],
                float(row["confidence"]),
                row.get("impact_level"),
                row.get("model_prediction"),
                json.dumps(row.get("model_probabilities") or {}),
                row.get("model_version"),
                row.get("reviewer") or "reviewer",
                utcnow(),
                1 if row.get("is_illustrative") else 0,
                row.get("supersedes_id"),
            ),
        )
    return label_id


def list_labels(settings, session_id: str | None = None) -> list[dict]:
    with connect(settings.db_path) as conn:
        if session_id:
            rows = conn.execute(
                "SELECT * FROM audio_labels WHERE session_id = ? ORDER BY created_at, id",
                (session_id,),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM audio_labels ORDER BY created_at, id").fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["is_illustrative"] = bool(item["is_illustrative"])
        item["model_probabilities"] = json.loads(item["model_probabilities"] or "{}")
        result.append(item)
    return result


def set_fully_labelled(settings, session_id: str, value: bool) -> None:
    with connect(settings.db_path) as conn:
        conn.execute(
            """
            INSERT INTO audio_clip_flags (session_id, fully_labelled, updated_at) VALUES (?, ?, ?)
            ON CONFLICT(session_id) DO UPDATE SET fully_labelled = excluded.fully_labelled, updated_at = excluded.updated_at
            """,
            (session_id, 1 if value else 0, utcnow()),
        )


def is_fully_labelled(settings, session_id: str) -> bool:
    with connect(settings.db_path) as conn:
        row = conn.execute(
            "SELECT fully_labelled FROM audio_clip_flags WHERE session_id = ?",
            (session_id,),
        ).fetchone()
    return bool(row and row["fully_labelled"])


def save_test_set(settings, session_ids: list[str]) -> str:
    ids = sorted(set(session_ids))
    with connect(settings.db_path) as conn:
        count = conn.execute("SELECT COUNT(*) AS n FROM audio_test_sets").fetchone()["n"]
        version = f"v{count + 1}"
        conn.execute(
            "INSERT INTO audio_test_sets (version, session_ids_json, created_at) VALUES (?, ?, ?)",
            (version, json.dumps(ids), utcnow()),
        )
    return version


def latest_test_set(settings) -> dict | None:
    with connect(settings.db_path) as conn:
        row = conn.execute(
            "SELECT * FROM audio_test_sets ORDER BY created_at DESC, version DESC LIMIT 1"
        ).fetchone()
    if row is None:
        return None
    return {"version": row["version"], "session_ids": json.loads(row["session_ids_json"])}


def test_session_ids(settings) -> set[str]:
    current = latest_test_set(settings)
    if current is None:
        return set()
    return set(current["session_ids"])


def list_datasets(settings) -> list[dict]:
    with connect(settings.db_path) as conn:
        rows = conn.execute(
            "SELECT version, content_hash, label_ids_json, created_at FROM audio_datasets ORDER BY created_at, version"
        ).fetchall()
    listed = []
    for row in rows:
        ids = json.loads(row["label_ids_json"] or "[]")
        listed.append(
            {
                "version": row["version"],
                "content_hash": row["content_hash"],
                "label_count": len(ids),
                "created_at": row["created_at"],
            }
        )
    return listed


def save_dataset(settings, label_ids: list[str], content_hash: str) -> str:
    with connect(settings.db_path) as conn:
        count = conn.execute("SELECT COUNT(*) AS n FROM audio_datasets").fetchone()["n"]
        version = f"d{count + 1}"
        conn.execute(
            "INSERT INTO audio_datasets (version, label_ids_json, content_hash, created_at) VALUES (?, ?, ?, ?)",
            (version, json.dumps(label_ids), content_hash, utcnow()),
        )
    return version


def save_model_card(settings, version: str, card: dict, status: str) -> None:
    with connect(settings.db_path) as conn:
        conn.execute(
            """
            INSERT INTO audio_models (version, status, dataset_version, card_json, created_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(version) DO UPDATE SET
                status = excluded.status,
                dataset_version = excluded.dataset_version,
                card_json = excluded.card_json
            """,
            (version, status, card.get("dataset_version"), json.dumps(card), utcnow()),
        )


def list_models(settings) -> list[dict]:
    with connect(settings.db_path) as conn:
        rows = conn.execute("SELECT * FROM audio_models ORDER BY created_at, version").fetchall()
    models = [
        {
            "version": "v0",
            "status": "live" if live_version(settings) == "v0" else "retired",
            "dataset_version": None,
            "card": {"note": "Onset baseline. Not trained on labels."},
        }
    ]
    live = live_version(settings)
    for row in rows:
        if row["version"] == "v0":
            continue
        models.append(
            {
                "version": row["version"],
                "status": "live" if row["version"] == live else row["status"],
                "dataset_version": row["dataset_version"],
                "card": json.loads(row["card_json"] or "{}"),
            }
        )
    for item in models:
        if item["version"] == live:
            item["status"] = "live"
        elif item["status"] == "live":
            item["status"] = "retired"
    return models


def model_dir(settings, version: str) -> Path:
    path = Path(settings.data_dir) / "audio_models" / version
    path.mkdir(parents=True, exist_ok=True)
    return path


def load_model(settings, version: str):
    path = model_dir(settings, version) / "model.joblib"
    if not path.is_file():
        return None
    import joblib

    return joblib.load(path)
