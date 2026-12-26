"""Pixel budget applied to each image before Qwen's patch-grid resize."""

from __future__ import annotations

import math

from PIL import Image


def budget_size(size: tuple[int, int], max_pixels: int, min_pixels: int = 1024) -> tuple[int, int]:
    if not 0 < min_pixels <= max_pixels:
        raise ValueError("Expected 0 < min_pixels <= max_pixels")
    width, height = size
    pixels = width * height
    scale = math.sqrt(min(max(pixels, min_pixels), max_pixels) / pixels)
    width, height = max(28, int(width * scale)), max(28, int(height * scale))
    if width > 200 * height:
        width = 180 * height
    elif height > 200 * width:
        height = 180 * width
    return width, height


def regularize_image(image: Image.Image, max_pixels: int) -> Image.Image:
    size = budget_size(image.size, max_pixels)
    return image if image.size == size else image.resize(size, Image.Resampling.BICUBIC)
