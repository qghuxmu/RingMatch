from __future__ import annotations

import io
import json
import logging
import math
from collections import deque
from concurrent.futures import ProcessPoolExecutor
from contextlib import ExitStack
from itertools import islice
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile
from typing import Callable, Iterable, TypeVar

from tqdm import tqdm

from .vigor_pro import CITY_GSD, MosaicRecord, compose_mosaic, mosaic_filename

LOGGER = logging.getLogger(__name__)
T = TypeVar("T")
R = TypeVar("R")


def ordered_results(
    executor: ProcessPoolExecutor,
    function: Callable[[T], R],
    items: Iterable[T],
    max_pending: int,
) -> Iterable[R]:
    """Bound queued work while preserving input order."""
    iterator = iter(items)
    pending = deque(executor.submit(function, item) for item in islice(iterator, max_pending))
    while pending:
        yield pending.popleft().result()
        for item in islice(iterator, 1):
            pending.append(executor.submit(function, item))


def relative_path(value: str) -> str:
    if not isinstance(value, str) or not value or "\\" in value or ":" in value:
        raise ValueError(f"Expected a relative POSIX path: {value!r}")
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or str(path) != value or value == ".":
        raise ValueError(f"Expected a relative POSIX path: {value!r}")
    return value


def local_path(root: Path, value: str) -> Path:
    path = root / relative_path(value)
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError(f"Path escapes its data root: {value}")
    return path


def validate_meta(payload: dict) -> None:
    """Validate the VIGOR-Pro schema before any images are written."""
    if not isinstance(payload, dict) or not all(k in payload for k in ("info", "images", "annotations")):
        raise ValueError("Metadata must contain info, images, and annotations")
    if not isinstance(payload["images"], list) or not isinstance(payload["annotations"], list):
        raise ValueError("images and annotations must be lists")
    if not payload["images"] or not payload["annotations"]:
        raise ValueError("Metadata must contain at least one image and annotation")
    info = payload["info"]
    if info.get("name") != "VIGOR-Pro" or info.get("version") != "1.0":
        raise ValueError("Unsupported VIGOR-Pro metadata version")
    if info.get("protocol") not in {"same_area", "cross_area"} or info.get("split") not in {"train", "test"}:
        raise ValueError("Invalid metadata protocol or split")
    grid = info.get("grid_size")
    if grid not in {2, 5, 10}:
        raise ValueError("Unsupported mosaic geometry")
    if info["protocol"] == "same_area":
        cities = set(CITY_GSD)
    else:
        cities = {"NewYork", "Seattle"} if info["split"] == "train" else {"SanFrancisco", "Chicago"}
    images = {}
    filenames = set()
    for image in payload["images"]:
        if set(image) != {"id", "file_name", "city", "tiles"}:
            raise ValueError("Each image entry must contain id, file_name, city, and tiles")
        identifier = image["id"]
        if type(identifier) is not int or identifier in images:
            raise ValueError("Image IDs must be unique integers")
        city = image["city"]
        if city not in cities:
            raise ValueError(f"City {city} does not belong to the requested split")
        filename = relative_path(image["file_name"])
        if not filename.startswith(f"{city}/satellite/") or filename in filenames:
            raise ValueError(f"Invalid or duplicate mosaic filename: {filename}")
        if Path(filename).suffix.lower() not in {".png", ".jpg", ".jpeg"}:
            raise ValueError(f"Unsupported mosaic image format: {filename}")
        if len(image["tiles"]) != grid * grid:
            raise ValueError(f"Incomplete tile list for {filename}")
        for tile in image["tiles"]:
            if not relative_path(tile).startswith(f"{city}/satellite/"):
                raise ValueError(f"Invalid source tile: {tile}")
        images[identifier] = image
        filenames.add(filename)
    annotation_ids = set()
    referenced = set()
    for annotation in payload["annotations"]:
        identifier = annotation["id"]
        if type(identifier) is not int or identifier in annotation_ids:
            raise ValueError("Annotation IDs must be unique integers")
        if type(annotation["image_id"]) is not int:
            raise ValueError("Annotation image_id must be an integer")
        image = images.get(annotation["image_id"])
        if image is None:
            raise ValueError(f"Unknown annotation image_id: {annotation['image_id']}")
        city = image["city"]
        if not relative_path(annotation["panorama"]).startswith(f"{city}/panorama/"):
            raise ValueError("Panorama must reference the same city as its mosaic")
        row, col = annotation["anchor_row"], annotation["anchor_col"]
        if any(type(v) is not int or not 0 <= v < grid for v in (row, col)):
            raise ValueError("Anchor is outside the mosaic grid")
        if any(
            type(annotation[k]) not in (int, float) or not math.isfinite(annotation[k]) for k in ("x", "y")
        ):
            raise ValueError("Coordinates must be finite numbers")
        annotation_ids.add(identifier)
        referenced.add(image["id"])
    if referenced != set(images):
        raise ValueError("Every mosaic must have at least one annotation")


def render_meta_image(image: dict, info: dict, vigor_root: Path) -> bytes:
    """Render a fixed tile recipe without spatial lookup or random sampling."""
    grid_size = info["grid_size"]
    paths = [local_path(vigor_root, path) for path in image["tiles"]]
    grid = [paths[row * grid_size : (row + 1) * grid_size] for row in range(grid_size)]
    canvas = compose_mosaic(grid)
    buffer = io.BytesIO()
    image_format = "PNG" if Path(image["file_name"]).suffix.lower() == ".png" else "JPEG"
    canvas.save(buffer, format=image_format)
    return buffer.getvalue()


