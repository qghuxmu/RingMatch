from __future__ import annotations

import hashlib
import json
import logging
import math
from collections import deque
from concurrent.futures import ProcessPoolExecutor
from contextlib import ExitStack
from dataclasses import asdict, dataclass
from itertools import islice
from pathlib import Path
from random import Random
from tempfile import NamedTemporaryFile
from time import monotonic
from typing import Iterable

import numpy as np
from PIL import Image
from scipy.spatial import cKDTree
from tqdm import tqdm

from .coordinates import mosaic_side, tile_label_to_normalized

LOGGER = logging.getLogger(__name__)


CITY_GSD = {
    "NewYork": 0.113248,
    "Seattle": 0.100817,
    "SanFrancisco": 0.118141,
    "Chicago": 0.111262,
}


def mosaic_filename(grid_size: int, row: int, col: int, source_satellite: str | Path) -> str:
    return f"{grid_size}x{grid_size}_{row}_{col}_{Path(source_satellite).name}"


def compose_mosaic(grid: list[list[Path]], tile_size: int = 640, overlap: float = 0.5) -> Image.Image:
    side = mosaic_side(len(grid), tile_size, overlap)
    stride = round(tile_size * (1.0 - overlap))
    canvas = Image.new("RGB", (side, side))
    for row, items in enumerate(grid):
        for col, path in enumerate(items):
            with Image.open(path) as tile:
                tile = tile.convert("RGB")
                if tile.size != (tile_size, tile_size):
                    raise ValueError(f"Unexpected tile size {tile.size}: {path}")
                canvas.paste(tile, (col * stride, row * stride))
    return canvas


def parse_satellite_gps(path: str | Path) -> tuple[float, float]:
    stem = Path(path).stem
    tail = stem.split("satellite_", 1)[-1]
    parts = tail.split("_")
    if len(parts) < 2:
        raise ValueError(f"Cannot parse GPS from {path}")
    return float(parts[0]), float(parts[1])


def _to_local_xy(lat: np.ndarray, lon: np.ndarray) -> np.ndarray:
    ref_lat = float(np.mean(lat))
    x = np.deg2rad(lon) * 6_371_000.0 * math.cos(math.radians(ref_lat))
    y = np.deg2rad(lat) * 6_371_000.0
    return np.stack([x, y], axis=1)


@dataclass(frozen=True)
class SourcePair:
    panorama: str
    satellite: str
    dx: float
    dy: float


@dataclass(frozen=True)
class MosaicRecord:
    panorama: str
    aerial: str
    city: str
    grid_size: int
    anchor_row: int
    anchor_col: int
    x: float
    y: float
    source_satellite: str
    constituent_tiles: tuple[str, ...]


def read_vigor_split(path: str | Path) -> Iterable[SourcePair]:
    """Read VIGOR lines: panorama followed by repeated (satellite, dy, dx)."""
    with Path(path).open("r", encoding="utf-8") as handle:
        for line in handle:
            fields = line.strip().split()
            if not fields:
                continue
            if (len(fields) - 1) % 3:
                raise ValueError(f"Malformed split line in {path}: {line[:120]}")
            for index in range(1, len(fields), 3):
                # Official VIGOR labels store (dy, dx) after each satellite name.
                yield SourcePair(fields[0], fields[index], float(fields[index + 2]), float(fields[index + 1]))


