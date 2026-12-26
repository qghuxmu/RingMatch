import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

from ringmatch.config import load_config
from ringmatch.depth_ring.geometry import (
    aggregate_perspective_depths,
    panorama_to_uniform_layout,
)
from ringmatch.search.branch_and_zoom import (
    BranchAndZoom,
    Region,
    SearchConfig,
    VLLMCoordinateSampler,
)
from ringmatch.verifier.inference import should_verify, verify_case

ROOT = Path(__file__).resolve().parents[1]


class InferenceTests(unittest.TestCase):
    def test_search_protocols(self):
        for protocol in ("same_area", "cross_area"):
            search = load_config(ROOT / "configs/search" / f"{protocol}.yaml")["search"]
            verify = load_config(ROOT / "configs/verifier" / f"{protocol}.yaml")["verifier"]
            self.assertEqual(verify["min_candidate_separation_m"], 10)
            self.assertEqual(search["pruning_budget"], 4)
            for root, schedule in search["schedules"].items():
                self.assertEqual(schedule, [s for s in (400, 200, 100, 50) if s <= root])
                SearchConfig(tuple(schedule))

    def test_search_inputs_are_independent_of_starting_extent(self):
        llm = Mock()
        llm.generate.return_value = [SimpleNamespace(outputs=[SimpleNamespace(text="[500, 500]")] * 2)]
        panorama = Image.new("RGB", (2048, 1024))
        aerial = Image.new("RGB", (960, 960))
        with patch.dict("sys.modules", {"vllm": Mock()}):
            for schedule in ((400, 200, 100, 50), (200, 100, 50), (100, 50)):
                sampler = VLLMCoordinateSampler("test", panorama, aerial, schedule, llm=llm, processor=Mock())
                for level, extent in enumerate(schedule):
                    sampler(Region(), level, count=2)
                    images = llm.generate.call_args.args[0][0]["multi_modal_data"]["image"]
                    self.assertEqual(images[0].size, (1254, 627))
                    side = {400: 886, 200: 512, 100: 512, 50: 480}[extent]
                    self.assertEqual(images[1].size, (side, side))

    def test_native_windows_and_border_shift(self):
        boxes = []

        def sample(region, level, count):
            boxes.append(region)
            return [(0, 1000)] * count

        BranchAndZoom(SearchConfig((400, 200, 100, 50)), sample).run()
        self.assertEqual(boxes[0], Region())
        for region, pixels in zip(boxes, (3520, 1920, 960, 480)):
            self.assertEqual(region.left, 0)
            self.assertEqual(region.bottom, 1000)
            self.assertAlmostEqual(region.right * 3.52, pixels)
            self.assertAlmostEqual(region.top * 3.52, 3520 - pixels)

    def test_ground_ring_orientation(self):
        faces = [np.full((512, 512), d, dtype=np.float32) for d in (5, 15, 25, 35)]
        ring = aggregate_perspective_depths(faces)
        self.assertEqual(ring.shape, (360,))
        np.testing.assert_allclose(panorama_to_uniform_layout(ring)[::90], [5, 15, 25, 35])

    def test_distance_and_skipped_cases(self):
        self.assertFalse(should_verify([0, 0], [99, 0], 1000, 0.1))
        self.assertTrue(should_verify([0, 0], [100, 0], 1000, 0.1))
        select = Mock()
        for points, status in [
            ([], "no_candidates"),
            ([[0, 0]], "one_candidate"),
            ([[0, 0], [1, 1]], "nearby"),
        ]:
            record = dict(candidates=[dict(coordinate=p) for p in points], grid_size=2, gsd_m_per_px=0.1)
            result = verify_case(record, select, 0, 42, 10)
            self.assertEqual(result["verification_status"], status)
            self.assertEqual(result["prediction"], points[0] if points else None)
        select.assert_not_called()

    def test_ab_order_and_fallback(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "r.npy"
            np.save(path, np.ones(360))
            record = dict(
                panorama="p",
                aerial="s",
                ground_ring=path,
                grid_size=2,
                gsd_m_per_px=0.1,
                candidates=[dict(coordinate=[x, 500], aerial_ring=path) for x in (100, 800)],
            )
            select = Mock(return_value="A")
            for idx, rank in ((0, 1), (1, 2)):
                result = verify_case(record, select, idx, 42, 10)
                self.assertEqual(result["selected_rank"], rank)
                self.assertEqual(select.call_args.args[2][0], result["prediction"])
            select.return_value = None
            result = verify_case(record, select, 1, 42, 10)
            self.assertEqual(result["selected_rank"], 1)
            self.assertEqual(result["verification_status"], "parse_fallback")
