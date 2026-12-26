<h1 align="center">Beyond Local Refinement:<br>Wide-Area Precise Cross-View Localization</h1>

<p align="center">
  <strong>Qingguo&nbsp;Hu<sup>1</sup> ·
  Xinyu&nbsp;Ma<sup>3</sup> ·
  Yujie&nbsp;Lin<sup>1</sup> ·
  Yaoxiang&nbsp;Wang<sup>1</sup><br>
  Qi&nbsp;Shi<sup>2</sup> ·
  Zonghao&nbsp;Guo<sup>2</sup> ·
  Chi&nbsp;Chen<sup>2,*</sup> ·
  Jinsong&nbsp;Su<sup>1,*</sup></strong>
</p>

<p align="center">
  <sup>1</sup> Xiamen University &nbsp;·&nbsp;
  <sup>2</sup> Tsinghua University &nbsp;·&nbsp;
  <sup>3</sup> University of Macau<br>
  <sub>* Corresponding authors</sub>
</p>

<p align="center">
  <a href="https://arxiv.org/pdf/2611.04759"><img src="assets/paper.svg" alt="Paper"></a>
  <a href="https://qghuxmu.github.io/RingMatch/"><img src="assets/project-page.svg" alt="Project Page"></a>
  <a href="https://huggingface.co/limazhiluyao/RingMatch"><img src="assets/checkpoints.svg" alt="Checkpoints"></a>
</p>

Given a ground panorama and its heading, **RingMatch** locates the camera in a north-up aerial image. To distinguish between similar streets, it clusters coordinate predictions, zooms in on several promising regions and compares the two leading candidates.

<p align="center">
  <img src="docs/assets/method_framework.webp" width="100%" alt="RingMatch clusters proposed locations, zooms into several branches and compares the two leading candidates with the ground panorama using depth rings.">
</p>

In this example, search ranks the **blue** location first. To check that choice, RingMatch compares *depth rings*, which trace the distance to surrounding surfaces in each direction. The **orange** profile follows the ground ring more closely, so the verifier selects the second-ranked location.

