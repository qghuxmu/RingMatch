from __future__ import annotations


def mosaic_side(grid_size: int, tile_size: int = 640, overlap: float = 0.5) -> int:
    if grid_size < 1:
        raise ValueError("grid_size must be positive")
    stride = round(tile_size * (1.0 - overlap))
    return tile_size + (grid_size - 1) * stride


def camera_offset_in_mosaic(
    dx: float,
    dy: float,
    anchor_row: int,
    anchor_col: int,
    grid_size: int,
    stride: int = 320,
) -> tuple[float, float]:
    """Convert the native-tile camera offset to the mosaic-centered frame."""
    q = (grid_size - 1) / 2.0
    return dx + stride * (q - anchor_col), dy + stride * (anchor_row - q)


def to_normalized(dx_mosaic: float, dy_mosaic: float, side: int) -> tuple[float, float]:
    """Paper coordinate convention: mosaic center is (500, 500)."""
    return 1000.0 * (0.5 - dx_mosaic / side), 1000.0 * (0.5 + dy_mosaic / side)


def from_normalized(x: float, y: float, side: int) -> tuple[float, float]:
    return side * (0.5 - x / 1000.0), side * (y / 1000.0 - 0.5)


def tile_label_to_normalized(
    dx: float,
    dy: float,
    anchor_row: int,
    anchor_col: int,
    grid_size: int,
    tile_size: int = 640,
    overlap: float = 0.5,
) -> tuple[float, float]:
    stride = round(tile_size * (1.0 - overlap))
    side = mosaic_side(grid_size, tile_size, overlap)
    mx, my = camera_offset_in_mosaic(dx, dy, anchor_row, anchor_col, grid_size, stride)
    return to_normalized(mx, my, side)
