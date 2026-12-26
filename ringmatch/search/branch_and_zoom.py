from __future__ import annotations

import ast
import os
import re
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Sequence

import numpy as np
from PIL import Image
from tqdm import tqdm

from ringmatch.images import regularize_image

SEARCH_PROMPT = (
    "\nGiven a ground-level panoramic image and a satellite image, please predict the coordinates "
    "(x, y) of the ground-level camera location in the satellite image."
)
# Nominal extents in meters are approximate. Crop in the native mosaic frame.
NATIVE_SIDES = {400: 3520, 200: 1920, 100: 960, 50: 480}
# Downsample large crops early to limit image processing cost. Keep this
# separate from the per-image budget used by the checkpoint.
_DOWNSAMPLE_SIDE = {400: 1024, 200: 512, 100: 512, 50: 480}
SEARCH_MAX_PIXELS = 786432


CLUSTER_THRESHOLD = 50.0
MIN_CLUSTER_SIZE = 2
MAX_CHILDREN_PER_NODE = 3
BOXED_PATTERN = re.compile(r"\\boxed\{(\[-?[\d.,\s-]+\])\}")
SAMPLING_TEMPERATURE = 1.0


@dataclass(frozen=True)
class Region:
    """Normalized root-image box (left, top, right, bottom)."""

    left: float = 0.0
    top: float = 0.0
    right: float = 1000.0
    bottom: float = 1000.0

    def local_to_root(self, point: Sequence[float]) -> tuple[float, float]:
        x, y = point
        return (
            self.left + x / 1000.0 * (self.right - self.left),
            self.top + y / 1000.0 * (self.bottom - self.top),
        )

    def child(self, center: Sequence[float], side_px: int, root_px: int) -> "Region":
        def bounds(value: float) -> tuple[float, float]:
            fraction = side_px / root_px
            start = min(max(value / 1000 - fraction / 2, 0.0), 1.0 - fraction)
            offset = min(round(start * root_px), root_px - side_px)
            return offset / root_px * 1000, (offset + side_px) / root_px * 1000

        left, right = bounds(center[0])
        top, bottom = bounds(center[1])
        return Region(left, top, right, bottom)


@dataclass
class Candidate:
    coordinate: tuple[float, float]
    score: int
    region: Region
    support: int
    level: int
    path_support: tuple[int, ...] = field(default_factory=tuple)
    path_weight: float = 0.0


@dataclass(frozen=True)
class SearchConfig:
    schedule: tuple[float, ...]
    samples_per_node: int = 16
    pruning_budget: int = 4
    candidate_count: int = 2

    def __post_init__(self) -> None:
        if len(self.schedule) < 1 or any(b >= a for a, b in zip(self.schedule, self.schedule[1:])):
            raise ValueError("schedule must be a strictly decreasing sequence")
        if any(scale not in NATIVE_SIDES for scale in self.schedule):
            raise ValueError(f"Unsupported schedule: {self.schedule}")
        if min(self.pruning_budget, self.candidate_count) < 1:
            raise ValueError("pruning_budget and candidate_count must be positive")
        if self.samples_per_node < MIN_CLUSTER_SIZE:
            raise ValueError("samples_per_node is too small")


def _single_linkage(points: Sequence[Sequence[float]]) -> list[list[int]]:
    """Single-linkage connected components at the paper's fixed threshold."""
    points = np.asarray(points, dtype=np.float64)
    if len(points) == 0:
        return []
    remaining = set(range(len(points)))
    clusters = []
    threshold_sq = CLUSTER_THRESHOLD**2
    while remaining:
        seed = min(remaining)
        remaining.remove(seed)
        component = [seed]
        queue = [seed]
        while queue:
            current = queue.pop()
            linked = [
                j
                for j in sorted(remaining)
                if float(np.sum((points[current] - points[j]) ** 2)) < threshold_sq
            ]
            for j in linked:
                remaining.remove(j)
                queue.append(j)
                component.append(j)
        clusters.append(sorted(component))
    return sorted(clusters, key=lambda cluster: (-len(cluster), min(cluster)))


def _supported_clusters(points: Sequence[Sequence[float]]) -> list[list[int]]:
    clusters = _single_linkage(points)
    supported = [cluster for cluster in clusters if len(cluster) >= MIN_CLUSTER_SIZE]
    if not supported:
        supported = clusters[:1]
    return supported[:MAX_CHILDREN_PER_NODE]