On [VIGOR-Pro](#results-on-vigor-pro), RingMatch achieves a median localization error of **1.88 m** in the same-area setting and **2.04 m** in the cross-area setting for aerial regions roughly 400 m across.

## Updates

- **[2027.01.02]** The same-area and cross-area checkpoints are now available on [Hugging Face](https://huggingface.co/limazhiluyao/RingMatch).
- **[2026.12.26]** The code for RingMatch is now available.
- **[2026.12.17]** Our [paper](https://arxiv.org/pdf/2611.04759) has been accepted to **ICLR 2027**!

## Getting started

### Installation

Use Python 3.10 or later. Data preparation runs on the CPU, and inference requires a CUDA-capable NVIDIA GPU.

```bash
git clone https://github.com/qghuxmu/RingMatch.git
cd RingMatch
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

### Data preparation

For both protocols, use the [VIGOR images](https://github.com/Jeff-Zilence/VIGOR#dataset) with [SliceMatch’s corrected location labels](https://github.com/tudelft-iv/SliceMatch/tree/main/VIGOR_corrected_labels). Copy `splits__corrected/` into [`VIGOR_ROOT`](guides/data.md#source-files) alongside the four city folders. RingMatch skips VIGOR’s original `splits/` folder.

The example builds the **400 m same-area test set**. Run both steps in the same Bash session from the repository root.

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

Each line of `$MANIFEST` pairs a ground panorama with an aerial mosaic. See the [data preparation guide](guides/data.md) to check the generated pairs or build all six test sets.

### Inference

Download the [checkpoints](guides/inference.md#checkpoints) for your protocol and evaluate the first 10 examples from the split above. Set `LIMIT=0` to evaluate the full split.

```bash
CHECKPOINTS="checkpoints"
LIMIT=10

hf download limazhiluyao/RingMatch \
  --include "search_${PROTOCOL}/*" "verifier_${PROTOCOL}/*" "depth_ring_${PROTOCOL}.pt" \
  --local-dir "$CHECKPOINTS"

OUTPUT_DIR="outputs/$PROTOCOL/$DATASET"
if (( LIMIT > 0 )); then
  OUTPUT_DIR="$OUTPUT_DIR/first_$LIMIT"
fi

python scripts/infer.py \
  --protocol "$PROTOCOL" \
  --manifest "$MANIFEST" \
  --checkpoints "$CHECKPOINTS" \
  --output-dir "$OUTPUT_DIR" \
  --limit "$LIMIT"
```

Find the predicted locations in `$OUTPUT_DIR/predictions.jsonl` and the mean and median errors in `$OUTPUT_DIR/predictions.jsonl.summary.json`. To run on an existing dataset in a new terminal, start with the [inference guide](guides/inference.md#setup).

### Training

Training code will be released soon.

## Results on VIGOR-Pro

[Table 1 of the paper](https://arxiv.org/pdf/2611.04759#page=7) reports **mean and median localization error in meters** with known camera orientation. The column groups give the approximate side length of the aerial region. Bold marks the lowest error in each column, including ties.

### Same-area

Training and test panoramas come from the same four cities. At 400 m, following a single hypothesis gives a mean error of 21.42 m. Keeping multiple branches reduces it to 15.60 m, and verification brings it to **12.36 m**.

<table>
  <thead>
    <tr>
      <th rowspan="2">Approach</th>
      <th rowspan="2" align="left">Method</th>
      <th colspan="2">100 m</th>
      <th colspan="2">200 m</th>
      <th colspan="2">400 m</th>
    </tr>
    <tr>
      <th>Mean</th><th>Median</th>
      <th>Mean</th><th>Median</th>
      <th>Mean</th><th>Median</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td rowspan="4">End-to-end</td>
      <td>HC-Net</td>
      <td align="right">10.52</td><td align="right">3.70</td>
      <td align="right">29.54</td><td align="right">10.53</td>
      <td align="right">85.62</td><td align="right">58.49</td>
    </tr>
    <tr>
      <td>CCVPE</td>
      <td align="right">9.63</td><td align="right">2.11</td>
      <td align="right">14.07</td><td align="right">2.64</td>
      <td align="right">27.90</td><td align="right">3.48</td>
    </tr>
    <tr>
      <td>FG²</td>
      <td align="right">9.76</td><td align="right">4.63</td>
      <td align="right">18.38</td><td align="right">8.14</td>
      <td align="right">38.41</td><td align="right">17.00</td>
    </tr>
    <tr>
      <td>Qwen3-VL-4B</td>
      <td align="right">5.36</td><td align="right">2.27</td>
      <td align="right">12.16</td><td align="right">3.52</td>
      <td align="right">23.03</td><td align="right">3.93</td>
    </tr>
    <tr>
      <td rowspan="3">Retrieval-based</td>
      <td>Sample4Geo</td>
      <td align="right">23.84</td><td align="right">20.85</td>
      <td align="right">22.80</td><td align="right">16.85</td>
      <td align="right">23.84</td><td align="right">15.89</td>
    </tr>
    <tr>
      <td>Sample4Geo + FG²</td>
      <td align="right">13.35</td><td align="right">5.17</td>
      <td align="right">12.80</td><td align="right">3.68</td>
      <td align="right">15.53</td><td align="right">4.72</td>
    </tr>
    <tr>
      <td>CIPER</td>
      <td align="right">18.69</td><td align="right">10.48</td>
      <td align="right">25.78</td><td align="right">8.61</td>
      <td align="right">40.79</td><td align="right">8.65</td>
    </tr>
    <tr>
      <td rowspan="3">Search-based</td>
      <td>Single-Hypothesis</td>
      <td align="right">5.00</td><td align="right">2.00</td>
      <td align="right">10.29</td><td align="right">2.27</td>
      <td align="right">21.42</td><td align="right">2.46</td>
    </tr>
    <tr>
      <td>RingMatch (Search-only)</td>
      <td align="right">4.32</td><td align="right"><strong>1.65</strong></td>
      <td align="right">8.03</td><td align="right">1.82</td>
      <td align="right">15.60</td><td align="right">1.92</td>
    </tr>
    <tr>
      <td><strong>RingMatch</strong></td>
      <td align="right"><strong>4.02</strong></td><td align="right"><strong>1.65</strong></td>
      <td align="right"><strong>6.57</strong></td><td align="right"><strong>1.79</strong></td>
      <td align="right"><strong>12.36</strong></td><td align="right"><strong>1.88</strong></td>
    </tr>
  </tbody>
</table>

### Cross-area

The models train on New York and Seattle and are evaluated in San Francisco and Chicago. As the region expands from 100 to 400 m, the median error of RingMatch increases from 1.94 to **2.04 m**. The mean increases more sharply, reflecting the cost of choosing a distant look-alike.

<table>
  <thead>
    <tr>
      <th rowspan="2">Approach</th>
      <th rowspan="2" align="left">Method</th>
      <th colspan="2">100 m</th>
      <th colspan="2">200 m</th>
      <th colspan="2">400 m</th>
    </tr>
    <tr>
      <th>Mean</th><th>Median</th>
      <th>Mean</th><th>Median</th>
      <th>Mean</th><th>Median</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td rowspan="4">End-to-end</td>
      <td>HC-Net</td>
      <td align="right">14.02</td><td align="right">5.10</td>
      <td align="right">44.12</td><td align="right">18.49</td>
      <td align="right">121.71</td><td align="right">110.38</td>
    </tr>
    <tr>
      <td>CCVPE</td>
      <td align="right">19.29</td><td align="right">3.58</td>
      <td align="right">41.65</td><td align="right">4.67</td>
      <td align="right">94.18</td><td align="right">7.69</td>
    </tr>
    <tr>
      <td>FG²</td>
      <td align="right">10.77</td><td align="right">5.22</td>
      <td align="right">21.68</td><td align="right">10.23</td>
      <td align="right">62.21</td><td align="right">35.56</td>
    </tr>
    <tr>
      <td>Qwen3-VL-4B</td>
      <td align="right">7.12</td><td align="right">3.87</td>
      <td align="right">17.25</td><td align="right">5.45</td>
      <td align="right">34.64</td><td align="right">6.16</td>
    </tr>
    <tr>
      <td rowspan="3">Retrieval-based</td>
      <td>Sample4Geo</td>
      <td align="right">25.02</td><td align="right">21.63</td>
      <td align="right">27.78</td><td align="right">18.01</td>
      <td align="right">34.80</td><td align="right">17.25</td>
    </tr>
    <tr>
      <td>Sample4Geo + FG²</td>
      <td align="right">14.00</td><td align="right">4.86</td>
      <td align="right">17.66</td><td align="right">3.36</td>
      <td align="right">26.38</td><td align="right">4.78</td>
    </tr>
    <tr>
      <td>CIPER</td>
      <td align="right">21.57</td><td align="right">12.46</td>
      <td align="right">40.41</td><td align="right">13.85</td>
      <td align="right">80.84</td><td align="right">22.59</td>
    </tr>
    <tr>
      <td rowspan="3">Search-based</td>
      <td>Single-Hypothesis</td>
      <td align="right">5.79</td><td align="right">2.48</td>
      <td align="right">12.90</td><td align="right">2.29</td>
      <td align="right">29.19</td><td align="right">2.40</td>
    </tr>
    <tr>
      <td>RingMatch (Search-only)</td>
      <td align="right">4.95</td><td align="right">1.95</td>
      <td align="right">11.01</td><td align="right">1.99</td>
      <td align="right">23.99</td><td align="right">2.09</td>
    </tr>
    <tr>
      <td><strong>RingMatch</strong></td>
      <td align="right"><strong>4.81</strong></td><td align="right"><strong>1.94</strong></td>
      <td align="right"><strong>9.31</strong></td><td align="right"><strong>1.96</strong></td>
      <td align="right"><strong>19.81</strong></td><td align="right"><strong>2.04</strong></td>
    </tr>
  </tbody>
</table>

## Search and verification

### Multi-hypothesis search preserves promising locations

The benefit of keeping multiple hypotheses grows as the aerial region expands. On the VIGOR-Pro same-area split, RingMatch (Search-only) reduces mean localization error relative to Single-Hypothesis by **13.6% at 100 m**, **22.0% at 200 m** and **27.2% at 400 m**.

To evaluate search independently of verification, we report the *top-k oracle mean error* at 400 m. For each panorama, the oracle selects the location closest to the ground truth among the *k* highest-ranked candidates. We vary search depth (*L*), samples per node (*M*) and pruning budget (*B*) one at a time, with defaults of *L* = 4, *M* = 16 and *B* = 4.

<p align="center">
  <img src="assets/search-analysis.png" width="100%" alt="Top-k oracle mean error for k from 1 to 5 on the 400 m same-area split. Deeper search and more samples per node reduce error. Pruning budgets of 4 and 8 give similar results at k = 2.">
</p>

**Sensitivity to search parameters.** Deeper search and more samples per node help retain accurate locations. At *k* = 2, increasing *L* from 1 to 4 reduces oracle error from 12.49 to 10.43 m. Increasing *M* from 8 to 16 reduces it from 12.94 to 10.43 m, with diminishing gains at higher sampling counts. The pruning budget has little effect once enough branches are retained (10.43 m for *B* = 4 and 10.46 m for *B* = 8).

With the default settings, oracle error falls from 15.60 m at *k* = 1 to 10.43 m at *k* = 2 and 8.52 m at *k* = 5. Expanding the shortlist from one to two candidates captures 73% of the reduction achievable with five, supporting our choice of a two-candidate shortlist for verification.

### Depth-ring evidence improves candidate verification

Depth rings help distinguish visually similar locations with different spatial layouts. On the 400 m same-area verification subset, mean error rises from 70.58 m with search alone to 81.06 m when the verifier uses only local patches. Adding depth rings lowers it to 58.17 m, and initializing the verifier from the trained search model further reduces it to **47.12 m**.

<p align="center">
  <img src="docs/assets/depth_ring_case_1720.webp" width="740" alt="The aerial ring at A has a long side opening absent from the ground ring. The ring at B follows the ground profile. A is 55.9 m from the camera and B is 0.1 m away.">
</p>

Both candidates lie on narrow streets lined with buildings. At **A**, a side street produces a long extension in the orange profile. The ground panorama has no corresponding opening. At **B**, the blue and green profiles agree along both sides of the street.

<details>
<summary><strong>Verifier ablation at all three scales</strong> · Mean error in meters ↓</summary>

Each entry gives the mean error over **all test examples / examples sent to the verifier**. The latter are pairs whose two candidates are at least 10 m apart. The search-only row uses the same subset for comparison.

| Verifier inputs and initialization | 100 m | 200 m | 400 m |
| --- | ---: | ---: | ---: |
| Search only | 4.32 / 22.59 | 8.03 / 41.64 | 15.60 / 70.58 |
| Local patches | 4.60 / 26.89 | 8.67 / 48.11 | 17.05 / 81.06 |
| + Depth rings | 4.26 / 21.67 | 7.36 / 34.77 | 13.89 / 58.17 |
| + Search initialization | **4.02 / 17.59** | **6.57 / 26.69** | **12.36 / 47.12** |

</details>

<details>
<summary><strong>Zero-shot verification with and without depth rings</strong> · Selection accuracy ↑</summary>

Each model sees the same candidate pairs from the same-area verification subset. A choice is correct if the selected candidate is closer to the camera. Ring-only picks the higher Pearson correlation with the ground ring. The fine-tuned RingMatch verifier provides a reference.

| Verifier | Fine-tuned | 200 m | 400 m |
| --- | :---: | ---: | ---: |
| Random | - | 50.00% | 50.00% |
| Ring-only | - | 67.29% | 69.42% |
| GPT-5.6 Terra | - | 56.93% | 59.47% |
| GPT-5.6 Terra + depth rings | - | **67.58%** | **66.21%** |
| Gemini-3.7 Flash | - | 66.70% | 72.56% |
| Gemini-3.7 Flash + depth rings | - | **69.92%** | **75.29%** |
| RingMatch | Yes | 81.92% | 82.81% |

</details>

## Citation

```bibtex
@misc{hu2026localrefinementwideareaprecise,
  title={Beyond Local Refinement: Wide-Area Precise Cross-View Localization},
  author={Qingguo Hu and Xinyu Ma and Yujie Lin and Yaoxiang Wang and
          Qi Shi and Zonghao Guo and Chi Chen and Jinsong Su},
  year={2026},
  eprint={2611.04759},
  archivePrefix={arXiv},
  primaryClass={cs.CV},
  url={https://arxiv.org/abs/2611.04759}
}
```

## License

RingMatch is released under the [Apache 2.0 license](LICENSE). See [third-party notices](THIRD_PARTY_NOTICES.md) for upstream software and datasets.
