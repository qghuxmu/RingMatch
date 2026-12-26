from __future__ import annotations

import math
import re
from typing import Sequence

CHOICE_PATTERN = re.compile(r"\\boxed\s*\{\s*([AB])\s*\}", re.IGNORECASE)
MIN_CANDIDATE_SEPARATION_M = 10.0


def candidate_separation_m(
    first: Sequence[float],
    second: Sequence[float],
    mosaic_side_px: int,
    gsd_m_per_px: float,
) -> float:
    distance_normalized = math.hypot(float(first[0]) - float(second[0]), float(first[1]) - float(second[1]))
    return distance_normalized / 1000.0 * mosaic_side_px * gsd_m_per_px


def should_verify(
    first: Sequence[float],
    second: Sequence[float],
    mosaic_side_px: int,
    gsd_m_per_px: float,
    min_separation_m: float = MIN_CANDIDATE_SEPARATION_M,
) -> bool:
    return candidate_separation_m(first, second, mosaic_side_px, gsd_m_per_px) >= min_separation_m


def parse_choice(text: str) -> str | None:
    match = CHOICE_PATTERN.search(text)
    return match.group(1).upper() if match else None


def verify_case(record: dict, select, pair_index: int, seed: int, min_separation_m: float) -> dict:
    """Assign A/B independently of rank and map the decision back to search order."""
    import random

    import numpy as np

    from ringmatch.data.coordinates import mosaic_side

    candidates = record["candidates"][:2]
    points = [item["coordinate"] for item in candidates]
    order = []
    selected = 0 if points else None
    choice = None
    if not points:
        status = "no_candidates"
    elif len(points) == 1:
        status = "one_candidate"
    elif not should_verify(
        *points, mosaic_side(record["grid_size"]), record["gsd_m_per_px"], min_separation_m
    ):
        status = "nearby"
    else:
        order = [1, 0] if random.Random(seed + pair_index).random() < 0.5 else [0, 1]
        if "ground_ring" not in record or any("aerial_ring" not in c for c in candidates):
            raise ValueError(
                f"Missing ground or aerial rings for {record['id']}. Run both ring stages first."
            )
        choice = select(
            record["panorama"],
            record["aerial"],
            [points[i] for i in order],
            np.load(record["ground_ring"], allow_pickle=False),
            [np.load(candidates[i]["aerial_ring"], allow_pickle=False) for i in order],
        )
        if choice in ("A", "B"):
            selected = order[0 if choice == "A" else 1]
            status = "verified"
        else:
            status = "parse_fallback"
    return dict(
        record,
        verified=status == "verified",
        verification_status=status,
        verifier_choice=choice,
        verifier_ranks=[i + 1 for i in order],
        prediction=points[selected] if selected is not None else None,
        selected_rank=selected + 1 if selected is not None else None,
    )
