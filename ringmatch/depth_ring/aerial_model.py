from __future__ import annotations

import math
from dataclasses import dataclass

import torch
from torch import nn
from torch.nn import functional as F


@dataclass(frozen=True)
class AerialRingConfig:
    backbone_id: str = "facebook/dinov2-base"
    dpt_layer_indices: tuple[int, ...] = (2, 5, 8, 11)
    dpt_proj_dims: tuple[int, ...] = (96, 192, 384, 768)
    dpt_layer_scales: tuple[float, ...] = (4.0, 2.0, 1.0, 0.5)
    dpt_out_channels: int = 256
    n_bins: int = 360
    n_depth_bins: int = 80
    bin_spacing: str = "linear"
    d_min: float = 0.0
    d_max: float = 80.0
    azimuth_query_layers: int = 4
    azimuth_query_heads: int = 8
    azimuth_query_ffn: int = 1024
    q_embed_init_std: float = 1.0
    ray_radial_samples: int = 180
    ray_lateral_halfwidth: int = 1
    ray_r_min_frac: float = 0.01
    ray_r_max_frac: float = 1.0
    ray_lat_step_frac: float = 0.01
    cls_hidden: int = 128


class DinoV2MultiScaleBackbone(nn.Module):
    def __init__(self, model_id: str, layer_indices: tuple[int, ...]) -> None:
        super().__init__()
        from transformers import AutoModel

        self.model = AutoModel.from_pretrained(model_id)
        self.hidden_dim = int(self.model.config.hidden_size)
        self.patch = int(self.model.config.patch_size)
        self.layer_indices = tuple(layer_indices)
        for parameter in self.model.parameters():
            parameter.requires_grad_(False)
        self.model.eval()

    @property
    def patch_grid(self) -> int:
        return 644 // self.patch

    def train(self, mode: bool = True):
        super().train(mode)
        self.model.eval()
        return self

    def forward(self, images: torch.Tensor) -> list[torch.Tensor]:
        with torch.no_grad():
            output = self.model(pixel_values=images, output_hidden_states=True)
        return [output.hidden_states[index + 1][:, 1:] for index in self.layer_indices]


class ResidualConvUnit(nn.Module):
    def __init__(self, channels: int) -> None:
        super().__init__()
        self.act = nn.ReLU(inplace=True)
        self.conv1 = nn.Conv2d(channels, channels, 3, padding=1)
        self.conv2 = nn.Conv2d(channels, channels, 3, padding=1)

    def forward(self, inputs: torch.Tensor) -> torch.Tensor:
        return inputs + self.conv2(self.act(self.conv1(self.act(inputs))))


class FusionBlock(nn.Module):
    def __init__(self, channels: int) -> None:
        super().__init__()
        self.rcu_lo = ResidualConvUnit(channels)
        self.rcu_hi = ResidualConvUnit(channels)
        self.out_conv = nn.Conv2d(channels, channels, 1)

    def forward(self, high: torch.Tensor, low: torch.Tensor | None = None) -> torch.Tensor:
        if low is not None:
            low = F.interpolate(self.rcu_lo(low), size=high.shape[-2:], mode="bilinear", align_corners=False)
            high = high + low
        return self.out_conv(self.rcu_hi(high))


class DPTDecoder(nn.Module):
    def __init__(
        self,
        in_dim: int,
        patch_grid: int,
        proj_dims: tuple[int, ...],
        layer_scales: tuple[float, ...],
        out_channels: int,
    ) -> None:
        super().__init__()
        if len(proj_dims) != len(layer_scales):
            raise ValueError("DPT projection dimensions and scales must have equal length")
        self.patch_grid = patch_grid
        self.layer_scales = layer_scales
        self.projs = nn.ModuleList([nn.Conv2d(in_dim, width, 1) for width in proj_dims])
        self.reassemble_out = nn.ModuleList(
            [nn.Conv2d(width, out_channels, 3, padding=1, bias=False) for width in proj_dims]
        )
        self.fusion = nn.ModuleList([FusionBlock(out_channels) for _ in proj_dims])

    def forward(self, layer_tokens: list[torch.Tensor]) -> torch.Tensor:
        if len(layer_tokens) != len(self.projs):
            raise ValueError(f"Expected {len(self.projs)} feature levels")
        features = []
        expected_tokens = self.patch_grid**2
        for tokens, projection, reassemble, scale in zip(
            layer_tokens, self.projs, self.reassemble_out, self.layer_scales
        ):
            batch, count, width = tokens.shape
            if count != expected_tokens:
                raise ValueError(f"Expected {expected_tokens} patch tokens, got {count}")
            feature = tokens.transpose(1, 2).reshape(batch, width, self.patch_grid, self.patch_grid)
            target = max(1, round(self.patch_grid * scale))
            if target != self.patch_grid:
                feature = F.interpolate(feature, size=(target, target), mode="bilinear", align_corners=False)
            features.append(reassemble(projection(feature)))
        fused = None
        for index in range(len(features) - 1, -1, -1):
            fused = self.fusion[index](features[index], fused)
        assert fused is not None
        return fused


