from __future__ import annotations

from pathlib import Path
from typing import Sequence

import numpy as np
from PIL import Image

from ringmatch.images import regularize_image

from .inference import parse_choice
from .prompts import verifier_prompt
from .render import mark_candidates, marked_crop, ring_plot

VERIFIER_MAX_PIXELS = 524288


class VLLMVerifier:
    """Six-image Qwen3-VL verifier with greedy decoding."""

    def __init__(
        self,
        model_name_or_path: str,
        tensor_parallel_size: int = 1,
        crop_size: int = 640,
        image_max_pixels: int = VERIFIER_MAX_PIXELS,
        seed: int = 42,
    ) -> None:
        from transformers import AutoProcessor
        from vllm import LLM

        self.processor = AutoProcessor.from_pretrained(
            model_name_or_path, local_files_only=Path(model_name_or_path).is_dir()
        )
        self.model = LLM(
            model=model_name_or_path,
            tensor_parallel_size=tensor_parallel_size,
            limit_mm_per_prompt={"image": 6},
            seed=seed,
            gpu_memory_utilization=0.8,
        )
        self.crop_size = crop_size
        self.image_max_pixels = image_max_pixels

    def select(
        self,
        panorama: str | Path,
        aerial: str | Path,
        candidates: Sequence[Sequence[float]],
        ground_ring: np.ndarray,
        aerial_rings: Sequence[np.ndarray],
    ) -> str | None:
        from vllm import SamplingParams

        if len(candidates) != 2 or len(aerial_rings) != 2:
            raise ValueError("Verifier requires exactly two candidates")
        satellite = Image.open(aerial).convert("RGB")
        images: list[Image.Image] = [
            Image.open(panorama).convert("RGB"),
            mark_candidates(satellite, candidates),
            marked_crop(satellite, candidates[0], "A", size=self.crop_size),
            marked_crop(satellite, candidates[1], "B", size=self.crop_size),
            ring_plot(ground_ring, aerial_rings[0], "A"),
            ring_plot(ground_ring, aerial_rings[1], "B"),
        ]
        images = [regularize_image(image, self.image_max_pixels) for image in images]
        content = [{"type": "image"} for _ in images]
        content.append(
            {"type": "text", "text": verifier_prompt(candidates[0], candidates[1], self.crop_size)}
        )
        prompt = self.processor.apply_chat_template(
            [{"role": "user", "content": content}],
            tokenize=False,
            add_generation_prompt=True,
        )
        request = {"prompt": prompt, "multi_modal_data": {"image": images}}
        parameters = SamplingParams(temperature=0.0, max_tokens=2048)
        text = self.model.generate([request], parameters, use_tqdm=False)[0].outputs[0].text
        return parse_choice(text)
