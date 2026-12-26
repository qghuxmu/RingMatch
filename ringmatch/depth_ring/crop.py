from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from PIL import Image, ImageDraw


@dataclass(frozen=True)
class CandidateCrop:
    image: Image.Image
    coordinate: tuple[float, float]
    source_box: tuple[int, int, int, int]


def draw_candidate_marker(
    image: Image.Image,
    coordinate: Sequence[float],
    color: tuple[int, int, int] = (255, 0, 255),
    arm: int = 6,
    width: int = 2,
) -> Image.Image:
    """Draw the predictor's candidate cross on a copy of a crop."""
    marked = image.copy()
    center_x = float(coordinate[0]) * marked.width
    center_y = float(coordinate[1]) * marked.height
    draw = ImageDraw.Draw(marked)
    draw.line(
        [(center_x - arm, center_y), (center_x + arm, center_y)],
        fill=color,
        width=width,
    )
    draw.line(
        [(center_x, center_y - arm), (center_x, center_y + arm)],
        fill=color,
        width=width,
    )
    return marked


def crop_at_candidate(
    image_or_path: str | Path | Image.Image,
    coordinate: Sequence[float],
    size: int = 640,
) -> CandidateCrop:
    """Extract a fixed crop, shifting it inward at image boundaries."""
    image = (
        Image.open(image_or_path).convert("RGB")
        if not isinstance(image_or_path, Image.Image)
        else image_or_path.convert("RGB")
    )
    width, height = image.size
    crop_width, crop_height = min(size, width), min(size, height)
    center_x = float(coordinate[0]) / 1000.0 * width
    center_y = float(coordinate[1]) / 1000.0 * height
    left = min(max(round(center_x - crop_width / 2.0), 0), width - crop_width)
    top = min(max(round(center_y - crop_height / 2.0), 0), height - crop_height)
    right, bottom = left + crop_width, top + crop_height
    crop = image.crop((left, top, right, bottom))
    local_x = (center_x - left) / crop_width
    local_y = (center_y - top) / crop_height
    if crop.size != (size, size):
        crop = crop.resize((size, size), Image.Resampling.LANCZOS)
    return CandidateCrop(crop, (local_x, local_y), (left, top, right, bottom))
