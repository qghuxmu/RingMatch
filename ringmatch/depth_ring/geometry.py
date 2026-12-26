from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

import numpy as np
from PIL import Image


@dataclass(frozen=True)
class GroundRingConfig:
    view_size: int = 512
    yaws_deg: tuple[float, ...] = (0.0, 90.0, 180.0, 270.0)
    horizontal_fov_deg: float = 90.0
    horizon_half_band: int = 8
    stored_bins: int = 720
    azimuth_bins: int = 360
    max_depth_m: float = 80.0


def equirectangular_to_perspective(
    panorama: Image.Image | np.ndarray,
    yaw_deg: float,
    output_size: int = 512,
    horizontal_fov_deg: float = 90.0,
) -> Image.Image:
    """Render a zero-pitch rectilinear view from a north-aligned panorama.

    The panorama center column is north and azimuth increases clockwise.
    """
    pixels = np.asarray(panorama.convert("RGB") if isinstance(panorama, Image.Image) else panorama)
    height, width = pixels.shape[:2]
    focal = output_size / (2 * float(np.tan(np.deg2rad(horizontal_fov_deg) / 2)))
    axis = (np.arange(output_size, dtype=np.float32) - output_size / 2) / focal
    right, down = np.meshgrid(axis, axis)
    yaw = np.deg2rad(yaw_deg)
    east = right * np.cos(yaw) + np.sin(yaw)
    north = np.cos(yaw) - right * np.sin(yaw)
    longitude = np.arctan2(east, north)
    latitude = np.arctan2(-down, np.sqrt(east**2 + north**2))
    u = (longitude / (2 * np.pi) + 0.5) * width
    v = (0.5 - latitude / np.pi) * height

    # Interpolate across the panorama seam, clamping only latitude.
    x, y = np.floor(u).astype(int), np.floor(v).astype(int)
    dx = (u - x).astype(np.float32)[..., None]
    dy = (v - y).astype(np.float32)[..., None]
    left, right = x % width, (x + 1) % width
    top, bottom = y.clip(0, height - 1), (y + 1).clip(0, height - 1)
    rgb = (
        pixels[top, left] * (1 - dx) * (1 - dy)
        + pixels[top, right] * dx * (1 - dy)
        + pixels[bottom, left] * (1 - dx) * dy
        + pixels[bottom, right] * dx * dy
    )
    return Image.fromarray(rgb.clip(0, 255).astype(np.uint8))


def column_azimuths(
    yaw_deg: float,
    width: int = 512,
    horizontal_fov_deg: float = 90.0,
) -> np.ndarray:
    f = width / (2.0 * np.tan(np.deg2rad(horizontal_fov_deg) / 2.0))
    columns = np.arange(width, dtype=np.float64)
    return np.mod(yaw_deg + np.rad2deg(np.arctan((columns - width / 2.0) / f)), 360.0)


def uniform_to_panorama_layout(ring: np.ndarray) -> np.ndarray:
    """Convert north-first azimuth order to panorama-column order."""
    values = np.asarray(ring)
    if values.shape[-1] % 2:
        raise ValueError("Panorama-aligned rings require an even number of bins")
    return np.roll(values, values.shape[-1] // 2, axis=-1)


def panorama_to_uniform_layout(ring: np.ndarray) -> np.ndarray:
    """Convert panorama-column order to north-first azimuth order."""
    values = np.asarray(ring)
    if values.shape[-1] % 2:
        raise ValueError("Panorama-aligned rings require an even number of bins")
    return np.roll(values, -(values.shape[-1] // 2), axis=-1)


def aggregate_perspective_depths(
    depth_maps: Sequence[np.ndarray],
    config: GroundRingConfig = GroundRingConfig(),
) -> np.ndarray:
    """Pool four views into panorama-column layout, with north at index N/2."""
    if len(depth_maps) != len(config.yaws_deg):
        raise ValueError(f"Expected {len(config.yaws_deg)} depth maps")
    totals = np.zeros(config.stored_bins, dtype=np.float64)
    counts = np.zeros(config.stored_bins, dtype=np.int64)
    for yaw, depth in zip(config.yaws_deg, depth_maps):
        depth = np.asarray(depth, dtype=np.float32)
        if depth.ndim != 2:
            raise ValueError("Each depth map must be HxW")
        center = depth.shape[0] // 2
        lo = max(0, center - config.horizon_half_band)
        hi = min(depth.shape[0], center + config.horizon_half_band + 1)
        column_depth = np.nanmedian(depth[lo:hi], axis=0)
        azimuths = column_azimuths(yaw, depth.shape[1], config.horizontal_fov_deg)
        indices = np.mod(
            np.floor(azimuths / (360.0 / config.stored_bins)).astype(int),
            config.stored_bins,
        )
        valid = np.isfinite(column_depth) & (column_depth > 0)
        np.add.at(totals, indices[valid], column_depth[valid])
        np.add.at(counts, indices[valid], 1)
    if not counts.any():
        raise ValueError("No valid metric depth values were found")
    # Preserve the reference two-step reduction. First store horizon values
    # in panorama-column order, then group those columns by output azimuth.
    stored = uniform_to_panorama_layout((totals / np.maximum(counts, 1)).astype(np.float32))
    angles = ((np.arange(config.stored_bins) / config.stored_bins - 0.5) * 360) % 360
    bins = np.floor(angles / (360.0 / config.azimuth_bins)).astype(int) % config.azimuth_bins
    sums = np.bincount(bins, weights=stored, minlength=config.azimuth_bins)
    counts = np.bincount(bins, minlength=config.azimuth_bins)
    return uniform_to_panorama_layout((sums / np.maximum(counts, 1)).astype(np.float32))
