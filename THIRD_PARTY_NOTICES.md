# Third-party software

RingMatch interoperates with, but does not redistribute, the following projects:

- PyTorch, Transformers, and vLLM for model inference.
- Qwen3-VL-4B-Instruct, obtained from its official model distribution.
- Depth Anything V2 Metric Outdoor Large, obtained from its official distribution.
- DINOv2-Base, obtained from its official distribution.
- [VIGOR](https://github.com/Jeff-Zilence/VIGOR#dataset) imagery, downloaded by the user under the dataset's research-use terms.
- [SliceMatch](https://github.com/tudelft-iv/SliceMatch/tree/main/VIGOR_corrected_labels) corrected location labels for VIGOR (Lentsch et al., CVPR 2023).

The VIGOR-Pro construction code is derived in part from the MIT-licensed VIGOR
data utilities. Dataset images and model weights are not included in this
repository.

VIGOR code notice:

> MIT License
>
> Copyright (c) 2021 Jeff-Zilence
>
> Permission is hereby granted, free of charge, to any person obtaining a copy
> of this software and associated documentation files (the "Software"), to deal
> in the Software without restriction, including without limitation the rights
> to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
> copies of the Software, and to permit persons to whom the Software is
> furnished to do so, subject to the following conditions:
>
> The above copyright notice and this permission notice shall be included in all
> copies or substantial portions of the Software.
>
> THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
> IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
> FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
> AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
> LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
> OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
> SOFTWARE.
