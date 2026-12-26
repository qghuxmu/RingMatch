import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from ringmatch.data.meta import build_from_meta
from ringmatch.data.vigor_pro import VigorProBuilder, read_vigor_split
from scripts.data.build_vigor_pro import resolve_split_files


class CorrectedLabelTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def add_labels(self, folder, filename, cities):
        for city in cities:
            (folder / city).mkdir(parents=True, exist_ok=True)
            (folder / city / filename).touch()

    def test_slicematch_and_existing_layouts(self):
        cities = ("Chicago", "NewYork", "SanFrancisco", "Seattle")
        for separator in ("__", "_"):
            with self.subTest(separator=separator):
                root = self.root / separator
                folder = root / f"splits{separator}corrected"
                name = f"same_area_balanced_test{separator}corrected.txt"
                self.add_labels(folder, name, cities)
                files = resolve_split_files(root, None, "same_area", "test")
                self.assertEqual(files, {city: folder / city / name for city in cities})

    def test_explicit_directory_is_exclusive(self):
        cities = ("NewYork", "Seattle")
        name = "pano_label_balanced__corrected.txt"
        self.add_labels(self.root / "splits__corrected", name, cities)
        custom = self.root / "custom"
        self.add_labels(custom, name, cities[:1])
        with self.assertRaisesRegex(FileNotFoundError, "SliceMatch"):
            resolve_split_files(self.root, custom, "cross_area", "train")
        self.add_labels(custom, name, cities[1:])
        files = resolve_split_files(self.root, custom, "cross_area", "train")
        self.assertEqual(files, {city: custom / city / name for city in cities})

    def test_original_labels_are_never_used(self):
        cities = ("SanFrancisco", "Chicago")
        for folder in ("splits", "splits__corrected"):
            self.add_labels(self.root / folder, "pano_label_balanced.txt", cities)
        with self.assertRaisesRegex(FileNotFoundError, "SliceMatch"):
            resolve_split_files(self.root, None, "cross_area", "test")


class ReconstructionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.raw = self.root / "VIGOR"
        tiles = []
        for idx in range(4):
            path = f"Chicago/satellite/tile_{idx}.png"
            (self.raw / path).parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (640, 640), (idx * 50, 0, 0)).save(self.raw / path)
            tiles.append(path)
        pano = "Chicago/panorama/a.jpg"
        (self.raw / pano).parent.mkdir(parents=True)
        Image.new("RGB", (40, 20)).save(self.raw / pano)
        self.data = {
            "info": dict(name="VIGOR-Pro", version="1.0", protocol="same_area", split="test", grid_size=2),
            "images": [
                dict(id=i, file_name=f"Chicago/satellite/{i}.png", city="Chicago", tiles=tiles)
                for i in (0, 1)
            ],
            "annotations": [
                dict(id=i, image_id=i, panorama=pano, anchor_row=0, anchor_col=i, x=100 + i, y=400)
                for i in (1, 0)
            ],
        }
        self.meta = self.root / "meta.json"
        self.meta.write_text(json.dumps(self.data))

    def test_serial_and_parallel_reconstruction(self):
        results = []
        for count in (1, 2):
            actual = build_from_meta(self.meta, self.raw, self.root / "images", num_workers=count)
            self.assertEqual([item.x for item in actual], [101, 100])
            self.assertEqual(Path(actual[0].aerial).name, "2x2_0_1_tile_1.png")
            with Image.open(actual[0].aerial) as image:
                self.assertEqual(image.size, (960, 960))
                self.assertEqual(
                    [image.getpixel(p)[0] for p in [(0, 0), (320, 0), (0, 320), (320, 320)]],
                    [0, 50, 100, 150],
                )
            results.append([Path(row.aerial).read_bytes() for row in actual])
        self.assertEqual(*results)

    def test_missing_or_unsafe_inputs_fail_before_writing(self):
        for tile, error in (
            ("Chicago/satellite/missing.png", FileNotFoundError),
            ("Chicago/satellite/../other.png", ValueError),
        ):
            self.data["images"][0]["tiles"][-1] = tile
            self.meta.write_text(json.dumps(self.data))
            with self.assertRaises(error):
                build_from_meta(self.meta, self.raw, self.root / "images", num_workers=1)
            self.assertFalse((self.root / "images").exists())

    def test_fresh_split(self):
        tiles = self.root / "raw"
        tiles.mkdir()
        for r in (-1, 0, 1):
            for c in (-1, 0, 1):
                # Approximately one 320 px stride per step in Chicago.
                name = f"satellite_{41 + r * 0.00032:.6f}_{-87 + c * 0.000424:.6f}.jpg"
                Image.new("RGB", (640, 640)).save(tiles / name)
        split = self.root / "split.txt"
        split.write_text("a.jpg satellite_41.000000_-87.000000.jpg 24 8 missing.jpg 0 0\n")
        pairs = list(read_vigor_split(split))
        self.assertEqual((pairs[0].dx, pairs[0].dy), (8, 24))
        builder = VigorProBuilder(tiles, 2, "Chicago")
        records = builder.build(pairs, self.root / "images", num_workers=1)
        self.assertEqual(len(records), 1)
        row = records[0]
        self.assertAlmostEqual(row.x, (320 + row.anchor_col * 320 - 8) / 960 * 1000)
        self.assertAlmostEqual(row.y, (320 + row.anchor_row * 320 + 24) / 960 * 1000)
