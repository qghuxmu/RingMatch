# Inference and evaluation

[RingMatch](../README.md) · [Setup](#setup) · [Search only](#search-only-evaluation) · [Full evaluation](#full-evaluation) · [Read the output](#read-the-output) · [Multi-GPU search](#multi-gpu-search) · [Individual stages](#run-individual-stages)

RingMatch first proposes locations in the aerial image, then checks the two leading candidates against the geometry visible from the ground. You can evaluate either stage using the same [VIGOR-Pro manifest](data.md). The examples below use the **400 m same-area test set** with known camera orientation.

## Setup

After [installation](../README.md#installation), run this block once in Bash from the repository root. Match `PROTOCOL`, `SPLIT` and `GRID_SIZE` to the [dataset you built](data.md#build-from-vigor). Run the examples below in the same terminal.

```bash
PROTOCOL="same_area"       # same_area or cross_area
SPLIT="test"               # train or test
GRID_SIZE=10               # 2, 5 or 10 for approximately 100, 200 or 400 m
CHECKPOINTS="checkpoints"
LIMIT=10                   # First N examples, 0 for all

DATA_DIR="data/$PROTOCOL"
DATASET="${SPLIT}_${GRID_SIZE}x${GRID_SIZE}"
MANIFEST="$DATA_DIR/$DATASET.jsonl"
OUTPUT_DIR="outputs/$PROTOCOL/$DATASET"
if (( LIMIT > 0 )); then
  OUTPUT_DIR="$OUTPUT_DIR/first_$LIMIT"
fi
```

Set `LIMIT=0` for the full split. When changing settings, rerun this block to update the paths. Limited runs use a separate folder to keep full evaluation results intact.

### Checkpoints

Download the checkpoints for your protocol from [Hugging Face](https://huggingface.co/limazhiluyao/RingMatch) into `$CHECKPOINTS` (default `checkpoints/`).

```bash
hf download limazhiluyao/RingMatch \
  --include "search_${PROTOCOL}/*" "verifier_${PROTOCOL}/*" "depth_ring_${PROTOCOL}.pt" \
  --local-dir "$CHECKPOINTS"
```

For example, the same-area search model's configuration should be at `checkpoints/search_same_area/config.json`.

| Component | Same-area | Cross-area |
| --- | --- | --- |
| Search | `search_same_area/` | `search_cross_area/` |
| Aerial-to-ring predictor | `depth_ring_same_area.pt` | `depth_ring_cross_area.pt` |
| Verifier | `verifier_same_area/` | `verifier_cross_area/` |

**Search alone** needs only the search model, tokenizer and processor. **Full evaluation** uses all three checkpoints plus [Depth Anything V2 Metric Outdoor Large](https://huggingface.co/depth-anything/Depth-Anything-V2-Metric-Outdoor-Large-hf) for the panoramas and [DINOv2 Base](https://huggingface.co/facebook/dinov2-base) for the aerial patches.

## Search-only evaluation

To evaluate search without loading the ring predictor or verifier, run the following command. The protocol selects both the model and the search configuration.

```bash
python scripts/search/infer.py \
  --config "configs/search/$PROTOCOL.yaml" \
  --model "$CHECKPOINTS/search_$PROTOCOL" \
  --manifest "$MANIFEST" \
  --output "$OUTPUT_DIR/search_only.jsonl" \
  --limit "$LIMIT"
```

The command writes ranked candidates to `$OUTPUT_DIR/search_only.jsonl` and metrics to `$OUTPUT_DIR/search_only.jsonl.summary.json`.

### Reading the search tree

At each region the model draws 16 coordinates. Nearby predictions form clusters, and the centroid of each retained cluster defines a smaller search region. Up to three branches can grow from one region. At each intermediate level, the search keeps up to four branches across the entire tree.

| Manifest grid | Search regions in order | Candidates returned |
| --- | --- | ---: |
| 2 × 2 | 100 → 50 m | Up to 2 |
| 5 × 5 | 200 → 100 → 50 m | Up to 2 |
| 10 × 10 | 400 → 200 → 100 → 50 m | Up to 2 |

Every crop is taken from the original mosaic. Near its edge the crop shifts inward to keep its full size. This allows a child region to extend beyond its parent while remaining inside the original image.

In `candidates`, `path_support` counts the votes for each cluster along a branch. For example, `[6, 5, 16, 13]` gives a `score` of **40**. If a node returns fewer valid samples than requested, ranking uses the sum of vote fractions at each level. Coordinates always refer to the full mosaic.

- **Top 1** evaluates the first candidate in search order.
- **Top-2 oracle** evaluates the closer of the two candidates using the ground truth. With just one candidate the two errors are identical.

A large gap between these errors suggests that better candidate selection could help. When both errors are high, inspect the candidate locations first. See the [search analysis](../README.md#search-and-verification) for the effects of search depth, sample count and pruning budget.

## Full evaluation

The launcher prepares ground rings, searches the aerial images, predicts aerial rings and selects the final locations. You can run it directly after data preparation. The grid size in the manifest determines the search schedule.

```bash
python scripts/infer.py \
  --protocol "$PROTOCOL" \
  --manifest "$MANIFEST" \
  --checkpoints "$CHECKPOINTS" \
  --output-dir "$OUTPUT_DIR" \
  --limit "$LIMIT"
```

To switch protocols or scales, update the [settings above](#setup) and [build the corresponding split](data.md#build-from-vigor) if you have not already done so.

<details>
<summary><strong>Run offline with local copies of the two backbones</strong></summary>

Point each backbone flag to the local directory containing its configuration and weights. The search and verifier directories must also contain their tokenizers and processors.

```bash
DEPTH_MODEL="/path/to/Depth-Anything-V2-Metric-Outdoor-Large-hf"
BACKBONE="/path/to/dinov2-base"

python scripts/infer.py \
  --protocol "$PROTOCOL" \
  --manifest "$MANIFEST" \
  --checkpoints "$CHECKPOINTS" \
  --output-dir "$OUTPUT_DIR" \
  --limit "$LIMIT" \
  --depth-model "$DEPTH_MODEL" \
  --backbone "$BACKBONE" \
  --offline
```

</details>

### How the two views are compared

**Ground ring.** The panorama is projected into four horizontal views. Depth Anything V2 estimates metric depth for each view. The median depth in a narrow band around the horizon gives one distance per image column. Grouping those distances by azimuth produces the ground ring.

<p align="center">
  <img src="../assets/ground-ring.png" width="100%" alt="Four perspective views of a panorama produce four depth maps. Samples from the highlighted horizon bands form a single ground depth ring.">
</p>

**Aerial rings.** For each candidate, the predictor uses its position and a local aerial patch to estimate a distance in each direction. The verifier sees the panorama, both candidates marked on the full region, their local patches and the paired ground and aerial rings.

<details>
<summary><strong>Inside the aerial-to-ring predictor</strong></summary>

DINOv2 and DPT extract a spatial feature map. Each azimuth query looks along a direction from the candidate position and predicts a depth bin. The rightmost column shows how ground rings supervise the predictor during training. At inference the predictor only needs the aerial patch and candidate position.

<p align="center">
  <img src="../assets/aerial-ring.png" width="660" alt="Aerial features and candidate coordinates condition a directional decoder. Its depth-bin predictions are supervised by the ground ring during training.">
</p>

</details>

<p align="center">
  <img src="../docs/assets/depth_ring_case_1175.webp" width="710" alt="Two parking lots with similar tree lines. Candidate A at 2.0 m matches the ground ring more closely than B at 66.0 m.">
</p>

The two parking lots share a tree line and a road. The sharp opening in the blue ring at **B** is absent from the ground profile. The orange ring at **A** follows the ground profile more closely, placing the camera 2.0 m from the ground truth.

## Read the output

Each stage preserves the sample order. Run `echo "$OUTPUT_DIR"` after inference to see where the launcher saved these files.

| File | What to inspect |
| --- | --- |
| `ground.jsonl` | The `ground_ring` path for each panorama |
| `search.jsonl` | Ranked `candidates`, their coordinates and support along each path |
| `rings.jsonl` | The `aerial_ring` path for each candidate |
| `predictions.jsonl` | Final `prediction`, `selected_rank` and `verification_status` |
| `search.jsonl.summary.json` | `top1` and `top2_oracle` metrics, plus sample counts |
| `predictions.jsonl.summary.json` | `final` metrics and a count of each decision type |

The paper reports **mean and median error in meters**. Both use the city's ground sampling distance and the physical extent of the original mosaic. The summaries also report the fraction of all examples localized within 1, 3 and 5 m. Missing predictions count as misses for recall and are excluded from the mean and median. Check `failed` alongside each summary.

### Compare search with verification

The following snippet reads the saved results without loading a model. It prints the two search metrics alongside the final output for exactly the same evaluation run.

```bash
python - "$OUTPUT_DIR" <<'PY'
import json
import sys
from pathlib import Path

out = Path(sys.argv[1])
search = json.loads((out / "search.jsonl.summary.json").read_text())
pred = json.loads((out / "predictions.jsonl.summary.json").read_text())
assert search["total"] == pred["total"]
print("Examples", pred["total"], "Decision counts", pred["decisions"])
for name, stats in [("Search", search["top1"]),
                    ("Top-2 oracle", search["top2_oracle"]),
                    ("RingMatch", pred["final"])]:
    if stats["count"]:
        print(f"{name:14} mean {stats['mean_m']:.2f} m   median {stats['median_m']:.2f} m")
    else:
        print(name, "No valid predictions")
PY
```

### Trace a decision

The verifier receives the candidates in randomized A/B order. For example, if `verifier_ranks` is `[2, 1]`, choosing A selects the **second** search result. Use `selected_rank` when comparing against search.

| `verification_status` | Final prediction |
| --- | --- |
| `verified` | The candidate selected by the verifier |
| `nearby` | Rank 1 because the candidates are less than 10 m apart |
| `one_candidate` | The only available candidate |
| `parse_fallback` | Rank 1 because the verifier response could not be parsed |
| `no_candidates` | No prediction |

<details>
<summary><strong>Find a case where the verifier changed the prediction</strong></summary>

This prints the first rank reversal, including the error of each location. A switch to rank 2 can improve or worsen the result.

```bash
python - "$OUTPUT_DIR" <<'PY'
import json
import sys
from pathlib import Path
from ringmatch.evaluation import localization_error_m

path = Path(sys.argv[1]) / "predictions.jsonl"
with path.open() as stream:
    for row in map(json.loads, stream):
        if row["selected_rank"] != 2:
            continue
        print(row["panorama"], row["aerial"])
        for rank, candidate in enumerate(row["candidates"][:2], 1):
            error = localization_error_m(candidate["coordinate"], row["ground_truth"],
                                         row["grid_size"], row["gsd_m_per_px"])
            print(f"Rank {rank}   {candidate['coordinate']}   error {error:.2f} m")
        break
    else:
        print("No second-ranked candidate was selected in this run.")
PY
```

</details>

## Multi-GPU search

Use independent replicas to process different examples simultaneously. Here four GPUs each run one copy of the search model.

```bash
GPUS="0,1,2,3"
NUM_WORKERS=4
TP_SIZE=1

CUDA_VISIBLE_DEVICES="$GPUS" python scripts/search/infer_dp.py \
  --config "configs/search/$PROTOCOL.yaml" \
  --model "$CHECKPOINTS/search_$PROTOCOL" \
  --manifest "$MANIFEST" \
  --output "$OUTPUT_DIR/search_dp.jsonl" \
  --limit "$LIMIT" \
  --num-workers "$NUM_WORKERS" \
  --tensor-parallel-size "$TP_SIZE"
```

Set `NUM_WORKERS=2` and `TP_SIZE=2` to split each of two replicas across two GPUs. Workers write separate logs and the merged output follows manifest order. The full launcher also accepts both flags. There, `--num-workers` applies to search and `--tensor-parallel-size` also sets the verifier's tensor parallelism.

## Run individual stages

If a later stage fails, resume from its input file. Keep the `ground/` and `aerial/` directories alongside the manifests that reference them. To run all four stages manually, start with the ground rings so the search records carry their paths forward.

```bash
DEPTH_MODEL="depth-anything/Depth-Anything-V2-Metric-Outdoor-Large-hf"

python scripts/depth_ring/prepare_ground_rings.py \
  --manifest "$MANIFEST" \
  --depth-model "$DEPTH_MODEL" \
  --limit "$LIMIT" \
  --output-dir "$OUTPUT_DIR/ground" \
  --output-manifest "$OUTPUT_DIR/ground.jsonl"

python scripts/search/infer.py \
  --config "configs/search/$PROTOCOL.yaml" \
  --model "$CHECKPOINTS/search_$PROTOCOL" \
  --manifest "$OUTPUT_DIR/ground.jsonl" \
  --output "$OUTPUT_DIR/search.jsonl"

python scripts/depth_ring/predict_aerial_rings.py \
  --checkpoint "$CHECKPOINTS/depth_ring_$PROTOCOL.pt" \
  --search-results "$OUTPUT_DIR/search.jsonl" \
  --output-dir "$OUTPUT_DIR/aerial" \
  --output "$OUTPUT_DIR/rings.jsonl"

python scripts/verifier/infer.py \
  --config "configs/verifier/$PROTOCOL.yaml" \
  --model "$CHECKPOINTS/verifier_$PROTOCOL" \
  --search-results "$OUTPUT_DIR/rings.jsonl" \
  --output "$OUTPUT_DIR/predictions.jsonl"
```