class BranchAndZoom:
    """Paper implementation of multi-hypothesis branch-and-zoom search.

    `sample_coordinates(region, level, count)` returns successfully parsed draws.
    Coordinates use a 0–1000 image frame but may lie outside the image.
    Each crop is taken from the original mosaic at native resolution.
    """

    def __init__(
        self,
        config: SearchConfig,
        sample_coordinates: Callable[[Region, int, int], Sequence[Sequence[float]]],
    ) -> None:
        self.config = config
        self.sample_coordinates = sample_coordinates

    def run(
        self, show_progress: bool = False, progress_callback: Callable[[dict], None] | None = None
    ) -> list[Candidate]:
        active = [Candidate((500.0, 500.0), 0, Region(), 0, -1, ())]
        terminal = []
        root_scale = self.config.schedule[0]

        for level, scale in enumerate(self.config.schedule):
            expanded = []
            with tqdm(
                active,
                desc=f"Level {level + 1}/{len(self.config.schedule)} · {scale:g} m",
                position=1,
                leave=False,
                disable=not show_progress,
                dynamic_ncols=True,
            ) as nodes:
                for node_index, parent in enumerate(nodes):
                    event = dict(
                        level=level + 1,
                        levels=len(self.config.schedule),
                        scale=scale,
                        node=node_index + 1,
                        nodes=len(active),
                    )
                    if progress_callback:
                        progress_callback(event)
                    draws = list(self.sample_coordinates(parent.region, level, self.config.samples_per_node))
                    nodes.set_postfix(valid=f"{len(draws)}/{self.config.samples_per_node}", refresh=False)
                    if progress_callback:
                        progress_callback(
                            {**event, "valid": len(draws), "requested": self.config.samples_per_node}
                        )
                    clusters = _supported_clusters(draws)
                    if not clusters and parent.level >= 0:
                        # The original tree keeps a node as a leaf if it cannot expand.
                        terminal.append(parent)
                    for indices in clusters:
                        local_centroid = np.mean(np.asarray([draws[i] for i in indices]), axis=0)
                        root_centroid = parent.region.local_to_root(local_centroid)
                        support = len(indices)
                        next_scale = self.config.schedule[min(level + 1, len(self.config.schedule) - 1)]
                        region = parent.region.child(
                            root_centroid, NATIVE_SIDES[next_scale], NATIVE_SIDES[root_scale]
                        )
                        expanded.append(
                            Candidate(
                                coordinate=root_centroid,
                                score=parent.score + support,
                                region=region,
                                path_weight=parent.path_weight + support / len(draws),
                                support=support,
                                level=level,
                                path_support=parent.path_support + (support,),
                            )
                        )
            # The support sum and the normalized path weight rank identically
            # for complete draws. Use the latter when a node has parse failures.
            active = expanded
            if level + 1 < len(self.config.schedule) and len(active) > self.config.pruning_budget:
                active = sorted(active, key=lambda item: -item.path_weight)[: self.config.pruning_budget]
            if not active:
                break

        # Only compare full-depth leaves. Fall back to one partial path if all stalled.
        if not active and terminal:
            return [max(terminal, key=lambda item: item.path_weight)]
        active.sort(key=lambda item: -item.path_weight)
        return active[: self.config.candidate_count]


def parse_coordinate(text: str) -> tuple[float, float] | None:
    """Match the official worker: last boxed pair, otherwise last bracket pair.

    Deliberately retain the original grammar and accept out-of-image coordinates.
    A matched but malformed boxed answer does not fall back to an earlier pair.
    """
    matches = BOXED_PATTERN.findall(text)
    if not matches:
        matches = re.findall(r"\[-?[\d.,\s-]+\]", text)
    if not matches:
        return None
    try:
        values = ast.literal_eval(matches[-1].strip())
        return float(values[0]), float(values[1])
    except Exception:
        return None


def crop_region(image: Image.Image, region: Region, output_size: int) -> Image.Image:
    width, height = image.size
    box = (
        round(region.left / 1000.0 * width),
        round(region.top / 1000.0 * height),
        round(region.right / 1000.0 * width),
        round(region.bottom / 1000.0 * height),
    )
    crop = image.crop(box)
    if max(crop.size) == output_size:
        return crop
    ratio = output_size / max(crop.size)
    shape = tuple(max(1, round(value * ratio)) for value in crop.size)
    try:
        import cv2
    except ImportError:
        warnings.warn(
            "Install opencv-python-headless to match the reference resampling filter.", stacklevel=2
        )
        return crop.resize(shape, Image.Resampling.LANCZOS if ratio < 1 else Image.Resampling.BICUBIC)
    interpolation = cv2.INTER_AREA if ratio < 1 else cv2.INTER_CUBIC
    return Image.fromarray(cv2.resize(np.asarray(crop), shape, interpolation=interpolation))


