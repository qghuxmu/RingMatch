from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image

from .geometry import (
    GroundRingConfig,
    aggregate_perspective_depths,
    equirectangular_to_perspective,
)


class MetricDepthEstimator:
    """Thin adapter for Depth Anything V2 Metric Outdoor Large."""

    def __init__(self, model_name_or_path: str, device: str = "cuda") -> None:
        import torch
        from transformers import AutoImageProcessor, AutoModelForDepthEstimation

        self.torch = torch
        self.device = torch.device(device)
        self.processor = AutoImageProcessor.from_pretrained(model_name_or_path)
        self.model = AutoModelForDepthEstimation.from_pretrained(model_name_or_path).to(self.device).eval()

    def __call__(self, images: list[Image.Image]) -> np.ndarray:
        inputs = self.processor(images=images, return_tensors="pt")
        inputs = {name: tensor.to(self.device) for name, tensor in inputs.items()}
        with self.torch.inference_mode():
            prediction = self.model(**inputs).predicted_depth
            if prediction.ndim == 3:
                prediction = prediction[:, None]
            prediction = self.torch.nn.functional.interpolate(
                prediction,
                size=(images[0].height, images[0].width),
                mode="bicubic",
                align_corners=False,
            )[:, 0]
        return prediction.float().cpu().numpy()


def panorama_to_ground_ring(
    panorama: str | Path | Image.Image,
    estimator: MetricDepthEstimator,
    config: GroundRingConfig = GroundRingConfig(),
) -> np.ndarray:
    image = (
        Image.open(panorama).convert("RGB")
        if not isinstance(panorama, Image.Image)
        else panorama.convert("RGB")
    )
    faces = []
    for yaw in config.yaws_deg:
        view = equirectangular_to_perspective(
            image,
            yaw_deg=yaw,
            output_size=config.view_size,
            horizontal_fov_deg=config.horizontal_fov_deg,
        )
        faces.append(view)
    return aggregate_perspective_depths(estimator(faces), config)