class FiLMFromCandidate(nn.Module):
    def __init__(self, dim: int, hidden: int = 256) -> None:
        super().__init__()
        self.net = nn.Sequential(
            nn.Linear(2, hidden),
            nn.GELU(),
            nn.Linear(hidden, dim * 2),
        )
        nn.init.zeros_(self.net[-1].weight)
        nn.init.zeros_(self.net[-1].bias)

    def forward(self, coordinate: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        return self.net(coordinate * 2.0 - 1.0).chunk(2, dim=-1)


def sample_ray_beam(
    feature_map: torch.Tensor,
    coordinate: torch.Tensor,
    *,
    azimuth_bins: int,
    radial_samples: int,
    lateral_halfwidth: int,
    minimum_radius_fraction: float,
    maximum_radius_fraction: float,
    lateral_step_fraction: float,
) -> torch.Tensor:
    """Sample a thin directional beam for every north-first azimuth query."""
    batch, channels, height, width = feature_map.shape
    device = feature_map.device
    lateral_count = 2 * lateral_halfwidth + 1
    reference_size = float(min(height, width))
    minimum_radius = max(1e-4, minimum_radius_fraction * reference_size)
    maximum_radius = max(minimum_radius + 1e-3, maximum_radius_fraction * reference_size)
    lateral_offsets = (
        torch.arange(-lateral_halfwidth, lateral_halfwidth + 1, device=device, dtype=torch.float32)
        * lateral_step_fraction
        * reference_size
    )
    angles = torch.arange(azimuth_bins, device=device, dtype=torch.float32) * (2.0 * math.pi / azimuth_bins)
    direction_x = torch.sin(angles)
    direction_y = -torch.cos(angles)
    perpendicular_x = -direction_y
    perpendicular_y = direction_x
    candidate_x = coordinate[:, 0].clamp(0.0, 1.0) * (width - 1)
    candidate_y = coordinate[:, 1].clamp(0.0, 1.0) * (height - 1)

    epsilon = 1e-6
    direction_x_b = direction_x.view(1, azimuth_bins)
    direction_y_b = direction_y.view(1, azimuth_bins)
    candidate_x_b = candidate_x.view(batch, 1)
    candidate_y_b = candidate_y.view(batch, 1)
    infinity = torch.full((batch, azimuth_bins), float("inf"), device=device, dtype=torch.float32)
    distance_x_positive = torch.where(
        direction_x_b > epsilon,
        ((width - 1) - candidate_x_b) / direction_x_b.clamp(min=epsilon),
        infinity,
    )
    distance_x_negative = torch.where(
        direction_x_b < -epsilon,
        -candidate_x_b / direction_x_b.clamp(max=-epsilon),
        infinity,
    )
    distance_y_positive = torch.where(
        direction_y_b > epsilon,
        ((height - 1) - candidate_y_b) / direction_y_b.clamp(min=epsilon),
        infinity,
    )
    distance_y_negative = torch.where(
        direction_y_b < -epsilon,
        -candidate_y_b / direction_y_b.clamp(max=-epsilon),
        infinity,
    )
    boundary_radius = torch.minimum(
        torch.minimum(distance_x_positive, distance_x_negative),
        torch.minimum(distance_y_positive, distance_y_negative),
    ).clamp(min=minimum_radius + 1e-3)
    ray_maximum = boundary_radius.clamp(max=maximum_radius)
    radial_fraction = torch.linspace(0.0, 1.0, radial_samples, device=device)
    radii = minimum_radius + (ray_maximum - minimum_radius).unsqueeze(-1) * radial_fraction

    offset_x = radii.unsqueeze(-1) * direction_x.view(1, azimuth_bins, 1, 1) + lateral_offsets.view(
        1, 1, 1, lateral_count
    ) * perpendicular_x.view(1, azimuth_bins, 1, 1)
    offset_y = radii.unsqueeze(-1) * direction_y.view(1, azimuth_bins, 1, 1) + lateral_offsets.view(
        1, 1, 1, lateral_count
    ) * perpendicular_y.view(1, azimuth_bins, 1, 1)
    sample_x = candidate_x.view(batch, 1, 1, 1) + offset_x
    sample_y = candidate_y.view(batch, 1, 1, 1) + offset_y
    grid = torch.stack(
        [
            2.0 * sample_x / max(width - 1, 1) - 1.0,
            2.0 * sample_y / max(height - 1, 1) - 1.0,
        ],
        dim=-1,
    )
    grid = grid.reshape(batch, azimuth_bins, radial_samples * lateral_count, 2)
    grid = grid.to(dtype=feature_map.dtype).contiguous()
    with torch.backends.cudnn.flags(enabled=False):
        sampled = F.grid_sample(
            feature_map.contiguous(),
            grid,
            mode="bilinear",
            padding_mode="zeros",
            align_corners=True,
        )
    return (
        sampled.reshape(batch, channels, azimuth_bins, radial_samples, lateral_count)
        .permute(0, 2, 3, 4, 1)
        .contiguous()
    )


class RayBeamCrossAttention(nn.Module):
    def __init__(
        self,
        dim: int,
        heads: int,
        ffn_dim: int,
        radial_samples: int,
        lateral_samples: int,
    ) -> None:
        super().__init__()
        if dim % heads:
            raise ValueError("Attention width must be divisible by the number of heads")
        self.h = heads
        self.dh = dim // heads
        self.K_r = radial_samples
        self.S_lat = lateral_samples
        self.norm_q = nn.LayerNorm(dim)
        self.norm_kv = nn.LayerNorm(dim)
        self.q_proj = nn.Linear(dim, dim)
        self.k_proj = nn.Linear(dim, dim)
        self.v_proj = nn.Linear(dim, dim)
        self.out_proj = nn.Linear(dim, dim)
        self.radial_pe = nn.Parameter(torch.zeros(radial_samples, dim))
        self.lateral_pe = nn.Parameter(torch.zeros(lateral_samples, dim))
        nn.init.trunc_normal_(self.radial_pe, std=0.02)
        nn.init.trunc_normal_(self.lateral_pe, std=0.02)
        self.norm_ffn = nn.LayerNorm(dim)
        self.ffn = nn.Sequential(
            nn.Linear(dim, ffn_dim),
            nn.GELU(),
            nn.Dropout(0.0),
            nn.Linear(ffn_dim, dim),
            nn.Dropout(0.0),
        )

    def forward(self, query: torch.Tensor, beam: torch.Tensor) -> torch.Tensor:
        batch, azimuths, width = query.shape
        samples = self.K_r * self.S_lat
        position = self.radial_pe[None, None, :, None] + self.lateral_pe[None, None, None, :]
        memory = self.norm_kv(beam + position).reshape(batch, azimuths, samples, width)
        projected_query = self.q_proj(self.norm_q(query)).view(batch, azimuths, self.h, self.dh)
        key = self.k_proj(memory).view(batch, azimuths, samples, self.h, self.dh)
        value = self.v_proj(memory).view(batch, azimuths, samples, self.h, self.dh)
        scores = torch.einsum("bnhd,bnshd->bnhs", projected_query, key) / math.sqrt(self.dh)
        attention = F.softmax(scores, dim=-1)
        update = torch.einsum("bnhs,bnshd->bnhd", attention, value).reshape(batch, azimuths, width)
        query = query + self.out_proj(update)
        return query + self.ffn(self.norm_ffn(query))


class BinsFormerHead(nn.Module):
    def __init__(self, in_dim: int, classes: int, hidden: int) -> None:
        super().__init__()
        self.net = nn.Sequential(
            nn.LayerNorm(in_dim),
            nn.Linear(in_dim, hidden),
            nn.GELU(),
            nn.Linear(hidden, classes),
        )

    def forward(self, features: torch.Tensor, centers: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        logits = self.net(features)
        probabilities = F.softmax(logits, dim=-1)
        return logits, (probabilities * centers[:, None]).sum(dim=-1)


class AerialRingPredictor(nn.Module):
    """Frozen DINOv2, DPT fusion, ray-beam queries, and fixed metric bins."""

    def __init__(self, config: AerialRingConfig | None = None) -> None:
        super().__init__()
        self.cfg = config or AerialRingConfig()
        cfg = self.cfg
        self.backbone = DinoV2MultiScaleBackbone(cfg.backbone_id, cfg.dpt_layer_indices)
        self.dpt = DPTDecoder(
            self.backbone.hidden_dim,
            self.backbone.patch_grid,
            cfg.dpt_proj_dims,
            cfg.dpt_layer_scales,
            cfg.dpt_out_channels,
        )
        self.dim = cfg.dpt_out_channels
        self.q_embed = nn.Embedding(cfg.n_bins, self.dim)
        nn.init.trunc_normal_(self.q_embed.weight, std=cfg.q_embed_init_std)
        self.film = FiLMFromCandidate(self.dim)
        self.mem_norm = nn.LayerNorm(self.dim)
        lateral_samples = 2 * cfg.ray_lateral_halfwidth + 1
        self.decoder = nn.ModuleList(
            [
                RayBeamCrossAttention(
                    self.dim,
                    cfg.azimuth_query_heads,
                    cfg.azimuth_query_ffn,
                    cfg.ray_radial_samples,
                    lateral_samples,
                )
                for _ in range(cfg.azimuth_query_layers)
            ]
        )
        self.norm_q_out = nn.LayerNorm(self.dim)
        if cfg.bin_spacing == "linear":
            centers = torch.linspace(cfg.d_min, cfg.d_max, cfg.n_depth_bins)
        elif cfg.bin_spacing == "log":
            centers = torch.expm1(torch.linspace(0, math.log1p(cfg.d_max), cfg.n_depth_bins))
        else:
            raise ValueError(f"Unsupported depth bin spacing: {cfg.bin_spacing}")
        self.register_buffer("fixed_bin_centers", centers, persistent=False)
        self.head = BinsFormerHead(self.dim, cfg.n_depth_bins, cfg.cls_hidden)

    def train(self, mode: bool = True):
        super().train(mode)
        self.backbone.model.eval()
        return self

    def forward_full(self, images: torch.Tensor, coordinate: torch.Tensor) -> dict[str, torch.Tensor]:
        pad_height = 644 - images.shape[-2]
        pad_width = 644 - images.shape[-1]
        if pad_height < 0 or pad_width < 0:
            raise ValueError("Aerial crops must not exceed 644 pixels per side")
        if pad_height or pad_width:
            images = F.pad(
                images,
                (
                    pad_width // 2,
                    pad_width - pad_width // 2,
                    pad_height // 2,
                    pad_height - pad_height // 2,
                ),
                mode="reflect",
            )
        feature_map = self.dpt(self.backbone(images))
        query = self.q_embed.weight[None].expand(images.shape[0], -1, -1).contiguous()
        scale, shift = self.film(coordinate)
        query = query * (1.0 + scale[:, None]) + shift[:, None]
        cfg = self.cfg
        beam = sample_ray_beam(
            feature_map,
            coordinate,
            azimuth_bins=cfg.n_bins,
            radial_samples=cfg.ray_radial_samples,
            lateral_halfwidth=cfg.ray_lateral_halfwidth,
            minimum_radius_fraction=cfg.ray_r_min_frac,
            maximum_radius_fraction=cfg.ray_r_max_frac,
            lateral_step_fraction=cfg.ray_lat_step_frac,
        )
        for block in self.decoder:
            query = block(query, beam)
        query = self.norm_q_out(query)
        centers = self.fixed_bin_centers[None].expand(images.shape[0], -1)
        logits, depth = self.head(query, centers)
        return {"depth": depth, "logits": logits, "bin_centers": centers}

    def forward(self, images: torch.Tensor, coordinate: torch.Tensor) -> torch.Tensor:
        return self.forward_full(images, coordinate)["depth"]

    @torch.inference_mode()
    def predict_meters(self, images: torch.Tensor, coordinate: torch.Tensor) -> torch.Tensor:
        output = self.forward_full(images, coordinate)
        indices = output["logits"].argmax(dim=-1)
        return output["bin_centers"].gather(1, indices)
