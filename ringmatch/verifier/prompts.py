from __future__ import annotations

from typing import Sequence


def verifier_prompt(candidate_a: Sequence[float], candidate_b: Sequence[float], crop_size: int = 640) -> str:
    """Exact semantic content of the six-image prompt reported in the paper."""
    return f"""
You are given six images:
- Image 1: a ground-level 360° panoramic view from the unknown camera location.
- Image 2: the full satellite image with two candidate camera locations marked.
- Image 3: a {crop_size}×{crop_size} satellite crop centered on Candidate A (red marker).
- Image 4: a {crop_size}×{crop_size} satellite crop centered on Candidate B (blue marker).
- Image 5: a polar plot comparing two depth rings:
    * BLACK — depth ring derived from Image 1 (the panorama).
    * RED   — depth ring predicted for Candidate A's satellite crop.
- Image 6: the same comparison for Candidate B:
    * BLACK — the same panorama depth ring as in Image 5.
    * BLUE  — depth ring predicted for Candidate B's satellite crop.

Candidate positions (normalized to [0, 1000]):
- A (Red): [{candidate_a[0]:.1f}, {candidate_a[1]:.1f}]
- B (Blue): [{candidate_b[0]:.1f}, {candidate_b[1]:.1f}]

Determine which candidate location better matches the camera position of the panoramic image.

Compare the visual surroundings of each candidate in the satellite images with what is visible in the panorama. Consider:
- Road patterns: intersections, lane markings, crosswalks, road width and curvature
- Buildings: color, size, shape, roof type, relative position to the road
- Vegetation: trees, their size and arrangement, proximity to the road
- Landmarks: parking lots, bridges, special structures, fences, walls
- Spatial layout: which side of the road features appear on, relative distances between objects
- Depth-ring agreement (Images 5-6): the correct candidate's colored curve should track the BLACK panorama curve more closely than the other candidate's does. Compare the overall envelope and the azimuths of sharp transitions. If NEITHER colored curve follows the black curve, the depth ring is uninformative for this sample and you should rely on Images 1-4.

Use Image 2 for global context, Images 3–4 for local detail around each candidate, and Images 5–6 for cross-view geometric consistency. Focus on features that clearly distinguish the two candidates. Prioritize strong, unambiguous visual evidence over minor differences.

Provide your final answer as \\boxed{{A}} or \\boxed{{B}}."""
