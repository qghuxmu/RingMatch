#!/usr/bin/env python3
from __future__ import annotations

import argparse
import logging
from dataclasses import replace
from pathlib import Path
from time import monotonic

from ringmatch.config import load_config
from ringmatch.data.meta import build_from_meta
from ringmatch.data.vigor_pro import VigorProBuilder, read_vigor_split, write_manifest

ALL_CITIES = ("Chicago", "NewYork", "SanFrancisco", "Seattle")
CROSS_AREA_CITIES = {
    "train": ("NewYork", "Seattle"),
    "test": ("SanFrancisco", "Chicago"),
}
LOGGER = logging.getLogger(__name__)


def protocol_cities(protocol: str, split: str) -> tuple[str, ...]:
    return ALL_CITIES if protocol == "same_area" else CROSS_AREA_CITIES[split]


def resolve_split_files(
    vigor_root: Path, split_dir: Path | None, protocol: str, split: str
) -> dict[str, Path]:
    """Select one complete set of corrected labels before building any mosaics."""
    cities = protocol_cities(protocol, split)
    stem = f"same_area_balanced_{split}" if protocol == "same_area" else "pano_label_balanced"
    roots = [split_dir] if split_dir is not None else [
        vigor_root / "splits_corrected",
        vigor_root / "splits__corrected",
    ]
    for root in roots:
        # Preserve existing installations and accept SliceMatch's double underscores.
        for suffix in ("_corrected.txt", "__corrected.txt"):
            files = {city: root / city / f"{stem}{suffix}" for city in cities}
            if all(path.is_file() for path in files.values()):
                return files
    raise FileNotFoundError(
        f"Missing SliceMatch labels for {protocol} {split}. "
        f"Expected <city>/{stem}__corrected.txt for {', '.join(cities)} "
        f"under {' or '.join(map(str, roots))}. "
        "See guides/data.md or use --split-dir to select the corrected labels."
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Build one protocol split and scale of VIGOR-Pro.")
    parser.add_argument("--vigor-root", type=Path, required=True)
    parser.add_argument(
        "--from-meta", type=Path, help="Reconstruct the fixed samples in a VIGOR-Pro metadata JSON file."
    )
    parser.add_argument("--protocol", choices=["same_area", "cross_area"])
    parser.add_argument("--split", choices=["train", "test"])
    parser.add_argument(
        "--split-dir",
        type=Path,
        default=None,
        help=(
            "SliceMatch label directory with one folder per city "
            "(default: splits_corrected or splits__corrected under --vigor-root)."
        ),
    )
    parser.add_argument("--grid-size", type=int, choices=[2, 5, 10])
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument(
        "--num-workers",
        type=int,
        default=32,
        help="Number of worker processes; use 1 for serial execution (default: 32).",
    )
    parser.add_argument("--config", type=Path, default=Path("configs/data/vigor_pro.yaml"))
    args = parser.parse_args()
    if args.num_workers < 1:
        parser.error("--num-workers must be positive")
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
    )
    started = monotonic()
    if args.from_meta is not None:
        if args.split_dir is not None:
            parser.error("--split-dir is not used with --from-meta")
        if args.manifest.resolve() == args.from_meta.resolve():
            parser.error("--manifest must not overwrite --from-meta")
        records = build_from_meta(
            args.from_meta,
            args.vigor_root,
            args.output_dir,
            args.num_workers,
            expected={"protocol": args.protocol, "split": args.split, "grid_size": args.grid_size},
        )
        write_manifest(records, args.manifest)
        LOGGER.info(
            "Completed: samples=%d elapsed=%.1fs manifest=%s",
            len(records),
            monotonic() - started,
            args.manifest,
        )
        return
    if args.protocol is None or args.split is None or args.grid_size is None:
        parser.error("--protocol, --split, and --grid-size are required without --from-meta")
    protocol = load_config(args.config)["data"]
    if args.grid_size not in protocol["grids"]:
        raise ValueError(f"Grid {args.grid_size} is not part of the configured protocol")

    try:
        split_files = resolve_split_files(args.vigor_root, args.split_dir, args.protocol, args.split)
    except FileNotFoundError as exc:
        parser.error(str(exc))
    LOGGER.info(
        "Building VIGOR-Pro: protocol=%s split=%s grid=%dx%d seed=%d workers=%d",
        args.protocol,
        args.split,
        args.grid_size,
        args.grid_size,
        args.seed,
        args.num_workers,
    )
    LOGGER.info("Inputs: vigor_root=%s", args.vigor_root)
    LOGGER.info("Outputs: images=%s manifest=%s", args.output_dir, args.manifest)
    records = []
    for index, (city, split_file) in enumerate(split_files.items(), start=1):
        LOGGER.info("City %d/%d: %s; reading %s", index, len(split_files), city, split_file)
        pair_count = sum(1 for _ in read_vigor_split(split_file))
        builder = VigorProBuilder(
            args.vigor_root / city / "satellite",
            args.grid_size,
            city,
            tolerance_m=float(protocol["neighbor_tolerance_m"]),
            overlap=float(protocol["overlap"]),
            seed=args.seed,
        )
        city_records = builder.build(
            read_vigor_split(split_file), args.output_dir, total=pair_count, num_workers=args.num_workers
        )
        panorama_dir = args.vigor_root / city / "panorama"
        records.extend(
            replace(record, panorama=str(panorama_dir / record.panorama)) for record in city_records
        )
    LOGGER.info("Writing manifest: %s (%d samples)", args.manifest, len(records))
    write_manifest(records, args.manifest)
    LOGGER.info(
        "Completed: samples=%d cities=%d elapsed=%.1fs manifest=%s",
        len(records),
        len(split_files),
        monotonic() - started,
        args.manifest,
    )


if __name__ == "__main__":
    main()