def _assign_mosaic_filenames(payload: dict) -> None:
    grid = payload["info"]["grid_size"]
    images = {image["id"]: image for image in payload["images"]}
    names = {}
    for annotation in payload["annotations"]:
        image = images[annotation["image_id"]]
        row, col = annotation["anchor_row"], annotation["anchor_col"]
        source = image["tiles"][row * grid + col]
        name = f"{image['city']}/satellite/{mosaic_filename(grid, row, col, source)}"
        if image["id"] in names and names[image["id"]] != name:
            raise ValueError("Annotations sharing a mosaic must use the same source-tile anchor")
        names[image["id"]] = name
    if len(set(names.values())) != len(names):
        raise ValueError("Multiple image entries resolve to the same mosaic filename")
    for image in payload["images"]:
        image["file_name"] = names[image["id"]]


_REBUILD_STATE: tuple[dict, Path, Path] | None = None


def _init_rebuild(info: dict, vigor_root: Path, output_dir: Path) -> None:
    global _REBUILD_STATE
    _REBUILD_STATE = info, vigor_root, output_dir


def _rebuild_image(image: dict) -> None:
    if _REBUILD_STATE is None:
        raise RuntimeError("Metadata reconstruction worker was not initialized")
    info, vigor_root, output_dir = _REBUILD_STATE
    encoded = render_meta_image(image, info, vigor_root)
    output = local_path(output_dir, image["file_name"])
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with NamedTemporaryFile(
            dir=output.parent, prefix=".vigor_pro_", suffix=".tmp", delete=False
        ) as handle:
            temporary_path = Path(handle.name)
            handle.write(encoded)
        temporary_path.replace(output)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def build_from_meta(
    path: Path,
    vigor_root: Path,
    output_dir: Path,
    num_workers: int = 32,
    expected: dict | None = None,
) -> list[MosaicRecord]:
    if num_workers < 1:
        raise ValueError("num_workers must be positive")
    LOGGER.info("Reading and validating VIGOR-Pro metadata: %s", path)
    with path.open(encoding="utf-8") as handle:
        payload = json.load(handle)
    validate_meta(payload)
    _assign_mosaic_filenames(payload)
    info = payload["info"]
    for key, value in (expected or {}).items():
        if value is not None and info[key] != value:
            raise ValueError(f"--{key.replace('_', '-')} does not match metadata: {info[key]}")
    vigor_root, output_dir = vigor_root.resolve(), output_dir.resolve()
    # Fail on missing inputs before starting reconstruction; no silent filtering.
    paths = {tile for image in payload["images"] for tile in image["tiles"]}
    paths.update(annotation["panorama"] for annotation in payload["annotations"])
    LOGGER.info("Checking %d source files under %s", len(paths), vigor_root)
    inputs = set()
    for relative in sorted(paths):
        source = local_path(vigor_root, relative)
        if not source.is_file():
            raise FileNotFoundError(f"Missing VIGOR source: {source}")
        inputs.add(source.resolve())
    for image in payload["images"]:
        if local_path(output_dir, image["file_name"]).resolve() in inputs:
            raise ValueError("Reconstruction outputs must not overwrite the original VIGOR sources")
    LOGGER.info(
        "Reconstructing from %s: protocol=%s split=%s grid=%dx%d images=%d samples=%d workers=%d",
        path,
        info["protocol"],
        info["split"],
        info["grid_size"],
        info["grid_size"],
        len(payload["images"]),
        len(payload["annotations"]),
        num_workers,
    )
    with ExitStack() as stack:
        if num_workers == 1:
            _init_rebuild(info, vigor_root, output_dir)
            results = map(_rebuild_image, payload["images"])
        else:
            executor = stack.enter_context(
                ProcessPoolExecutor(
                    max_workers=num_workers,
                    initializer=_init_rebuild,
                    initargs=(info, vigor_root, output_dir),
                )
            )
            results = ordered_results(executor, _rebuild_image, payload["images"], 2 * num_workers)
        for _ in tqdm(
            results,
            total=len(payload["images"]),
            desc="Reconstructing VIGOR-Pro",
            unit="image",
            dynamic_ncols=True,
        ):
            pass
    images = {image["id"]: image for image in payload["images"]}
    records = []
    for annotation in payload["annotations"]:
        image = images[annotation["image_id"]]
        records.append(
            MosaicRecord(
                panorama=str(local_path(vigor_root, annotation["panorama"])),
                aerial=str(local_path(output_dir, image["file_name"])),
                city=image["city"],
                grid_size=info["grid_size"],
                anchor_row=annotation["anchor_row"],
                anchor_col=annotation["anchor_col"],
                x=annotation["x"],
                y=annotation["y"],
                source_satellite=PurePosixPath(
                    image["tiles"][annotation["anchor_row"] * info["grid_size"] + annotation["anchor_col"]]
                ).name,
                constituent_tiles=tuple(str(local_path(vigor_root, tile)) for tile in image["tiles"]),
            )
        )
    return records
