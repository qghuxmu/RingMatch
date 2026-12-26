#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import asdict
from pathlib import Path

from ringmatch.config import load_config
from ringmatch.data.vigor_pro import CITY_GSD
from ringmatch.evaluation import summarize_search_file, write_summary
from ringmatch.runtime import Progress, log, prepare_output, resolve_model, rows
from ringmatch.search.branch_and_zoom import SEARCH_MAX_PIXELS, VLLMSearchEngine

GRID_TO_SCALE = {2: 100, 5: 200, 10: 400}


def record_identifier(record: dict) -> str:
    if "id" in record:
        return str(record["id"])
    material = f"{record['city']}:{record['grid_size']}:{record['panorama']}:{record['aerial']}"
    return hashlib.sha256(material.encode()).hexdigest()[:20]


def write_progress(path: Path | None, state: dict) -> None:
    if path is not None:
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(state), encoding="utf-8")
        temporary.replace(path)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run branch-and-zoom inference without rings or a verifier.")
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--tensor-parallel-size", type=int, default=1)
    parser.add_argument(
        "--limit", type=int, default=0, help="First N nonempty manifest records; 0 means all."
    )
    parser.add_argument("--max-new-tokens", type=int, default=2048)
    parser.add_argument("--gpu-memory-utilization", type=float, default=0.9)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--no-progress", action="store_true")
    parser.add_argument("--progress-file", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.limit < 0 or args.tensor_parallel_size < 1 or args.max_new_tokens < 1:
        parser.error("limit must be nonnegative; TP size and max-new-tokens must be positive")
    if not 0 < args.gpu_memory_utilization <= 1:
        parser.error("gpu-memory-utilization must be in (0, 1]")
    try:
        args.model = resolve_model(args.model, args.offline)
        total = prepare_output(args.manifest, args.output, args.limit)
    except ValueError as exc:
        parser.error(str(exc))
    grids = {int(row["grid_size"]) for row in rows(args.manifest, args.limit)}
    if grids - GRID_TO_SCALE.keys():
        parser.error(f"Unsupported grids: {grids - GRID_TO_SCALE.keys()}")
    if args.progress_file:
        args.progress_file.parent.mkdir(parents=True, exist_ok=True)
    state = dict(phase="loading", completed=0, total=total)
    write_progress(args.progress_file, state)
    search_config = load_config(args.config)["search"]
    log(
        f"Loading search model {args.model} | {total} cases | TP={args.tensor_parallel_size} "
        f"| samples/node={search_config['samples_per_node']} | budget={search_config['pruning_budget']}"
    )
    engine = VLLMSearchEngine(
        args.model,
        tensor_parallel_size=args.tensor_parallel_size,
        max_new_tokens=args.max_new_tokens,
        image_max_pixels=int(search_config.get("image_max_pixels", SEARCH_MAX_PIXELS)),
        gpu_memory_utilization=args.gpu_memory_utilization,
        seed=args.seed,
    )
    requested = valid = 0
    with (
        args.output.open("w", encoding="utf-8", buffering=1) as output,
        Progress("Search cases", total, not args.no_progress) as progress,
    ):
        for index, record in enumerate(rows(args.manifest, args.limit)):
            scale = GRID_TO_SCALE[int(record["grid_size"])]
            state = dict(phase="search", completed=index, total=total, sample=index + 1)
            write_progress(args.progress_file, state)

            def on_node(event):
                nonlocal requested, valid
                if "valid" in event:
                    requested += event["requested"]
                    valid += event["valid"]
                detail = (
                    f"Level {event['level']}/{event['levels']} · {event['scale']:g} m "
                    f"| node {event['node']}/{event['nodes']}"
                )
                if requested:
                    detail += f" | parsed {valid}/{requested}"
                progress.update(index, detail)
                write_progress(args.progress_file, {**state, **event})

            candidates = engine.search(
                record["panorama"],
                record["aerial"],
                search_config["schedules"][scale],
                samples_per_node=int(search_config["samples_per_node"]),
                pruning_budget=int(search_config["pruning_budget"]),
                candidate_count=int(search_config["candidate_count"]),
                progress_callback=on_node,
            )
            payload = {
                **record,
                "id": record_identifier(record),
                "gsd_m_per_px": CITY_GSD[record["city"]],
                "ground_truth": [record["x"], record["y"]],
                "candidates": [asdict(candidate) for candidate in candidates],
                "search_status": "ok" if candidates else "no_candidates",
            }
            output.write(json.dumps(payload) + "\n")
            if not candidates:
                log(f"No candidates for record {index} ({payload['id']}); saved as a failed case.")
            progress.update(index + 1, f"parsed {valid}/{requested}")
            state = dict(phase="search", completed=index + 1, total=total)
            write_progress(args.progress_file, state)
    summary = summarize_search_file(args.output)
    summary["sampling"] = dict(requested=requested, valid=valid, rejected=requested - valid)
    write_summary(args.output, summary)
    write_progress(args.progress_file, dict(phase="done", completed=total, total=total))


if __name__ == "__main__":
    main()
