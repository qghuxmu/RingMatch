# Building VIGOR-Pro

[RingMatch](../README.md) · [Construction](#from-one-tile-to-a-mosaic) · [Statistics](#dataset-statistics) · [Source files](#source-files) · [Build from VIGOR](#build-from-vigor) · [Check the result](#inspect-the-manifest)

VIGOR-Pro asks how precisely a camera can be localized when the aerial search region grows. It keeps the original [VIGOR](https://github.com/Jeff-Zilence/VIGOR) panorama and camera position, expands the aerial context and expresses the same position in the new image. This lets us vary the region from approximately 100 to 400 m across without collecting new panoramas or annotating new locations.

## From one tile to a mosaic

<p align="center">
  <img src="../assets/vigor-pro-construction.png" width="100%" alt="A source tile is placed at a sampled grid cell. Neighboring tiles fill the region, then the camera offset is expressed relative to the mosaic center.">
</p>

1. **Choose an anchor.** Each panorama has one positive and three semi-positive VIGOR tiles. Each tile gets an independent attempt to form a mosaic. Its grid cell is sampled so the camera does not always lie near the center.
2. **Recover the neighborhood.** Adjacent tiles overlap by half their width. Starting at the anchor, the builder predicts each cell's geographic center and looks up the nearest tile in the same city. If any center is off by 10 m or more, the entire attempt is discarded.
3. **Stitch and relabel.** The builder places the 640-pixel tiles at a 320-pixel stride and transforms the original camera offset into mosaic coordinates. One panorama can yield up to four examples, all in the original split.

<details>
<summary><strong>Four examples at 400 m</strong> · Compare each VIGOR tile with its 10 × 10 mosaic</summary>

The orange dot marks the same camera in both images. The dashed box shows how much of the larger scene was visible in the original aerial tile. Notice how many similar streets become plausible in the third row.

<p align="center">
  <img src="../assets/vigor-pro-examples.jpg" width="600" alt="Four original tiles and their expanded mosaics over residential blocks, high-rises, repeated intersections and a park.">
</p>

</details>

## Dataset statistics

The counts in [Appendix B, Tables 5–6](https://arxiv.org/pdf/2611.04759#page=17) cover all four cities and both splits. At each scale, **105,214 panoramas** provide **420,856 source pairs**. The completion rate counts successful pairs. A panorama is retained if any of its four pairs succeeds.

| Region | Grid | Mean side | Complete mosaics | Completion | Retained panoramas |
| --- | :---: | ---: | ---: | ---: | ---: |
| 100 m | 2 × 2 | 106.43 m | 417,375 | 99.17% | 105,214 |
| 200 m | 5 × 5 | 212.87 m | 400,740 | 95.22% | 104,098 |
| 400 m | 10 × 10 | 390.25 m | 372,532 | 88.52% | 101,053 |

A 400 m example needs all 100 tiles. Even though only 88.52% of the source pairs form complete mosaics, more than 96% of the original panoramas still have at least one valid example.

<details>
<summary><strong>Physical coverage by city</strong> · Why the same grid covers different distances</summary>

A grid of side `n` has a native width of `640 + 320 × (n − 1)` pixels. Multiplying by the city's ground sampling distance (GSD) gives the side length in meters. The evaluator uses the city-specific value for each sample.

| City | GSD (m/pixel) | 2 × 2 | 5 × 5 | 10 × 10 |
| --- | ---: | ---: | ---: | ---: |
| New York | 0.113248 | 108.72 m | 217.44 m | 398.63 m |
| Seattle | 0.100817 | 96.78 m | 193.57 m | 354.88 m |
| San Francisco | 0.118141 | 113.42 m | 226.83 m | 415.86 m |
| Chicago | 0.111262 | 106.81 m | 213.62 m | 391.64 m |

</details>

## Source files

VIGOR-Pro keeps VIGOR’s same-area and cross-area splits. For both protocols, we use [SliceMatch’s corrected labels](https://github.com/tudelft-iv/SliceMatch/tree/main/VIGOR_corrected_labels), which account for each city’s ground resolution when computing camera offsets.

1. Download the panoramas and satellite images from [VIGOR](https://github.com/Jeff-Zilence/VIGOR#dataset). Set `VIGOR_ROOT` to the directory containing the four city folders.
2. Copy [`splits__corrected/`](https://github.com/tudelft-iv/SliceMatch/tree/main/VIGOR_corrected_labels/splits__corrected) from SliceMatch into `VIGOR_ROOT`. Keep the double underscores in the directory and filenames. You can leave the original `splits/` in place.

```text
VIGOR/
├── Chicago/{panorama,satellite}/
├── NewYork/{panorama,satellite}/
├── SanFrancisco/{panorama,satellite}/
├── Seattle/{panorama,satellite}/
└── splits__corrected/<city>/
    ├── same_area_balanced_train__corrected.txt
    ├── same_area_balanced_test__corrected.txt
    └── pano_label_balanced__corrected.txt
```

The builder also accepts `splits_corrected/` with `*_corrected.txt` filenames. If both versions are present, it checks the single-underscore layout first. To select a specific copy, set `SPLIT_DIR` to the folder containing the city subdirectories and add `--split-dir "$SPLIT_DIR"` to the build command.

| Protocol | Training cities | Test cities | Split files |
| --- | --- | --- | --- |
| `same_area` | All four | All four | Separate train and test lists per city |
| `cross_area` | New York, Seattle | San Francisco, Chicago | One complete list per city |

## Build from VIGOR

After [installation](../README.md#installation), run the following commands from the repository root. The example builds the **400 m same-area test set**. Set `PROTOCOL="cross_area"` to hold out two cities, `SPLIT="train"` for training data, or `GRID_SIZE=2` or `5` for the 100 m or 200 m regions.

```bash
VIGOR_ROOT="/path/to/VIGOR"
PROTOCOL="same_area"       # same_area or cross_area
SPLIT="test"               # train or test
GRID_SIZE=10               # 2, 5 or 10 for approximately 100, 200 or 400 m

DATA_DIR="data/$PROTOCOL"
DATASET="${SPLIT}_${GRID_SIZE}x${GRID_SIZE}"
MANIFEST="$DATA_DIR/$DATASET.jsonl"

python scripts/data/build_vigor_pro.py \
  --vigor-root "$VIGOR_ROOT" \
  --protocol "$PROTOCOL" \
  --split "$SPLIT" \
  --grid-size "$GRID_SIZE" \
  --output-dir "$DATA_DIR/images" \
  --manifest "$MANIFEST"
```

The builder processes the entire split on the CPU. It saves the mosaics under `$DATA_DIR/images/` and writes one line per successful panorama–mosaic pair to `$MANIFEST`. The [inference commands](inference.md#setup) read that same file.

The progress bar reports **built** pairs, **missing** source tiles and **incomplete** neighborhoods per city. Some incomplete grids are expected near the edge of coverage. If many source tiles are missing, check the satellite filenames and split lists before building the remaining scales.

- The default seed is `42`. For a given source pair and seed, the anchor position is independent of worker count.
- The builder defaults to 32 workers. Use `--num-workers 1` for serial execution on a machine with limited memory.

<details>
<summary><strong>Build all six test sets</strong> · Three scales under both protocols</summary>

Set `VIGOR_ROOT` to the source directory to build all three grid sizes for both protocols.

```bash
VIGOR_ROOT="/path/to/VIGOR"
split="test"

for protocol in same_area cross_area; do
  for grid in 2 5 10; do
    data_dir="data/$protocol"
    manifest="$data_dir/${split}_${grid}x${grid}.jsonl"
    python scripts/data/build_vigor_pro.py \
      --vigor-root "$VIGOR_ROOT" \
      --protocol "$protocol" \
      --split "$split" \
      --grid-size "$grid" \
      --output-dir "$data_dir/images" \
      --manifest "$manifest"
  done
done
```

</details>

## Inspect the manifest

Each JSONL line pairs one panorama with one mosaic. Multiple lines can reference the same image, so count manifest rows for the evaluation size. Keep the original panoramas accessible when moving the generated data.

| Fields | Meaning |
| --- | --- |
| `panorama`, `aerial` | Paths to the source ground image and generated mosaic |
| `city`, `grid_size` | City and number of tiles per side |
| `x`, `y` | Camera position in the full mosaic, with the top left at (0, 0) and center at (500, 500) |
| `source_satellite`, `anchor_row`, `anchor_col` | Source tile and its zero-based grid location |
| `constituent_tiles` | The grid's source tiles in row-major order |

Run this check in the same terminal as the [build command](#build-from-vigor), or set `MANIFEST` to the JSONL file you want to inspect. It counts pairs, panoramas and mosaic paths, checks the grid dimensions and prints the first camera position in pixels.

```bash
python - "$MANIFEST" <<'PY'
import json
import sys
from collections import Counter
from pathlib import Path
from PIL import Image
from ringmatch.data.coordinates import mosaic_side

manifest = Path(sys.argv[1])
pairs, panoramas, mosaics = Counter(), set(), set()
with manifest.open() as stream:
    first = None
    for line in stream:
        row = json.loads(line)
        assert len(row["constituent_tiles"]) == row["grid_size"] ** 2
        pairs[row["city"]] += 1
        panoramas.add(row["panorama"])
        mosaics.add(row["aerial"])
        if first is None:
            first = row

assert first is not None, "Empty manifest"
assert Path(first["panorama"]).is_file(), first["panorama"]
side = mosaic_side(first["grid_size"])
with Image.open(first["aerial"]) as mosaic:
    assert mosaic.size == (side, side)
print("Pairs by city", dict(pairs))
print("Pairs", sum(pairs.values()), "Panoramas", len(panoramas), "Mosaics", len(mosaics))
print("First camera in pixels", tuple(round(first[k] * side / 1000, 1) for k in ("x", "y")))
PY
```

Compare counts only for the same protocol, split and scale. The statistics above aggregate the entire benchmark.

**Next** · [Run search or evaluate the full RingMatch pipeline](inference.md)
