#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import fields
from pathlib import Path

import numpy as np
import torch

from ringmatch.depth_ring.aerial_model import AerialRingConfig, AerialRingPredictor
from ringmatch.depth_ring.crop import crop_at_candidate, draw_candidate_marker
from ringmatch.depth_ring.geometry import uniform_to_panorama_layout
from ringmatch.runtime import Progress, log, prepare_output, resolve_model, rows

IMAGENET_MEAN = torch.tensor([0.485, 0.456, 0.406])[:, None, None]
IMAGENET_STD = torch.tensor([0.229, 0.224, 0.225])[:, None, None]


def main() -> None:
    parser = argparse.ArgumentParser(description="Predict an aerial depth ring for each search candidate.")
    parser.add_argument("--search-results", type=Path, required=True)
    parser.add_argument("--checkpoint", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--device", default="cuda")
    parser.add_argument("--backbone", default="facebook/dinov2-base", help="DINOv2 directory or Hub ID")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--no-progress", action="store_true")
    args = parser.parse_args()
    try:
        total = prepare_output(args.search_results, args.output, args.limit)
        backbone = resolve_model(args.backbone, args.offline)
    except ValueError as exc:
        parser.error(str(exc))
    if not args.checkpoint.is_file():
        parser.error(f"Missing aerial ring checkpoint: {args.checkpoint}")
    log(f"Loading aerial ring predictor {args.checkpoint} | {backbone} | {args.device} | {total} cases")
    checkpoint = torch.load(args.checkpoint, map_location="cpu", weights_only=True)
    saved_config = {**checkpoint["cfg"], "backbone_id": backbone}
    valid_fields = {field.name for field in fields(AerialRingConfig)}
    model_config = AerialRingConfig(
        **{key: value for key, value in saved_config.items() if key in valid_fields}
    )
    model = AerialRingPredictor(model_config)
    missing, unexpected = model.load_state_dict(checkpoint["model_state"], strict=False)
    missing = [name for name in missing if not name.startswith("backbone.model.")]
    if missing or unexpected:
        raise RuntimeError(f"Checkpoint mismatch: missing={missing}, unexpected={unexpected}")
    model.to(args.device).eval()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    count = 0
    with (
        args.output.open("w", encoding="utf-8", buffering=1) as output,
        Progress("Aerial rings", total, not args.no_progress) as progress,
    ):
        progress.update(0, "cropping candidates")
        for case, record in enumerate(rows(args.search_results, args.limit), 1):
            for index, candidate in enumerate(record["candidates"]):
                crop = crop_at_candidate(
                    record["aerial"],
                    candidate["coordinate"],
                    size=640,
                )
                marked = draw_candidate_marker(crop.image, crop.coordinate)
                array = np.asarray(marked, dtype=np.float32) / 255.0
                image = torch.from_numpy(array).permute(2, 0, 1)
                image = ((image - IMAGENET_MEAN) / IMAGENET_STD)[None].to(args.device)
                coordinate = torch.tensor([crop.coordinate], dtype=torch.float32, device=args.device)
                ring = model.predict_meters(image, coordinate)[0]
                name = hashlib.sha256(f"{record['id']}:{index}".encode()).hexdigest()[:20] + ".npy"
                path = args.output_dir / name
                # Convert north-first queries to panorama-column order.
                np.save(path, uniform_to_panorama_layout(ring.cpu().numpy()))
                candidate["aerial_ring"] = str(path)
                count += 1
            output.write(json.dumps(record) + "\n")
            progress.update(case, f"{count} candidates")
    log(f"Saved {count} aerial rings | results {args.output}")


if __name__ == "__main__":
    main()
