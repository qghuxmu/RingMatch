"""Render the visual evidence supplied to the six-image verifier."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from typing import Sequence

import numpy as np
from PIL import Image, ImageDraw

from ringmatch.depth_ring.crop import crop_at_candidate
from ringmatch.depth_ring.geometry import panorama_to_uniform_layout

COLORS = {"A": (255, 50, 50), "B": (50, 100, 255)}
CURVES = {"A": "#d62728", "B": "#1f77b4"}


def _dot(image: Image.Image, x: float, y: float, label: str) -> None:
    ImageDraw.Draw(image).ellipse((x - 12, y - 12, x + 12, y + 12), fill=COLORS[label])


def _jpeg(image: Image.Image) -> Image.Image:
    # Match the encoding of the annotated satellite images used by the verifier.
    with BytesIO() as stream:
        image.save(stream, format="JPEG", quality=92)
        stream.seek(0)
        return Image.open(stream).convert("RGB")


def mark_candidates(
    image_or_path: str | Path | Image.Image, candidates: Sequence[Sequence[float]]
) -> Image.Image:
    image = (image_or_path if isinstance(image_or_path, Image.Image) else Image.open(image_or_path)).convert(
        "RGB"
    )
    for label, (x, y) in zip(("A", "B"), candidates, strict=True):
        _dot(image, x * image.width / 1000, y * image.height / 1000, label)
    return _jpeg(image)


def marked_crop(
    image_or_path: str | Path | Image.Image, coordinate: Sequence[float], label: str, size: int = 640
) -> Image.Image:
    crop = crop_at_candidate(image_or_path, coordinate, size=size)
    _dot(crop.image, crop.coordinate[0] * size, crop.coordinate[1] * size, label)
    return _jpeg(crop.image)


def ring_plot(ground_ring: np.ndarray, aerial_ring: np.ndarray, label: str) -> Image.Image:
    """Render north at the top with a shared 80 m ceiling for both candidates."""
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    if ground_ring.ndim != 1 or not ground_ring.size or ground_ring.shape != aerial_ring.shape:
        raise ValueError("Expected two nonempty rings of equal length")
    figure = Figure(figsize=(5.12, 5.12), dpi=100)
    canvas = FigureCanvasAgg(figure)
    axes = figure.add_subplot(projection="polar")
    figure.subplots_adjust(left=0.08, right=0.92, bottom=0.08, top=0.92)
    axes.set_theta_zero_location("N")
    axes.set_theta_direction(-1)
    n = len(ground_ring)
    theta = (np.arange(n) + 0.5) * (2 * np.pi / n)
    for name, ring, color, width in (
        ("Pano", ground_ring, "black", 2.0),
        (label, aerial_ring, CURVES[label], 1.4),
    ):
        values = panorama_to_uniform_layout(np.asarray(ring, dtype=np.float64))
        values = np.where(np.isfinite(values), np.minimum(values, 80), np.nan)
        axes.plot(np.r_[theta, theta[0]], np.r_[values, values[0]], color=color, linewidth=width, label=name)
    axes.set_rmax(80)
    axes.set_rgrids([20, 40, 60, 80], angle=45, fontsize=8, color="gray")
    axes.set_thetagrids([0, 90, 180, 270], labels=["N", "E", "S", "W"], fontsize=11)
    axes.tick_params(axis="both", pad=2)
    axes.legend(
        loc="upper right",
        bbox_to_anchor=(1.05, 1.08),
        fontsize=11,
        framealpha=0.85,
        borderpad=0.3,
        handlelength=1.2,
    )
    axes.grid(True, alpha=0.4)
    canvas.draw()
    return Image.fromarray(np.asarray(canvas.buffer_rgba())).convert("RGB")
