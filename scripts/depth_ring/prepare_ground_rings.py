#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np

from ringmatch.depth_ring.ground import MetricDepthEstimator, panorama_to_ground_ring
from ringmatch.runtime import Progress, log, prepare_output, resolve_model, rows


def main() -> None:
    parser = argparse.ArgumentParser(description="Construct metric ground depth rings.")
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument(
        "--depth-model", required=True, help="Depth Anything V2 Metric Outdoor Large path or HF id"
    )
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--output-manifest", type=Path, required=True)
    parser.add_argument("--device", default="cuda")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--no-progress", action="store_true")
    args = parser.parse_args()
    try:
        total = prepare_output(args.manifest, args.output_manifest, args.limit)
        depth_model = resolve_model(args.depth_model, args.offline)
    except ValueError as exc:
        parser.error(str(exc))
    log(f"Loading metric depth model {depth_model} | {args.device} | {total} cases")
    estimator = MetricDepthEstimator(depth_model, device=args.device)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    cache: dict[str, str] = {}
    with (
        args.output_manifest.open("w", encoding="utf-8", buffering=1) as output,
        Progress("Ground rings", total, not args.no_progress) as progress,
    ):
        progress.update(0, "projecting panoramas")
        for index, record in enumerate(rows(args.manifest, args.limit), 1):
            panorama = record["panorama"]
            if panorama not in cache:
                name = hashlib.sha256(panorama.encode()).hexdigest()[:20] + ".npy"
                path = args.output_dir / name
                np.save(path, panorama_to_ground_ring(panorama, estimator))
                cache[panorama] = str(path)
            record["ground_ring"] = cache[panorama]
            output.write(json.dumps(record) + "\n")
            progress.update(index, f"unique {len(cache)} | reused {index - len(cache)}")
    log(f"Saved {len(cache)} ground rings | manifest {args.output_manifest}")


if __name__ == "__main__":
    main()
