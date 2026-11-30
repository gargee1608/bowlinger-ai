"""Match spikes to human labels and score one model version."""

from __future__ import annotations

from bowlinger.audioai import CLASSES, MATCH_WINDOW_MS


def _f1(precision: float, recall: float) -> float:
    if precision + recall == 0:
        return 0.0
    return 2 * precision * recall / (precision + recall)


def match_events(predictions: list[dict], labels: list[dict], window_ms: int = MATCH_WINDOW_MS) -> dict:
    """One-to-one nearest match. Each side is used at most once."""
    pairs = []
    for prediction_index, prediction in enumerate(predictions):
        for label_index, label in enumerate(labels):
            distance = abs(int(prediction["time_ms"]) - int(label["time_ms"]))
            if distance <= window_ms:
                pairs.append((distance, prediction_index, label_index))
    pairs.sort()
    used_predictions = set()
    used_labels = set()
    matched = []
    for distance, prediction_index, label_index in pairs:
        if prediction_index in used_predictions or label_index in used_labels:
            continue
        used_predictions.add(prediction_index)
        used_labels.add(label_index)
        matched.append(
            {
                "prediction": predictions[prediction_index],
                "label": labels[label_index],
                "error_ms": distance,
            }
        )
    missed = [label for index, label in enumerate(labels) if index not in used_labels]
    false_positives = [item for index, item in enumerate(predictions) if index not in used_predictions]
    return {"matched": matched, "missed": missed, "false_positives": false_positives}


def _class_counts(matched, missed, false_positives) -> dict:
    counts = {name: {"tp": 0, "fp": 0, "fn": 0} for name in CLASSES}
    for item in matched:
        predicted = item["prediction"]["prediction"]
        actual = item["label"]["label"]
        if predicted == "UNCERTAIN":
            predicted = "NOT_A_HIT"
        if actual not in counts or predicted not in counts:
            continue
        if predicted == actual:
            counts[actual]["tp"] += 1
        else:
            counts[predicted]["fp"] += 1
            counts[actual]["fn"] += 1
    for item in false_positives:
        predicted = item["prediction"]
        if predicted == "UNCERTAIN":
            predicted = "NOT_A_HIT"
        if predicted in counts:
            counts[predicted]["fp"] += 1
    for item in missed:
        actual = item["label"]
        if actual in counts:
            counts[actual]["fn"] += 1
    return counts


def _percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    position = (len(ordered) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    weight = position - lower
    return float(ordered[lower] + (ordered[upper] - ordered[lower]) * weight)


def _brier(matched) -> float | None:
    if not matched:
        return None
    total = 0.0
    for item in matched:
        probabilities = item["prediction"]["probabilities"]
        label = item["label"]["label"]
        confidence = float(item["label"].get("confidence") or 1.0)
        if label not in probabilities:
            continue
        target = {name: 0.0 for name in CLASSES}
        if label == "NOT_A_HIT":
            target["NOT_A_HIT"] = confidence
            target["HIT"] = 1.0 - confidence
        else:
            target[label] = confidence
            target["NOT_A_HIT"] = 1.0 - confidence
        total += sum((probabilities[name] - target[name]) ** 2 for name in CLASSES)
    return total / len(matched)


def _calibration(matched, bins: int = 5) -> dict:
    if not matched:
        return {"bins": [], "ece": None}
    rows = []
    for item in matched:
        probabilities = item["prediction"]["probabilities"]
        ordered = sorted(probabilities.items(), key=lambda pair: pair[1], reverse=True)
        top_name, top = ordered[0]
        if top_name == "UNCERTAIN":
            continue
        correct = 1.0 if top_name == item["label"]["label"] else 0.0
        rows.append((top, correct))
    if not rows:
        return {"bins": [], "ece": None}
    width = 1.0 / bins
    built = []
    ece = 0.0
    for index in range(bins):
        low = index * width
        high = (index + 1) * width
        inside = [row for row in rows if (low <= row[0] < high) or (index == bins - 1 and row[0] == 1)]
        if not inside:
            built.append({"low": low, "high": high, "count": 0, "confidence": None, "accuracy": None})
            continue
        confidence = sum(row[0] for row in inside) / len(inside)
        accuracy = sum(row[1] for row in inside) / len(inside)
        ece += (len(inside) / len(rows)) * abs(accuracy - confidence)
        built.append(
            {
                "low": round(low, 2),
                "high": round(high, 2),
                "count": len(inside),
                "confidence": round(confidence, 4),
                "accuracy": round(accuracy, 4),
            }
        )
    return {"bins": built, "ece": ece}


def _impact(matched) -> dict:
    pairs = [
        (int(item["prediction"]["impact_level"]), int(item["label"]["impact_level"]))
        for item in matched
        if item["prediction"].get("impact_level") is not None and item["label"].get("impact_level") is not None
    ]
    if not pairs:
        return {"exact": None, "within_one": None, "count": 0}
    exact = sum(1 for left, right in pairs if left == right) / len(pairs)
    within = sum(1 for left, right in pairs if abs(left - right) <= 1) / len(pairs)
    return {"exact": exact, "within_one": within, "count": len(pairs)}


def score_predictions(
    predictions: list[dict],
    labels: list[dict],
    *,
    duration_s: float,
    fully_labelled: bool,
    window_ms: int = MATCH_WINDOW_MS,
) -> dict:
    usable = [label for label in labels if label.get("label") in CLASSES and not label.get("is_illustrative")]
    found = match_events(predictions, usable, window_ms)
    counts = _class_counts(found["matched"], found["missed"], found["false_positives"])
    per_class = {}
    f1_values = []
    for name in CLASSES:
        tp = counts[name]["tp"]
        fp = counts[name]["fp"]
        fn = counts[name]["fn"]
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / (tp + fn) if tp + fn else 0.0
        f1 = _f1(precision, recall)
        per_class[name] = {"precision": precision, "recall": recall, "f1": f1, "tp": tp, "fp": fp, "fn": fn}
        f1_values.append(f1)
    errors = [item["error_ms"] for item in found["matched"]]
    minutes = max(duration_s, 0.001) / 60.0
    return {
        "per_class": per_class,
        "macro_f1": sum(f1_values) / len(f1_values),
        "hit_f1": per_class["HIT"]["f1"],
        "missed": len(found["missed"]),
        "false_positives_per_minute": (len(found["false_positives"]) / minutes) if fully_labelled else None,
        "timing_median_ms": _percentile(errors, 0.5),
        "timing_p90_ms": _percentile(errors, 0.9),
        "calibration": _calibration(found["matched"]),
        "brier": _brier(found["matched"]),
        "impact": _impact(found["matched"]),
        "matched": len(found["matched"]),
    }


def confusion(predictions: list[dict], labels: list[dict], window_ms: int = MATCH_WINDOW_MS) -> list[list[int]]:
    found = match_events(predictions, [label for label in labels if label.get("label") in CLASSES], window_ms)
    index = {name: position for position, name in enumerate(CLASSES)}
    grid = [[0 for _ in CLASSES] for _ in CLASSES]
    for item in found["matched"]:
        actual = item["label"]["label"]
        predicted = item["prediction"]["prediction"]
        if predicted == "UNCERTAIN":
            predicted = "NOT_A_HIT"
        if actual in index and predicted in index:
            grid[index[actual]][index[predicted]] += 1
    return grid