class VLLMCoordinateSampler:
    """Qwen3-VL adapter for stochastic coordinate decoding."""

    def __init__(
        self,
        model_name_or_path: str,
        panorama: str | Path | Image.Image,
        aerial: str | Path | Image.Image,
        schedule: Sequence[float],
        tensor_parallel_size: int = 1,
        llm=None,
        processor=None,
        max_new_tokens: int = 2048,
        seed: int = 42,
        image_max_pixels: int = SEARCH_MAX_PIXELS,
    ) -> None:
        from vllm import LLM

        self.panorama = (
            Image.open(panorama).convert("RGB")
            if not isinstance(panorama, Image.Image)
            else panorama.convert("RGB")
        )
        self.image_max_pixels = image_max_pixels
        self.panorama = regularize_image(self.panorama, image_max_pixels)
        self.aerial = (
            Image.open(aerial).convert("RGB")
            if not isinstance(aerial, Image.Image)
            else aerial.convert("RGB")
        )
        self.schedule = tuple(schedule)
        self.max_new_tokens = max_new_tokens
        self.seed = seed
        self.model = llm or LLM(
            model=model_name_or_path,
            tensor_parallel_size=tensor_parallel_size,
            limit_mm_per_prompt={"image": 2},
        )
        if processor is None:
            from transformers import AutoProcessor

            processor = AutoProcessor.from_pretrained(
                model_name_or_path,
                trust_remote_code=False,
                local_files_only=Path(model_name_or_path).is_dir() or os.environ.get("HF_HUB_OFFLINE") == "1",
            )
        self.processor = processor

    def __call__(self, region: Region, level: int, count: int) -> list[tuple[float, float]]:
        from vllm import SamplingParams

        crop = crop_region(self.aerial, region, _DOWNSAMPLE_SIDE[self.schedule[level]])
        crop = regularize_image(crop, self.image_max_pixels)
        messages = [
            {
                "role": "user",
                "content": [
                    {"type": "image"},
                    {"type": "image"},
                    {"type": "text", "text": SEARCH_PROMPT},
                ],
            }
        ]
        prompt = self.processor.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
        request = {
            "prompt": prompt,
            "multi_modal_data": {"image": [self.panorama, crop]},
        }
        parameters = SamplingParams(
            n=count,
            temperature=SAMPLING_TEMPERATURE,
            top_p=0.95,
            top_k=-1,
            repetition_penalty=1.0,
            max_tokens=self.max_new_tokens,
            seed=self.seed,
        )
        generated = self.model.generate([request], parameters, use_tqdm=False)[0].outputs
        parsed = [parse_coordinate(item.text) for item in generated]
        valid = [point for point in parsed if point is not None]
        if len(valid) != count:
            rejected = [
                dict(text=item.text[:96], finish_reason=item.finish_reason)
                for item, point in zip(generated, parsed)
                if point is None
            ]
            warnings.warn(
                f"Search level {level + 1}: requested={count}, generated={len(generated)}, "
                f"valid={len(valid)}; first_rejected={rejected[:1]!r}",
                stacklevel=2,
            )
        return valid


def run_search(
    model_name_or_path: str,
    panorama: str | Path,
    aerial: str | Path,
    schedule: Sequence[float],
    *,
    tensor_parallel_size: int = 1,
    samples_per_node: int = 16,
    pruning_budget: int = 4,
    candidate_count: int = 2,
    show_progress: bool = False,
    progress_callback: Callable[[dict], None] | None = None,
) -> list[Candidate]:
    config = SearchConfig(
        tuple(float(value) for value in schedule),
        samples_per_node=samples_per_node,
        pruning_budget=pruning_budget,
        candidate_count=candidate_count,
    )
    sampler = VLLMCoordinateSampler(
        model_name_or_path,
        panorama,
        aerial,
        config.schedule,
        tensor_parallel_size=tensor_parallel_size,
    )
    return BranchAndZoom(config, sampler).run(show_progress, progress_callback)


class VLLMSearchEngine:
    """Reusable engine for evaluating many examples without reloading weights."""

    def __init__(
        self,
        model_name_or_path: str,
        tensor_parallel_size: int = 1,
        max_new_tokens: int = 2048,
        gpu_memory_utilization: float = 0.9,
        seed: int = 42,
        image_max_pixels: int = SEARCH_MAX_PIXELS,
    ) -> None:
        from transformers import AutoProcessor
        from vllm import LLM

        self.image_max_pixels = image_max_pixels
        self.model_name_or_path = model_name_or_path
        self.tensor_parallel_size = tensor_parallel_size
        self.max_new_tokens = max_new_tokens
        self.seed = seed
        self.llm = LLM(
            model=model_name_or_path,
            tensor_parallel_size=tensor_parallel_size,
            limit_mm_per_prompt={"image": 2},
            gpu_memory_utilization=gpu_memory_utilization,
            seed=seed,
        )
        self.processor = AutoProcessor.from_pretrained(
            model_name_or_path,
            trust_remote_code=False,
            local_files_only=Path(model_name_or_path).is_dir() or os.environ.get("HF_HUB_OFFLINE") == "1",
        )

    def search(
        self,
        panorama: str | Path,
        aerial: str | Path,
        schedule: Sequence[float],
        *,
        samples_per_node: int = 16,
        pruning_budget: int = 4,
        candidate_count: int = 2,
        show_progress: bool = False,
        progress_callback: Callable[[dict], None] | None = None,
    ) -> list[Candidate]:
        config = SearchConfig(
            tuple(float(value) for value in schedule),
            samples_per_node=samples_per_node,
            pruning_budget=pruning_budget,
            candidate_count=candidate_count,
        )
        sampler = VLLMCoordinateSampler(
            self.model_name_or_path,
            panorama,
            aerial,
            config.schedule,
            tensor_parallel_size=self.tensor_parallel_size,
            llm=self.llm,
            processor=self.processor,
            image_max_pixels=self.image_max_pixels,
            max_new_tokens=self.max_new_tokens,
            seed=self.seed,
        )
        return BranchAndZoom(config, sampler).run(show_progress, progress_callback)
