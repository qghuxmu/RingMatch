#!/usr/bin/env python3
"""Run each inference stage in a fresh process to release GPU memory between models."""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path
from time import monotonic

from ringmatch.runtime import log, resolve_model

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    parser = argparse.ArgumentParser(description="Localize VIGOR-Pro panoramas with RingMatch.")
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--protocol", choices=["same_area", "cross_area"], required=True)
    parser.add_argument("--checkpoints", type=Path, default=Path("checkpoints"))
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--depth-model", default="depth-anything/Depth-Anything-V2-Metric-Outdoor-Large-hf")
    parser.add_argument("--backbone", default="facebook/dinov2-base")
    parser.add_argument("--ring-device", default="cuda", help="Torch device for both depth ring stages")
    parser.add_argument("--num-workers", type=int, default=1, help="Independent search replicas")
    parser.add_argument("--tensor-parallel-size", type=int, default=1, help="GPUs per vLLM model replica")
    parser.add_argument("--limit", type=int, default=0, help="Process the first N records (0 for all)")
    parser.add_argument("--offline", action="store_true", help="Require local model directories")
    parser.add_argument("--no-progress", action="store_true")
    args = parser.parse_args()
    if args.limit < 0 or min(args.num_workers, args.tensor_parallel_size) < 1:
        parser.error("Use nonnegative --limit and positive worker and TP counts")
    if not args.manifest.is_file():
        parser.error(f"Missing input manifest: {args.manifest}")
    root = args.checkpoints
    protocol = args.protocol
    search = root / f"search_{protocol}"
    verifier = root / f"verifier_{protocol}"
    predictor = root / f"depth_ring_{protocol}.pt"
    required = [search / "config.json", verifier / "config.json", predictor]
    missing = [str(path) for path in required if not path.is_file()]
    if missing:
        parser.error("Missing RingMatch checkpoint files:\n  " + "\n  ".join(missing))
    try:
        depth = resolve_model(args.depth_model, args.offline)
        backbone = resolve_model(args.backbone, args.offline)
    except ValueError as exc:
        parser.error(str(exc))

    out = args.output_dir
    ground, candidates = out / "ground.jsonl", out / "search.jsonl"
    rings, predictions = out / "rings.jsonl", out / "predictions.jsonl"
    if args.manifest.resolve() in {path.resolve() for path in (ground, candidates, rings, predictions)}:
        parser.error("Choose an output directory that will not overwrite the input manifest")
    common = (["--offline"] if args.offline else []) + (["--no-progress"] if args.no_progress else [])
    tp = ["--tensor-parallel-size", args.tensor_parallel_size]
    parallel = args.num_workers > 1
    stages = [
        (
            "Ground rings",
            "depth_ring/prepare_ground_rings.py",
            [
                "--manifest",
                args.manifest,
                "--output-manifest",
                ground,
                "--output-dir",
                out / "ground",
                "--depth-model",
                depth,
                "--limit",
                args.limit,
                "--device",
                args.ring_device,
            ],
        ),
        (
            "Search",
            "search/infer_dp.py" if parallel else "search/infer.py",
            [
                "--config",
                ROOT / "configs/search" / f"{protocol}.yaml",
                "--manifest",
                ground,
                "--output",
                candidates,
                "--model",
                search,
                *tp,
            ]
            + (["--num-workers", args.num_workers] if parallel else []),
        ),
        (
            "Aerial rings",
            "depth_ring/predict_aerial_rings.py",
            [
                "--search-results",
                candidates,
                "--output-dir",
                out / "aerial",
                "--output",
                rings,
                "--checkpoint",
                predictor,
                "--backbone",
                backbone,
                "--device",
                args.ring_device,
            ],
        ),
        (
            "Verification",
            "verifier/infer.py",
            [
                "--config",
                ROOT / "configs/verifier" / f"{protocol}.yaml",
                "--search-results",
                rings,
                "--model",
                verifier,
                "--output",
                predictions,
                *tp,
            ],
        ),
    ]
    started = monotonic()
    for index, (name, script, options) in enumerate(stages, 1):
        log(f"[{index}/{len(stages)}] {name} | {protocol}")
        command = [sys.executable, "-u", str(ROOT / "scripts" / script), *map(str, options), *common]
        result = subprocess.run(command)
        if result.returncode:
            log(f"{name} failed | completed stage files remain in {out}")
            raise SystemExit(result.returncode)
    log(f"Done in {monotonic() - started:.1f}s | final predictions {predictions}")


if __name__ == "__main__":
    main()
