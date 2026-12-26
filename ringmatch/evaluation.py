from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Iterable, Sequence

import numpy as np

from ringmatch.data.coordinates import mosaic_side


def localization_error_m(
    prediction: Sequence[float],
    ground_truth: Sequence[float],
    grid_size: int,
    gsd_m_per_px: float,
) -> float:
    normalized = math.hypot(
        float(prediction[0]) - float(ground_truth[0]),
        float(prediction[1]) - float(ground_truth[1]),
    )
    return normalized / 1000.0 * mosaic_side(grid_size) * gsd_m_per_px


def summarize_errors(errors: Iterable[float]) -> dict[str, float | int]:
    values = np.asarray(list(errors), dtype=np.float64)
    if values.size == 0:
        raise ValueError("No localization errors to summarize")
    return {
        "count": int(values.size),
        "mean_m": float(values.mean()),
        "median_m": float(np.median(values)),
    }


def summarize_search_file(path: str | Path) -> dict:
    """Summarize saved search candidates without loading any model."""
    top1, oracle2 = [], []
    total = 0
    with Path(path).open(encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            record = json.loads(line)
            total += 1
            errors = [
                localization_error_m(
                    candidate["coordinate"],
                    record["ground_truth"],
                    record["grid_size"],
                    record["gsd_m_per_px"],
                )
                for candidate in record["candidates"][:2]
            ]
            if errors:
                top1.append(errors[0])
                oracle2.append(min(errors))

    return {
        "total": total,
        "successful": len(top1),
        "failed": total - len(top1),
        "top1": metrics(top1, total),
        "top2_oracle": metrics(oracle2, total),
    }


def metrics(values: list[float], total: int) -> dict:
    result = summarize_errors(values) if values else {"count": 0, "mean_m": None, "median_m": None}
    # Empty predictions count as misses in recall.
    result.update(
        {
            f"recall_at_{threshold}m": sum(e <= threshold for e in values) / total if total else None
            for threshold in (1, 3, 5)
        }
    )
    return result


def write_summary(output: Path, report: dict) -> None:
    from ringmatch.runtime import log

    path = Path(str(output) + ".summary.json")
    path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    log(f"Completed {report['total']} cases | no prediction {report['failed']}")
    if "sampling" in report:
        samples = report["sampling"]
        log(f"Parsed {samples['valid']}/{samples['requested']} draws | rejected {samples['rejected']}")
    for key, label in (("top1", "Top 1"), ("top2_oracle", "Top 2 oracle"), ("final", "Final")):
        if key not in report:
            continue
        scores = report[key]
        distances = (
            f"mean {scores['mean_m']:.2f} m | median {scores['median_m']:.2f} m"
            if scores["count"]
            else "no valid distances"
        )
        recall = " / ".join(f"{scores[f'recall_at_{r}m']:.2%}" for r in (1, 3, 5))
        log(f"{label:<12} | {distances} | R@1/3/5 m {recall}")
    log(f"Predictions {output} | metrics {path}")
