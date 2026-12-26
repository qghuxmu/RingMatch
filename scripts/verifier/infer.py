#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from ringmatch.config import load_config
from ringmatch.evaluation import localization_error_m, metrics, write_summary
from ringmatch.runtime import Progress, log, prepare_output, resolve_model, rows
from ringmatch.verifier.inference import verify_case
from ringmatch.verifier.model import VERIFIER_MAX_PIXELS, VLLMVerifier


def main() -> None:
    parser = argparse.ArgumentParser(description="Verify the two highest-ranked search candidates.")
    parser.add_argument("--search-results", type=Path, required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--tensor-parallel-size", type=int, default=1)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--no-progress", action="store_true")
    args = parser.parse_args()
    if args.tensor_parallel_size < 1:
        parser.error("--tensor-parallel-size must be positive")
    try:
        total = prepare_output(args.search_results, args.output, args.limit)
        model = resolve_model(args.model, args.offline)
    except ValueError as exc:
        parser.error(str(exc))
    cfg = load_config(args.config)["verifier"]
    threshold = float(cfg["min_candidate_separation_m"])
    log(f"Verification | {total} cases | separation >= {threshold:g} m | TP={args.tensor_parallel_size}")
    verifier = None

    def select(*inputs):
        nonlocal verifier
        if verifier is None:
            log(f"Loading verifier {model}")
            verifier = VLLMVerifier(
                model,
                tensor_parallel_size=args.tensor_parallel_size,
                crop_size=cfg["candidate_crop_size"],
                image_max_pixels=int(cfg.get("image_max_pixels", VERIFIER_MAX_PIXELS)),
                seed=cfg["seed"],
            )
        return verifier.select(*inputs)

    counts = Counter()
    errors = []
    pairs = 0
    with (
        args.output.open("w", encoding="utf-8", buffering=1) as output,
        Progress("Verification", total, not args.no_progress) as progress,
    ):
        progress.update(0, "checking candidate pairs")
        for index, record in enumerate(rows(args.search_results, args.limit), 1):
            result = verify_case(record, select, pairs, cfg["seed"], threshold)
            status = result["verification_status"]
            counts[status] += 1
            pairs += int(bool(result["verifier_ranks"]))
            if status == "parse_fallback":
                log(f"Unparsed verifier answer for {record['id']} | keeping top 1")
            if result["prediction"] is not None:
                errors.append(
                    localization_error_m(
                        result["prediction"],
                        record["ground_truth"],
                        record["grid_size"],
                        record["gsd_m_per_px"],
                    )
                )
            output.write(json.dumps(result) + "\n")
            progress.update(
                index,
                f"verified {counts['verified']} | skipped {index - pairs} "
                f"| fallback {counts['parse_fallback']}",
            )
    log("Decisions | " + " | ".join(f"{key} {value}" for key, value in sorted(counts.items())))
    write_summary(
        args.output,
        dict(
            total=total,
            successful=len(errors),
            failed=total - len(errors),
            min_candidate_separation_m=threshold,
            decisions=counts,
            final=metrics(errors, total),
        ),
    )


if __name__ == "__main__":
    main()
