from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from ringmatch.search.branch_and_zoom import (
    BranchAndZoom,
    SearchConfig,
    parse_coordinate,
)

ROOT = Path(__file__).resolve().parents[1]
DP_SPEC = importlib.util.spec_from_file_location("search_infer_dp", ROOT / "scripts/search/infer_dp.py")
DP_MODULE = importlib.util.module_from_spec(DP_SPEC)
DP_SPEC.loader.exec_module(DP_MODULE)
gpu_groups = DP_MODULE.gpu_groups


class ParsingAndSearchTests(unittest.TestCase):
    def test_official_answer_selection(self):
        fixtures = [
            ("[-5, 1200]", (-5.0, 1200.0)),
            ("[1, 2] answer [3, 4]", (3.0, 4.0)),
            (r"[1, 2] \boxed{[5, 6]} [7, 8]", (5.0, 6.0)),
            (r"\boxed{[1, 2]} \boxed{[-10.5, 1001.2]}", (-10.5, 1001.2)),
            ("[.5, -.2]", (0.5, -0.2)),
            ("[1, 2, 3]", (1.0, 2.0)),  # Preserve the official parser's semantics.
            ("[1e3, 2]", None),
            ("[+1, 2]", None),
            ("[1,", None),
            (r"[1, 2] \boxed{[3,]}", None),
        ]
        for text, expected in fixtures:
            with self.subTest(text=text):
                self.assertEqual(parse_coordinate(text), expected)

    def test_partial_valid_and_outside_points_are_not_rejected(self):
        events = []
        result = BranchAndZoom(SearchConfig((100, 50)), lambda *args: [(-10, 1200)] * 15).run(
            progress_callback=events.append
        )
        self.assertTrue(result)
        self.assertEqual(result[0].path_support, (15, 15))
        self.assertTrue(any(e.get("valid") == 15 for e in events))
        self.assertEqual(result[0].region.top, 500)

    def test_singleton_and_unexpanded_parent_fallback(self):
        lone = BranchAndZoom(SearchConfig((100,)), lambda *args: [(0, 0), (1000, 1000)]).run()
        self.assertEqual(len(lone), 1)
        self.assertEqual(lone[0].support, 1)
        stopped = BranchAndZoom(
            SearchConfig((100, 50)), lambda region, level, count: [(400, 500)] * 16 if level == 0 else []
        ).run()
        self.assertEqual(stopped[0].level, 0)
        self.assertEqual(stopped[0].coordinate, (400, 500))
        self.assertEqual(BranchAndZoom(SearchConfig((100,)), lambda *args: []).run(), [])

    def test_gpu_groups(self):
        with patch.dict(os.environ, {"CUDA_VISIBLE_DEVICES": "2,4,6,8"}):
            self.assertEqual(gpu_groups(None, 1, None), [["2"], ["4"], ["6"], ["8"]])
            self.assertEqual(gpu_groups(None, 2, None), [["2", "4"], ["6", "8"]])
            for gpus, tp, workers in [("0", 1, None), ("2,2", 1, None), (None, 3, None), (None, 1, 5)]:
                with self.subTest(gpus=gpus, tp=tp, workers=workers), self.assertRaises(ValueError):
                    gpu_groups(gpus, tp, workers)


FAKE_TRANSFORMERS = """
class AutoProcessor:
    @classmethod
    def from_pretrained(cls, path, **kwargs):
        return cls()
    def apply_chat_template(self, *args, **kwargs):
        return "test prompt"
"""
FAKE_VLLM = """
import os
import time
from types import SimpleNamespace
class SamplingParams:
    def __init__(self, **kwargs):
        assert kwargs["max_tokens"] == 2048
        self.__dict__.update(kwargs)
class LLM:
    def __init__(self, **kwargs):
        assert len(os.environ.get("CUDA_VISIBLE_DEVICES", "0").split(",")) == kwargs["tensor_parallel_size"]
    def generate(self, requests, params, use_tqdm=False):
        kind = requests[0]["multi_modal_data"]["image"][0].getpixel((0, 0))[0]
        if kind == 99:
            raise RuntimeError("intentional worker failure")
        time.sleep(0.01 * kind)
        text = "[1, 2] answer \\\\boxed{[-10, 1200]}"
        outputs = [SimpleNamespace(text=text, finish_reason="stop", token_ids=[1, 2]) for _ in range(params.n)]
        if kind == 1:
            outputs[-1] = SimpleNamespace(text="[123,", finish_reason="length", token_ids=list(range(2048)))
        if kind == 2:
            outputs = [SimpleNamespace(text="unparseable", finish_reason="stop", token_ids=[]) for _ in range(params.n)]
        return [SimpleNamespace(outputs=outputs)]
"""


class CLITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ringmatch-search-test-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.stubs = self.base / "stubs"
        self.stubs.mkdir()
        (self.stubs / "transformers.py").write_text(FAKE_TRANSFORMERS)
        (self.stubs / "vllm.py").write_text(FAKE_VLLM)
        self.model = self.base / "checkpoint"
        self.model.mkdir()
        (self.model / "config.json").write_text("{}")
        self.aerial = self.base / "aerial.png"
        Image.new("RGB", (48, 48), "white").save(self.aerial)
        self.rows = []
        for index in range(9):
            panorama = self.base / f"pano-{index}.png"
            Image.new("RGB", (12, 6), (index % 3, 0, 0)).save(panorama)
            self.rows.append(
                dict(
                    id=f"id-{index}",
                    panorama=str(panorama),
                    aerial=str(self.aerial),
                    city="Seattle",
                    grid_size=2,
                    x=500,
                    y=500,
                )
            )
        self.manifest = self.base / "input.jsonl"
        self.write_manifest(self.rows)
        self.env = dict(
            os.environ,
            PYTHONPATH=os.pathsep.join([str(ROOT), str(self.stubs)]),
            CUDA_VISIBLE_DEVICES="2,4,6,8",
            PYTHONDONTWRITEBYTECODE="1",
        )

    def write_manifest(self, rows):
        self.manifest.write_text("\n" + "\n\n".join(json.dumps(r) for r in rows) + "\n")

    def run_cli(self, dp, output, *extra):
        command = [
            sys.executable,
            str(ROOT / ("scripts/search/infer_dp.py" if dp else "scripts/search/infer.py")),
            "--config",
            str(ROOT / "configs/search/same_area.yaml"),
            "--manifest",
            str(self.manifest),
            "--model",
            str(self.model),
            "--output",
            str(output),
            "--offline",
            *extra,
        ]
        return subprocess.run(command, env=self.env, text=True, capture_output=True, timeout=60)

    def test_real_cli_paths_dp_order_limit_metrics_and_progress(self):
        single = self.base / "single.jsonl"
        dp = self.base / "dp.jsonl"
        # Visible GPU mask for a single TP=1 process is normally set to one card.
        self.env["CUDA_VISIBLE_DEVICES"] = "2"
        a = self.run_cli(False, single, "--limit", "7")
        self.assertEqual(a.returncode, 0, a.stderr)
        self.assertIn("Search cases", a.stderr)
        self.assertIn("Level 1/2", a.stderr)
        self.assertNotIn("vLLM input", a.stderr)
        self.assertNotIn("max pixels/image", a.stderr)
        self.assertIn("finish_reason", a.stderr)
        self.env["CUDA_VISIBLE_DEVICES"] = "2,4,6,8"
        b = self.run_cli(True, dp, "--limit", "7", "--num-workers", "4")
        self.assertEqual(b.returncode, 0, b.stderr)
        self.assertIn("All search cases", b.stderr)
        self.assertIn("W0 GPU 2", b.stderr)
        self.assertEqual(single.read_text(), dp.read_text())
        report = json.loads(Path(str(dp) + ".summary.json").read_text())
        self.assertEqual(report["total"], 7)
        self.assertEqual(report["failed"], 2)
        self.assertEqual(report["sampling"]["requested"], 192)
        self.assertEqual(report["sampling"]["rejected"], 36)
        run_dir = next(self.base.glob("search-dp-*"))
        states = [json.loads(p.read_text()) for p in run_dir.glob("progress-*.json")]
        self.assertEqual(sum(s["completed"] for s in states), 7)
        self.assertTrue(all(s["phase"] == "done" for s in states))
        # Two independent replicas, each sharded across two GPUs.
        c = self.run_cli(
            True, self.base / "tp2.jsonl", "--limit", "2", "--tensor-parallel-size", "2", "--no-progress"
        )
        self.assertEqual(c.returncode, 0, c.stderr)
        self.assertEqual(len((self.base / "tp2.jsonl").read_text().splitlines()), 2)
        self.env["CUDA_VISIBLE_DEVICES"] = "0,1,2,3,4,5,6,7"
        eight = self.run_cli(True, self.base / "eight.jsonl", "--num-workers", "8", "--no-progress")
        self.assertEqual(eight.returncode, 0, eight.stderr)
        rows = [json.loads(line) for line in (self.base / "eight.jsonl").read_text().splitlines()]
        self.assertEqual([row["id"] for row in rows], [row["id"] for row in self.rows])

    def test_failure_does_not_merge_or_overwrite_existing_result(self):
        Image.new("RGB", (12, 6), (99, 0, 0)).save(self.rows[0]["panorama"])
        output = self.base / "existing.jsonl"
        output.write_text("previous complete result\n")
        result = self.run_cli(True, output, "--limit", "4", "--num-workers", "2", "--no-progress")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("intentional worker failure", result.stderr)
        self.assertEqual(output.read_text(), "previous complete result\n")
        self.assertFalse(Path(str(output) + ".summary.json").exists())


if __name__ == "__main__":
    unittest.main()