class VigorProBuilder:
    """Construct the paper's complete VIGOR-Pro mosaics without visualization marks."""

    def __init__(
        self,
        satellite_dir: str | Path,
        grid_size: int,
        city: str,
        tolerance_m: float = 10.0,
        overlap: float = 0.5,
        tile_size: int = 640,
        seed: int = 42,
    ) -> None:
        if grid_size not in {2, 5, 10}:
            raise ValueError("Paper protocol uses grid sizes 2, 5, and 10")
        if tolerance_m != 10.0 or overlap != 0.5:
            raise ValueError("VIGOR-Pro protocol fixes tolerance=10 m and overlap=0.5")
        self.root = Path(satellite_dir)
        self.grid_size = grid_size
        self.city = city
        self.tolerance_m = tolerance_m
        self.overlap = overlap
        self.tile_size = tile_size
        self.seed = seed
        self.stride = round(tile_size * (1.0 - overlap))
        self.step_m = self.stride * CITY_GSD[city]
        started = monotonic()
        LOGGER.info("%s: indexing satellite tiles in %s", self.city, self.root)
        self.paths = sorted(p for p in self.root.iterdir() if p.suffix.lower() in {".jpg", ".jpeg", ".png"})
        if not self.paths:
            raise ValueError(f"No satellite tiles found in {self.root}")
        gps = np.asarray([parse_satellite_gps(p) for p in self.paths], dtype=np.float64)
        self.xy = _to_local_xy(gps[:, 0], gps[:, 1])
        self.tree = cKDTree(self.xy)
        self.path_to_index = {p.name: i for i, p in enumerate(self.paths)}
        LOGGER.info("%s: indexed %d tiles in %.1fs", self.city, len(self.paths), monotonic() - started)

    def _anchor(self, pair: SourcePair) -> tuple[int, int]:
        digest = hashlib.sha256(f"{self.seed}:{pair.panorama}:{pair.satellite}".encode()).digest()
        rng = Random(int.from_bytes(digest[:8], "big"))
        return rng.randrange(self.grid_size), rng.randrange(self.grid_size)

    def _resolve_grid(self, source_index: int, row: int, col: int) -> list[list[Path]] | None:
        center = self.xy[source_index]
        targets = []
        for r in range(self.grid_size):
            for c in range(self.grid_size):
                targets.append(center + np.asarray([(c - col) * self.step_m, -(r - row) * self.step_m]))
        distances, indices = self.tree.query(np.asarray(targets), k=1)
        if np.any(distances >= self.tolerance_m):
            return None
        flat = [self.paths[int(i)] for i in indices]
        return [flat[r * self.grid_size : (r + 1) * self.grid_size] for r in range(self.grid_size)]

    def _stitch(self, grid: list[list[Path]], output: Path) -> None:
        canvas = compose_mosaic(grid, self.tile_size, self.overlap)
        output.parent.mkdir(parents=True, exist_ok=True)
        # Several panorama pairs may share a mosaic filename.
        temporary_path = None
        try:
            with NamedTemporaryFile(
                dir=output.parent, prefix=".vigor_pro_", suffix=".tmp", delete=False
            ) as handle:
                temporary_path = Path(handle.name)
                image_format = "PNG" if output.suffix.lower() == ".png" else "JPEG"
                canvas.save(handle, format=image_format)
            temporary_path.replace(output)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

    def _build_pair(self, pair: SourcePair, output_dir: Path) -> tuple[MosaicRecord | None, str]:
        source_index = self.path_to_index.get(Path(pair.satellite).name)
        if source_index is None:
            return None, "missing"
        row, col = self._anchor(pair)
        grid = self._resolve_grid(source_index, row, col)
        if grid is None:
            return None, "incomplete"
        name = mosaic_filename(self.grid_size, row, col, pair.satellite)
        aerial = output_dir / self.city / "satellite" / name
        self._stitch(grid, aerial)
        x, y = tile_label_to_normalized(
            pair.dx, pair.dy, row, col, self.grid_size, self.tile_size, self.overlap
        )
        return MosaicRecord(
            pair.panorama,
            str(aerial),
            self.city,
            self.grid_size,
            row,
            col,
            x,
            y,
            pair.satellite,
            tuple(str(path) for grid_row in grid for path in grid_row),
        ), "built"

    def build(
        self,
        pairs: Iterable[SourcePair],
        output_dir: str | Path,
        *,
        total: int | None = None,
        num_workers: int = 32,
    ) -> list[MosaicRecord]:
        if num_workers < 1:
            raise ValueError("num_workers must be positive")
        output_dir = Path(output_dir)
        records = []
        started = monotonic()
        processed = missing_satellite = incomplete_grid = 0
        with ExitStack() as stack:
            if num_workers == 1:
                results = (self._build_pair(pair, output_dir) for pair in pairs)
            else:
                executor = stack.enter_context(
                    ProcessPoolExecutor(
                        max_workers=num_workers,
                        initializer=_init_worker,
                        initargs=(self, output_dir),
                    )
                )
                results = _parallel_results(executor, pairs, max_pending=2 * num_workers)
            progress = stack.enter_context(
                tqdm(
                    results,
                    total=total,
                    desc=f"{self.city} {self.grid_size}x{self.grid_size}",
                    unit="pair",
                    dynamic_ncols=True,
                    mininterval=1.0,
                )
            )
            for record, status in progress:
                processed += 1
                if status == "missing":
                    missing_satellite += 1
                elif status == "incomplete":
                    incomplete_grid += 1
                elif record is not None:
                    records.append(record)
                progress.set_postfix(
                    built=len(records),
                    missing=missing_satellite,
                    incomplete=incomplete_grid,
                    refresh=False,
                )
        LOGGER.info(
            "%s: completed processed=%d built=%d skipped_missing_satellite=%d "
            "skipped_incomplete_grid=%d elapsed=%.1fs",
            self.city,
            processed,
            len(records),
            missing_satellite,
            incomplete_grid,
            monotonic() - started,
        )
        if not records:
            LOGGER.warning("%s: no samples produced; check the split and satellite coverage", self.city)
        return records


_WORKER_STATE: tuple[VigorProBuilder, Path] | None = None


def _init_worker(builder: VigorProBuilder, output_dir: Path) -> None:
    global _WORKER_STATE
    _WORKER_STATE = builder, output_dir


def _build_in_worker(pair: SourcePair) -> tuple[MosaicRecord | None, str]:
    if _WORKER_STATE is None:
        raise RuntimeError("VIGOR-Pro worker was not initialized")
    builder, output_dir = _WORKER_STATE
    return builder._build_pair(pair, output_dir)


def _parallel_results(
    executor: ProcessPoolExecutor,
    pairs: Iterable[SourcePair],
    max_pending: int,
) -> Iterable[tuple[MosaicRecord | None, str]]:
    # Bound queued work and consume in input order for a deterministic manifest.
    iterator = iter(pairs)
    pending = deque(executor.submit(_build_in_worker, pair) for pair in islice(iterator, max_pending))
    while pending:
        yield pending.popleft().result()
        for pair in islice(iterator, 1):
            pending.append(executor.submit(_build_in_worker, pair))


def write_manifest(records: Iterable[MosaicRecord], path: str | Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(asdict(record), ensure_ascii=False) + "\n")
