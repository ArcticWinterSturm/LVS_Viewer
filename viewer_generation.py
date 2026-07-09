#!/usr/bin/env python3
"""
viewer_generation.py — SD 1.5 Diffusion + Runware API Generation  (Locusta 2.0.0)
AGPL v3 · ArcticWinter

Two generation backends:
  - Local:  SD 1.5 + ControlNet + Hyper-SD 4-step → /diffusion/
  - Remote: Runware API (single-threaded)         → /regens/

Queue is single-threaded: only one job runs at a time (local or remote).

IMPORTANT: torch and diffusers are NOT imported at module level.
They are loaded lazily when ImageGenerator.load() is first called.
HF_HUB_OFFLINE=1 prevents any HuggingFace phone-home.
"""

from __future__ import annotations

import os
import traceback

# ── Offline mode: NEVER phone home after installer ─────────────────────
# Must be set BEFORE any huggingface_hub / diffusers / transformers import.
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
# Suppress diffusers/transformers tqdm progress bars
os.environ["TQDM_DISABLE"] = "1"

import re
import glob
import json
import random
import threading
import time
import urllib.request
import urllib.error
from typing import Optional, List, Callable, Dict, Tuple
from dataclasses import dataclass

from PIL import Image

# Surgical fix: decode_edge_map is used by _process_local/_process_runware
# but was never imported at module level → queue thread crashed with
# NameError on first job and the GUI looked like it "hung" forever.
from viewer_hed import decode_edge_map

# ── Constants ───────────────────────────────────────────────────────────

CLIP_MAX_WORDS = 77
DIFFUSION_DIR = "diffusion"
REGENS_DIR = "regens"
SELECT_DIR = "select"
SELECT_BACKUP_DIR = os.path.join("select", "backup")
MAX_PER_STEM = 10

# Safeguard v2: tiled stochastic adversarial perturbation.
# Works at VAE-native tile scale instead of full-image backprop/upscaled low-res delta.
SAFEGUARD_TILE_MIN = 480
SAFEGUARD_TILE_MAX = 512
SAFEGUARD_EPSILON_MIN = 0.02
SAFEGUARD_EPSILON_MAX = 0.05
SAFEGUARD_STEPS_MIN = 2
SAFEGUARD_STEPS_MAX = 5
SAFEGUARD_FEATHER = 32
SAFEGUARD_MIN_TILE_DIM = 256
SAFEGUARD_QUALITY = 97          # high-Q JPEG to preserve perturbation
# Compatibility defaults for old call sites / labels.
SAFEGUARD_EPSILON = 0.03
SAFEGUARD_STEPS = 4

DEFAULT_CCS = 1.0
DEFAULT_CFG = 1.5
DEFAULT_STEPS = 4
DEFAULT_SEED = 42

DEFAULT_NEGATIVE_PROMPT = (
    "blurry, low quality, cartoon, painting, text, watermark, duplicate"
)

# FLUX.2 [klein] 4B for now (testing) — override via env like the mask module
DEFAULT_RUNWARE_MODEL = os.environ.get("RUNWARE_MODEL", "runware:400@4")
DEFAULT_RUNWARE_API = os.environ.get("RUNWARE_API_URL", "https://api.runware.ai/v1")

CCS_PRESETS = [
    {"ccs": 0.6, "cfg": 1.2},
    {"ccs": 0.8, "cfg": 1.5},
    {"ccs": 1.0, "cfg": 1.5},
    {"ccs": 1.0, "cfg": 1.8},
    {"ccs": 1.1, "cfg": 2.0},
]

BUCKET_CANDIDATES = [
    (768, 512), (512, 768), (512, 832),
    (832, 512), (576, 768), (768, 576),
    (512, 512), (640, 640),
]

# ── Feature detection — LAZY, no imports ────────────────────────────────

GENERATION_AVAILABLE = None  # None = not checked yet


def check_generation_available() -> bool:
    """Check if torch is installed WITHOUT importing it or diffusers.

    Uses importlib.util.find_spec which is a pure metadata check —
    no modules are loaded, no HuggingFace downloads triggered.
    Result is cached after first call.
    """
    global GENERATION_AVAILABLE
    if GENERATION_AVAILABLE is not None:
        return GENERATION_AVAILABLE
    try:
        import importlib.util
        GENERATION_AVAILABLE = (
            importlib.util.find_spec("torch") is not None
            and importlib.util.find_spec("diffusers") is not None
        )
    except Exception:
        GENERATION_AVAILABLE = False
    return GENERATION_AVAILABLE


# ── Utilities ───────────────────────────────────────────────────────────

def compute_bucket(w: int, h: int):
    if w <= 0 or h <= 0:
        return (512, 512)
    ratio = w / h
    return min(BUCKET_CANDIDATES, key=lambda s: abs((s[0] / s[1]) - ratio))


def filter_prompt(text: str, hesitancy_phrases: Optional[List[str]] = None) -> str:
    if not text:
        return ""
    result = text.lower().strip()
    if hesitancy_phrases:
        for phrase in sorted(hesitancy_phrases, key=len, reverse=True):
            result = result.replace(phrase.lower(), " ")
    result = re.sub(r"\s+", " ", result).strip()
    words = result.split()
    if len(words) > CLIP_MAX_WORDS:
        result = " ".join(words[:CLIP_MAX_WORDS])
    return result


def runware_dimensions(w: int, h: int) -> Tuple[int, int]:
    """Runware imageInference dims: ints in [128, 2048], multiples of 16.

    Mirrors the proven mask_common helper: preserve aspect ratio, shrink
    oversized sources to fit 1280, never upscale unless below API minimum.
    """
    if w <= 0 or h <= 0:
        return (512, 512)
    scale = min(1.0, 1280.0 / w, 1280.0 / h)
    rw = int(round(w * scale / 16) * 16)
    rh = int(round(h * scale / 16) * 16)
    if rw < 128 or rh < 128:
        scale = max(128.0 / w, 128.0 / h)
        rw = int(round(w * scale / 16) * 16)
        rh = int(round(h * scale / 16) * 16)
    rw = max(128, min(1280, (rw // 16) * 16))
    rh = max(128, min(1280, (rh // 16) * 16))
    return rw, rh


# ── API Key ─────────────────────────────────────────────────────────────

def read_runware_key(app_dir: str) -> Optional[str]:
    """Read API key — same lookup order as the working mask module:
      1. RUNWARE_API_KEY / RUNWARE_API_TOKEN env var
      2. <working_dir>/runware.key
      3. directory containing this module / runware.key
    File may contain the bare key or RUNWARE_API_KEY=... lines."""
    env = os.environ.get("RUNWARE_API_KEY") or os.environ.get("RUNWARE_API_TOKEN")
    if env and env.strip():
        return env.strip()

    candidates = []
    for d in (app_dir, os.path.dirname(os.path.abspath(__file__))):
        if d:
            p = os.path.join(d, "runware.key")
            if p not in candidates:
                candidates.append(p)

    for key_file in candidates:
        if not os.path.isfile(key_file):
            continue
        try:
            for line in open(key_file, encoding="utf-8", errors="replace"):
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if "=" in line:
                    line = line.split("=", 1)[1].strip()
                line = line.strip().strip('"').strip("'")
                if line:
                    return line
        except Exception:
            continue
    return None


# ── Generation Cache (local /diffusion/) ────────────────────────────────

class GenerationCache:
    """Manages locally-generated images in /diffusion folder."""

    def __init__(self, working_dir: str):
        self.dir = os.path.join(working_dir, DIFFUSION_DIR)
        os.makedirs(self.dir, exist_ok=True)

    def get_versions(self, stem: str, prefix: str = "gen") -> List[str]:
        if not stem:
            return []
        pattern = os.path.join(self.dir, f"{stem}_{prefix}*.jpg")
        return sorted(glob.glob(pattern))

    def get_latest(self, stem: str, prefix: str = "gen") -> Optional[str]:
        versions = self.get_versions(stem, prefix)
        return versions[-1] if versions else None

    def has_generation(self, stem: str, prefix: str = "gen") -> bool:
        return bool(self.get_versions(stem, prefix))

    def count_versions(self, stem: str, prefix: str = "gen") -> int:
        return len(self.get_versions(stem, prefix))

    def save_new(self, stem: str, image: Image.Image, prefix: str = "gen",
                 quality: int = 90) -> str:
        existing = self.get_versions(stem, prefix)
        next_num = 1
        if existing:
            last = os.path.basename(existing[-1])
            m = re.search(rf"_{prefix}(\d+)\.jpg$", last)
            if m:
                next_num = int(m.group(1)) + 1
        filename = f"{stem}_{prefix}{next_num:03d}.jpg"
        path = os.path.join(self.dir, filename)
        image.save(path, quality=quality)
        return path

    def count_all_generated(self, prefix: str = "gen") -> int:
        if not os.path.isdir(self.dir):
            return 0
        count = 0
        for f in os.listdir(self.dir):
            if re.match(rf"(.+)_{prefix}\d+\.jpg$", f):
                count += 1
        return count


# ── Regens Cache (remote /regens/) ──────────────────────────────────────

class RegensCache:
    """Manages Runware-generated images in /regens folder."""

    def __init__(self, working_dir: str):
        self.dir = os.path.join(working_dir, REGENS_DIR)
        os.makedirs(self.dir, exist_ok=True)

    def get_versions(self, stem: str) -> List[str]:
        if not stem:
            return []
        pattern = os.path.join(self.dir, f"{stem}_regen*.png")
        return sorted(glob.glob(pattern))

    def get_latest(self, stem: str) -> Optional[str]:
        versions = self.get_versions(stem)
        return versions[-1] if versions else None

    def has_regen(self, stem: str) -> bool:
        return bool(self.get_versions(stem))

    def count_versions(self, stem: str) -> int:
        return len(self.get_versions(stem))

    def save_new(self, stem: str, image: Image.Image) -> str:
        existing = self.get_versions(stem)
        next_num = 1
        if existing:
            last = os.path.basename(existing[-1])
            m = re.search(r"_regen(\d+)\.png$", last)
            if m:
                next_num = int(m.group(1)) + 1
        filename = f"{stem}_regen{next_num:03d}.png"
        path = os.path.join(self.dir, filename)
        image.save(path, "PNG")
        return path


# ── Image Generator (Local SD 1.5) ─────────────────────────────────────

class ImageGenerator:
    """SD 1.5 + ControlNet (HED softedge) + Hyper-SD 4-step.

    Nothing is loaded until load() is called.
    All torch/diffusers imports happen inside load().
    HF_HUB_OFFLINE=1 + TQDM_DISABLE=1 already set at module level.
    """

    def __init__(self, log: Callable[[str], None] = print):
        self._log = log
        self.pipe = None
        self.device = "cpu"
        self._loaded = False
        self._loading = False

    def is_loaded(self) -> bool:
        return self._loaded

    def is_loading(self) -> bool:
        return self._loading

    def load(self) -> bool:
        if self._loaded:
            return True
        if self._loading:
            return False

        if not check_generation_available():
            self._log("Generation unavailable — torch/diffusers not installed")
            return False

        self._loading = True
        try:
            import torch as _torch
            from diffusers import (
                ControlNetModel as _CN,
                StableDiffusionControlNetPipeline as _Pipe,
                EulerDiscreteScheduler as _Sched,
            )

            self.device = "cuda" if _torch.cuda.is_available() else "cpu"
            dtype = _torch.float16 if self.device == "cuda" else _torch.float32

            self._log("Loading ControlNet (softedge)…")
            controlnet = _CN.from_pretrained(
                "lllyasviel/control_v11p_sd15_softedge",
                torch_dtype=dtype,
                local_files_only=True,
            )

            self._log("Loading SD 1.5 (unet, vae, text_encoder, tokenizer)…")
            self.pipe = _Pipe.from_pretrained(
                "stable-diffusion-v1-5/stable-diffusion-v1-5",
                controlnet=controlnet,
                torch_dtype=dtype,
                safety_checker=None,
                feature_extractor=None,      # not needed for generation, skip it
                requires_safety_checker=False,
                local_files_only=True,
            )

            self._log("Loading Hyper-SD 4-step LoRA…")
            self.pipe.load_lora_weights(
                "ByteDance/Hyper-SD",
                weight_name="Hyper-SD15-4steps-lora.safetensors",
                local_files_only=True,
            )

            try:
                self.pipe.fuse_lora()
            except Exception:
                pass

            self._log("Configuring scheduler (Euler, trailing)…")
            self.pipe.scheduler = _Sched.from_config(
                self.pipe.scheduler.config,
                timestep_spacing="trailing",
            )

            if self.device == "cuda":
                self.pipe.enable_model_cpu_offload()
            self.pipe.enable_vae_slicing()
            # Use attention slicing (safe) instead of xformers.
            # xformers custom CUDA kernels cause BAD_POOL BSODs on driver/CUDA
            # mismatches and bypass Python exception handling (kernel crash).
            # This was the cause of the BAD_POOL blue-screen during generation.
            self.pipe.enable_attention_slicing()

            self._loaded = True
            self._loading = False
            self._log("SD 1.5 ready")
            return True

        except Exception as e:
            self._loading = False
            # Full diagnostic on failure
            self._log(f"Load failed: {e}")
            tb = traceback.format_exc()
            # Print each line of the traceback separately so it all
            # reaches the status bar / log queue
            for line in tb.strip().splitlines():
                self._log(f"  {line}")
            return False

    def generate(
        self,
        prompt: str,
        negative_prompt: str,
        edge_image: Image.Image,
        ccs: float = DEFAULT_CCS,
        cfg: float = DEFAULT_CFG,
        steps: int = DEFAULT_STEPS,
        seed: int = DEFAULT_SEED,
    ) -> Optional[Image.Image]:
        if not self._loaded:
            return None

        import torch as _torch

        bucket = compute_bucket(edge_image.width, edge_image.height)
        edge_resized = edge_image.resize(bucket, Image.LANCZOS)

        try:
            gen_device = "cpu" if self.device == "cpu" else self.device
            generator = _torch.Generator(device=gen_device).manual_seed(seed)

            # Clear fragmented CUDA cache before inference to reduce the
            # chance of GPU memory pool exhaustion/corruption.
            if self.device == "cuda":
                _torch.cuda.empty_cache()

            result = self.pipe(
                prompt=prompt,
                negative_prompt=negative_prompt,
                image=edge_resized,
                num_inference_steps=steps,
                guidance_scale=cfg,
                controlnet_conditioning_scale=ccs,
                width=bucket[0],
                height=bucket[1],
                generator=generator,
            ).images[0]

            return result

        except Exception as e:
            self._log(f"Generation failed: {e}")
            return None

    def unload(self):
        if self._loaded:
            del self.pipe
            self.pipe = None
            self._loaded = False
            if check_generation_available():
                import torch as _torch
                if _torch.cuda.is_available():
                    _torch.cuda.empty_cache()
            self._log("Generator unloaded")


# ── Safeguard Perturbator (VAE-adversarial image poisoning) ────────────

class SafeguardPerturbator:
    """VAE-adversarial perturbation targeting SD 1.5's bottleneck.

    Safeguard v2 creates a subtle adversarial perturbation by optimizing
    stochastic 480-512px tiles against the SD1.5 VAE reconstruction path.
    It is single-image / single-tile on GPU: full-image accumulation stays on
    CPU, which keeps 8GB cards viable.

    Approach:
      1. Build rigid + random tile schedule over the selected JPEG.
      2. For each tile, freeze VAE weights and optimize only image delta.
      3. Use encode → latent mean → decode → reconstruction loss.
      4. Project each tile delta into its epsilon ball.
      5. Feather/average tile deltas into a full-image perturbation map.

    The VAE is the same in all SD1.5 variants (including Hyper-SD/Lightning —
    the LoRA modifies only the UNet), so the perturbation targets that shared
    compression bottleneck.
    """

    # SD 1.5 repo that ships the VAE we attack (already staged offline by the
    # installer). We only ever load its `vae` subfolder — never the UNet,
    # ControlNet, text encoder or LoRA.
    VAE_MODEL = "stable-diffusion-v1-5/stable-diffusion-v1-5"

    def __init__(self, log: Callable[[str], None] = print):
        self._log = log
        self._vae = None
        self._device = "cpu"

    def is_available(self) -> bool:
        return check_generation_available()

    def _ensure_vae(self) -> bool:
        """Lazily load a STANDALONE fp32 AutoencoderKL.

        Safeguard only needs the VAE encoder. Loading the full generation
        pipeline (ControlNet + UNet + Hyper-SD LoRA) just to reach `pipe.vae`
        was wasteful, and the pipeline's cpu-offload hooks + fp16 weights were
        the root cause of the hard CUDA fault and the NaN/black output. A plain
        fp32 VAE with no accelerate hooks sidesteps both.
        """
        if self._vae is not None:
            return True
        if not check_generation_available():
            self._log("Safeguard: torch/diffusers not installed")
            return False
        try:
            import torch
            from diffusers import AutoencoderKL
            self._device = "cuda" if torch.cuda.is_available() else "cpu"
            self._log("Safeguard: loading standalone SD1.5 VAE (fp32)…")
            vae = AutoencoderKL.from_pretrained(
                self.VAE_MODEL,
                subfolder="vae",
                torch_dtype=torch.float32,
                local_files_only=True,
            )
            vae.eval()
            vae.requires_grad_(False)   # only the image delta gets gradients
            vae.to(self._device)
            self._vae = vae
            self._log(f"Safeguard: VAE ready on {self._device}")
            return True
        except Exception as e:
            self._log(f"Safeguard: VAE load failed: {e}")
            traceback.print_exc()
            return False

    def unload(self):
        if self._vae is not None:
            try:
                import torch
                del self._vae
                self._vae = None
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
            except Exception:
                self._vae = None

    def poison(
        self,
        image: Image.Image,
        epsilon: float = SAFEGUARD_EPSILON,
        steps: int = SAFEGUARD_STEPS,
    ) -> Optional[Image.Image]:
        """Apply Safeguard v2 tiled stochastic VAE-adversarial perturbation.

        This processes one JPEG at a time, and inside that image processes one
        ~480-512px tile at a time. Full-image accumulation stays on CPU, so the
        GPU only sees a single tile + VAE activations. This is the 8GB path.
        """
        if not self._ensure_vae():
            return None
        try:
            import torch
            import torch.nn.functional as F
            import numpy as np

            img = image.convert("RGB")
            img_w, img_h = img.size
            img_np_u8 = np.array(img)
            img_np = img_np_u8.astype(np.float32) / 127.5 - 1.0
            img_t = torch.from_numpy(img_np).permute(2, 0, 1).unsqueeze(0)

            # CPU accumulation buffers: one full-image delta sum + feather weights.
            accum_delta = torch.zeros_like(img_t, dtype=torch.float32)
            accum_weight = torch.zeros(1, 1, img_h, img_w, dtype=torch.float32)

            vae = self._vae
            device = self._device
            dtype = torch.float32   # fp32 everywhere: fp16 backprop NaN'd the delta
            if device == "cuda":
                torch.cuda.empty_cache()

            tiles = self._generate_tile_schedule(img_h, img_w, img_np_u8)
            self._log(
                f"Safeguard v2: {len(tiles)} tiles for {img_w}x{img_h} "
                f"(tile {SAFEGUARD_TILE_MIN}-{SAFEGUARD_TILE_MAX}, "
                f"eps {SAFEGUARD_EPSILON_MIN:.2f}-{SAFEGUARD_EPSILON_MAX:.2f})"
            )

            ok_tiles = 0
            for idx, (y0, x0, th, tw, t_steps, t_eps) in enumerate(tiles, start=1):
                tile_cpu = img_t[:, :, y0:y0 + th, x0:x0 + tw]
                tile = tile_cpu.to(device=device, dtype=dtype)
                try:
                    delta = self._optimize_tile(
                        vae=vae, tile_tensor=tile, steps=t_steps,
                        epsilon=t_eps, device=device,
                        torch=torch, F=F,
                    ).cpu().float()
                except Exception as tile_e:
                    self._log(
                        f"  tile {idx:02d}/{len(tiles)} failed/skipped: {tile_e}"
                    )
                    try:
                        del tile
                        if device == "cuda":
                            torch.cuda.empty_cache()
                    except Exception:
                        pass
                    continue

                mask = self._make_feather_mask(th, tw, SAFEGUARD_FEATHER, torch)
                accum_delta[:, :, y0:y0 + th, x0:x0 + tw] += delta * mask
                accum_weight[:, :, y0:y0 + th, x0:x0 + tw] += mask
                ok_tiles += 1

                self._log(
                    f"  tile {idx:02d}/{len(tiles)} pos=({y0},{x0}) "
                    f"size={tw}x{th} eps={t_eps:.3f} steps={t_steps}"
                )
                del tile, delta, mask
                if device == "cuda":
                    torch.cuda.empty_cache()

            if ok_tiles == 0:
                self._log("Safeguard v2: no tiles completed")
                return None

            weight_safe = torch.clamp(accum_weight, min=1e-6)
            final_delta = accum_delta / weight_safe
            final_delta = torch.nan_to_num(final_delta, nan=0.0,
                                           posinf=SAFEGUARD_EPSILON_MAX,
                                           neginf=-SAFEGUARD_EPSILON_MAX)
            final_delta = torch.clamp(final_delta, -SAFEGUARD_EPSILON_MAX, SAFEGUARD_EPSILON_MAX)
            uncovered = accum_weight.expand_as(final_delta) < 0.01
            final_delta[uncovered] = 0.0

            protected = torch.clamp(img_t + final_delta, -1.0, 1.0)
            out_np = ((protected.squeeze(0).permute(1, 2, 0).numpy() + 1.0) * 127.5)
            out_np = np.nan_to_num(out_np, nan=0.0, posinf=255.0, neginf=0.0)
            out_np = out_np.clip(0, 255).astype(np.uint8)

            coverage = float((accum_weight > 0.01).float().mean().item() * 100.0)
            avg_depth = float(accum_weight[accum_weight > 0.01].mean().item()) if coverage > 0 else 0.0
            self._log(
                f"Safeguard v2 complete: {ok_tiles}/{len(tiles)} tiles, "
                f"coverage={coverage:.1f}%, avg feather depth={avg_depth:.2f}"
            )
            if device == "cuda":
                torch.cuda.empty_cache()
            return Image.fromarray(out_np, "RGB")

        except Exception as e:
            try:
                import torch
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
            except Exception:
                pass
            self._log(f"Safeguard v2 failed: {e}")
            traceback.print_exc()
            return None

    @staticmethod
    def _make_feather_mask(h: int, w: int, border: int, torch):
        """Cosine-ramped CPU mask: 1 in center, 0 at tile edges."""
        b = max(0, min(border, h // 2, w // 2))
        mask = torch.ones(1, 1, h, w, dtype=torch.float32)
        if b <= 0:
            return mask
        ramp = (1 - torch.cos(torch.linspace(0, torch.pi, b))) / 2
        mask[:, :, :b, :] *= ramp.view(-1, 1)
        mask[:, :, -b:, :] *= ramp.flip(0).view(-1, 1)
        mask[:, :, :, :b] *= ramp.view(1, -1)
        mask[:, :, :, -b:] *= ramp.flip(0).view(1, -1)
        return mask

    @staticmethod
    def _tile_priority(tile_np) -> float:
        """0..1 gradient-energy saliency hint for steps/epsilon bias."""
        import numpy as np
        if tile_np.size == 0:
            return 0.0
        gray = tile_np.astype(np.float32).mean(axis=2)
        gy = np.abs(np.diff(gray, axis=0)).mean() if gray.shape[0] > 1 else 0.0
        gx = np.abs(np.diff(gray, axis=1)).mean() if gray.shape[1] > 1 else 0.0
        return float(np.clip((gx + gy) / 2.0 / 30.0, 0.0, 1.0))

    def _generate_tile_schedule(self, img_h: int, img_w: int, img_np_u8) -> List[Tuple[int, int, int, int, int, float]]:
        """Two-pass rigid+random tile schedule: (y0,x0,th,tw,steps,epsilon)."""
        import random as _random
        tiles: List[Tuple[int, int, int, int, int, float]] = []

        def _axis_positions(length: int, tile: int, stride: int) -> List[int]:
            if length <= tile:
                return [0]
            pos = list(range(0, max(1, length - tile + 1), stride))
            last = length - tile
            if not pos or pos[-1] != last:
                pos.append(last)
            return sorted(set(max(0, p) for p in pos))

        def _params_for(y0: int, x0: int, th: int, tw: int):
            pr = self._tile_priority(img_np_u8[y0:y0 + th, x0:x0 + tw, :])
            # Saliency biases cost/protection; random jitter keeps depth stochastic.
            steps = SAFEGUARD_STEPS_MIN + round(pr * (SAFEGUARD_STEPS_MAX - SAFEGUARD_STEPS_MIN))
            steps = max(SAFEGUARD_STEPS_MIN, min(SAFEGUARD_STEPS_MAX, steps + _random.choice([-1, 0, 0, 1])))
            eps = SAFEGUARD_EPSILON_MIN + pr * (SAFEGUARD_EPSILON_MAX - SAFEGUARD_EPSILON_MIN)
            eps += _random.uniform(-0.004, 0.004)
            eps = max(SAFEGUARD_EPSILON_MIN, min(SAFEGUARD_EPSILON_MAX, eps))
            return steps, eps

        # Pass 1: anchored grid, including right/bottom edge anchors.
        ts = 504
        stride = ts - SAFEGUARD_FEATHER
        for y0 in _axis_positions(img_h, ts, stride):
            for x0 in _axis_positions(img_w, ts, stride):
                th = min(ts, img_h - y0) // 8 * 8
                tw = min(ts, img_w - x0) // 8 * 8
                if th < SAFEGUARD_MIN_TILE_DIM or tw < SAFEGUARD_MIN_TILE_DIM:
                    continue
                steps, eps = _params_for(y0, x0, th, tw)
                tiles.append((y0, x0, th, tw, steps, eps))

        # Pass 2: random-offset tiles for overlap/depth variation.
        n_random = max(6, len(tiles) // 2)
        for _ in range(n_random):
            ts_r = _random.randint(SAFEGUARD_TILE_MIN, SAFEGUARD_TILE_MAX) // 8 * 8
            if img_h < SAFEGUARD_MIN_TILE_DIM or img_w < SAFEGUARD_MIN_TILE_DIM:
                continue
            th = min(ts_r, img_h) // 8 * 8
            tw = min(ts_r, img_w) // 8 * 8
            if th < SAFEGUARD_MIN_TILE_DIM or tw < SAFEGUARD_MIN_TILE_DIM:
                continue
            y0 = _random.randint(0, max(0, img_h - th))
            x0 = _random.randint(0, max(0, img_w - tw))
            # Align start lightly to 8px so slices stay VAE-friendly.
            y0 = (y0 // 8) * 8
            x0 = (x0 // 8) * 8
            steps, eps = _params_for(y0, x0, th, tw)
            tiles.append((y0, x0, th, tw, steps, eps))

        _random.shuffle(tiles)
        return tiles

    @staticmethod
    def _optimize_tile(vae, tile_tensor, steps: int, epsilon: float, device: str,
                       torch, F):
        """Latent encoder attack on one tile → detached delta [1,3,H,W].

        Runs entirely in fp32 (no autocast): fp16 backprop through the VAE
        underflowed/overflowed into NaN gradients, which clamp() propagated
        straight into the output (the black 48KB image).

        Objective: push the perturbed tile's latent AWAY from the clean latent
        z_clean. z_clean is encoded once and detached, so each step only needs
        ONE encode (no decode) — faster, lower VRAM, and what corrupts a
        downstream trainer's view of the image. Maximizing latent divergence is
        the standard, numerically stable adversarial-encoder objective.
        """
        with torch.no_grad():
            z_clean = vae.encode(tile_tensor).latent_dist.mean.detach()

        delta = torch.zeros_like(tile_tensor, requires_grad=True)
        lr = max(epsilon / max(1, steps) * 2.5, 1e-4)
        optimizer = torch.optim.Adam([delta], lr=lr)
        for _ in range(max(1, steps)):
            optimizer.zero_grad(set_to_none=True)
            perturbed = torch.clamp(tile_tensor + delta, -1.0, 1.0)
            z = vae.encode(perturbed).latent_dist.mean
            loss = -F.mse_loss(z, z_clean)        # maximize latent divergence
            loss.backward()
            optimizer.step()
            with torch.no_grad():
                # Scrub any non-finite step result, THEN project into ε-ball.
                delta.copy_(torch.nan_to_num(delta, nan=0.0,
                                             posinf=epsilon, neginf=-epsilon))
                delta.clamp_(-epsilon, epsilon)
            del perturbed, z, loss
            if device == "cuda":
                torch.cuda.empty_cache()
        out = torch.nan_to_num(delta.detach(), nan=0.0,
                               posinf=epsilon, neginf=-epsilon)
        return out.clamp(-epsilon, epsilon)

    @staticmethod
    def _histogram_match(source: Image.Image, reference: Image.Image) -> Image.Image:
        """Match source histogram to reference, per RGB channel."""
        import numpy as np
        src = np.array(source)
        ref = np.array(reference)
        out = src.copy()
        for ch in range(3):
            out[:, :, ch] = SafeguardPerturbator._match_channel(
                src[:, :, ch], ref[:, :, ch])
        return Image.fromarray(out, "RGB")

    @staticmethod
    def _match_channel(src: "np.ndarray", ref: "np.ndarray") -> "np.ndarray":
        import numpy as np
        s_vals, s_inv, s_cnt = np.unique(src, return_inverse=True, return_counts=True)
        r_vals, r_cnt = np.unique(ref, return_counts=True)
        s_cdf = np.cumsum(s_cnt).astype(np.float64) / src.size
        r_cdf = np.cumsum(r_cnt).astype(np.float64) / ref.size
        interp = np.interp(s_cdf, r_cdf, r_vals)
        return interp[s_inv].astype(np.uint8)


# ── Runware API Client ──────────────────────────────────────────────────

class RunwareClient:
    """Single-threaded Runware API client for image generation."""

    def __init__(self, api_key: str, model: str = DEFAULT_RUNWARE_MODEL,
                 log: Callable[[str], None] = print):
        self.api_key = api_key
        self.model = model
        self.api_url = DEFAULT_RUNWARE_API
        self._log = log

    @staticmethod
    def _image_to_data_uri(img: Image.Image) -> str:
        """PIL image → data URI (JPEG q95, RGB) — mirrors mask_common."""
        import base64, io
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="JPEG", quality=95)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:image/jpeg;base64,{b64}"

    def generate(
        self,
        prompt: str,
        negative_prompt: str = "",
        width: int = 512,
        height: int = 512,
        steps: int = 4,
        cfg: float = 7.0,
        seed: Optional[int] = None,
        control_image: Optional[Image.Image] = None,
        control_strength: float = 1.0,
    ) -> Optional[Image.Image]:
        """Runware imageInference (REST, sync).

        Schema per docs.runware.ai (same shape the working mask module uses):
          - "model" is the AIR ID field (NOT "modelId")
          - outputType: URL | base64Data | dataURI (NOT "DATA_URL")
          - the guide image goes in inputs.referenceImages as a data URI
            (FLUX.2 [klein] is a reference-image model, no ControlNet keys)
          - width/height must be multiples of 16 in [128, 2048]
        """
        if seed is None:
            seed = random.randint(0, 2**32 - 1)

        import uuid as _uuid
        payload: Dict = {
            "taskType": "imageInference",
            "taskUUID": str(_uuid.uuid4()),
            "outputType": "dataURI",
            "outputFormat": "PNG",
            "positivePrompt": prompt,
            "height": height,
            "width": width,
            "model": self.model,
            "steps": steps,
            "CFGScale": cfg,
            "seed": seed,
            "numberResults": 1,
            "includeCost": True,
        }

        if negative_prompt:
            payload["negativePrompt"] = negative_prompt

        if control_image is not None:
            try:
                payload["inputs"] = {
                    "referenceImages": [self._image_to_data_uri(control_image)],
                }
            except Exception as e:
                self._log(f"Reference image encode failed: {e}")

        body = json.dumps([payload]).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
        }
        req = urllib.request.Request(
            self.api_url, data=body, headers=headers, method="POST"
        )

        try:
            self._log(f"Runware ({width}×{height}, seed={seed})…")
            with urllib.request.urlopen(req, timeout=180) as resp:
                data = json.loads(resp.read().decode("utf-8"))

            if data.get("errors"):
                err = data["errors"][0]
                msg = err.get("message") or err.get("error") or "unknown error"
                self._log(f"Runware error: {msg}")
                return None
            if not data.get("data"):
                self._log("Runware error: empty response")
                return None

            result = data["data"][0]
            cost = result.get("cost")
            if cost is not None:
                self._log(f"Runware cost: ${cost}")

            # dataURI / base64 responses
            image_b64 = (result.get("imageDataURI")
                         or result.get("imageBase64Data")
                         or result.get("imageData"))
            if image_b64:
                import base64, io
                if "," in image_b64:
                    image_b64 = image_b64.split(",", 1)[1]
                img_bytes = base64.b64decode(image_b64)
                return Image.open(io.BytesIO(img_bytes))

            # URL response fallback
            image_url = result.get("imageURL") or result.get("image")
            if image_url:
                self._log("Downloading result…")
                with urllib.request.urlopen(image_url, timeout=180) as img_resp:
                    import io
                    return Image.open(io.BytesIO(img_resp.read()))

            self._log("Runware: no image in response")
            return None

        except urllib.error.HTTPError as e:
            body_text = ""
            try:
                body_text = e.read().decode("utf-8", errors="replace")
                # surface the API's own error message if parseable
                try:
                    j = json.loads(body_text)
                    errs = j.get("errors") or j.get("error") or []
                    if isinstance(errs, list) and errs:
                        body_text = errs[0].get("message", body_text)
                except Exception:
                    pass
                body_text = body_text[:300]
            except Exception:
                pass
            self._log(f"Runware HTTP {e.code}: {body_text}")
            return None
        except Exception as e:
            self._log(f"Runware failed: {e}")
            return None


# ═══════════════════════════════════════════════════════════════════════════
# GENERATION QUEUE (single-threaded)
# ═══════════════════════════════════════════════════════════════════════════

@dataclass
class GenJob:
    """A single generation job in the queue."""
    stem: str
    file_id: int
    edge_map_data: str
    edge_map_encoding: str
    caption: str
    ccs: float
    cfg: float
    steps: int
    seed: int
    negative_prompt: str
    # Runware-specific
    use_runware: bool = False
    runware_prompt: str = ""
    runware_width: int = 512
    runware_height: int = 512
    # Regen: pass a PIL Image as control image instead of edge map
    regen_control_image: object = None


@dataclass
class SafeguardJob:
    """A safeguard (poisoning) job. Backs up the original, creates a
    VAE-adversarial perturbed copy in its place."""
    stem: str
    source_path: str       # select/<file> — original to back up + poison
    backup_path: str       # select/backup/<file> — original moved here
    quality: int = SAFEGUARD_QUALITY


class GenerationQueue:
    """Single-threaded generation queue.
    One job at a time, no concurrency. Local SD 1.5 or Runware API.
    """

    def __init__(
        self,
        generator: Optional[ImageGenerator],
        cache: GenerationCache,
        regens: RegensCache,
        hesitancy,
        working_dir: str,
        log_fn: Callable[[str], None] = print,
        on_job_done: Optional[Callable[[str, str, str], None]] = None,
        on_job_failed: Optional[Callable[[str, str], None]] = None,
        on_progress: Optional[Callable[[int, int], None]] = None,
        on_gen_status: Optional[Callable[[str], None]] = None,
        on_safeguard_done: Optional[Callable[[str], None]] = None,
    ):
        self._generator = generator
        self._cache = cache
        self._regens = regens
        self._hesitancy = hesitancy
        self._working_dir = working_dir
        self._log = log_fn

        self._runware: Optional[RunwareClient] = None
        self._runware_key: Optional[str] = None

        self.on_job_done = on_job_done
        self.on_job_failed = on_job_failed
        self.on_progress = on_progress
        self.on_gen_status = on_gen_status
        self.on_safeguard_done = on_safeguard_done

        self._lock = threading.Lock()
        self._queue: List[GenJob] = []
        self._safeguard_queue: List[SafeguardJob] = []
        self._stem_queued: Dict[str, int] = {}
        self._processing = False
        self._done_count = 0
        self._total_count = 0
        self._cancelled = False
        self._perturbator: Optional[SafeguardPerturbator] = None

    # ── Runware key management ───────────────────────────────────────────

    def set_runware_key(self, key: str):
        self._runware_key = key
        self._runware = RunwareClient(key, log=self._log)

    def has_runware_key(self) -> bool:
        return bool(self._runware_key)

    def try_load_runware_key(self) -> bool:
        key = read_runware_key(self._working_dir)
        if key:
            self.set_runware_key(key)
            return True
        return False

    # ── Public API ───────────────────────────────────────────────────────

    def can_enqueue(self, stem: str, backend: str = "local") -> bool:
        if backend == "runware":
            existing = self._regens.count_versions(stem)
        else:
            existing = self._cache.count_versions(stem)
        queued = self._stem_queued.get(stem, 0)
        return (existing + queued) < MAX_PER_STEM

    def remaining(self, stem: str, backend: str = "local") -> int:
        if backend == "runware":
            existing = self._regens.count_versions(stem)
        else:
            existing = self._cache.count_versions(stem)
        queued = self._stem_queued.get(stem, 0)
        return max(0, MAX_PER_STEM - existing - queued)

    def stem_queued(self, stem: str) -> int:
        return self._stem_queued.get(stem, 0)

    @property
    def pending_count(self) -> int:
        with self._lock:
            return len(self._queue)

    @property
    def is_processing(self) -> bool:
        return self._processing

    def unload(self):
        """Release both the generation pipeline and the safeguard VAE."""
        if self._generator is not None and self._generator.is_loaded():
            self._generator.unload()
        if self._perturbator is not None:
            self._perturbator.unload()

    def enqueue(
        self,
        stem: str,
        file_id: int,
        edge_map_data: str,
        edge_map_encoding: str,
        caption: str,
        ccs: float,
        cfg: float,
        steps: int,
        seed: int,
        negative_prompt: str,
        use_runware: bool = False,
        runware_prompt: str = "",
        runware_width: int = 512,
        runware_height: int = 512,
        regen_control_image: object = None,
    ) -> bool:
        backend = "runware" if use_runware else "local"
        if not self.can_enqueue(stem, backend):
            self._log(f"Max {MAX_PER_STEM} reached for {stem}")
            return False

        job = GenJob(
            stem=stem, file_id=file_id,
            edge_map_data=edge_map_data, edge_map_encoding=edge_map_encoding,
            caption=caption, ccs=ccs, cfg=cfg, steps=steps,
            seed=seed, negative_prompt=negative_prompt,
            use_runware=use_runware, runware_prompt=runware_prompt,
            runware_width=runware_width, runware_height=runware_height,
            regen_control_image=regen_control_image,
        )

        with self._lock:
            self._queue.append(job)
            self._stem_queued[stem] = self._stem_queued.get(stem, 0) + 1
            self._total_count += 1

        self._log(
            f"Queued {stem} ({'Runware' if use_runware else 'local'}, "
            f"seed={seed})")
        self._start_worker()
        return True

    def cancel_all(self):
        with self._lock:
            self._queue.clear()
            self._safeguard_queue.clear()
            self._stem_queued.clear()
            self._cancelled = True

    def enqueue_safeguard(self, stem: str, source_path: str, backup_path: str,
                          quality: int = SAFEGUARD_QUALITY) -> bool:
        """Queue a safeguard (poisoning) job. Single-threaded with generation
        so the GPU is never shared."""
        job = SafeguardJob(stem=stem, source_path=source_path,
                           backup_path=backup_path, quality=quality)
        with self._lock:
            self._safeguard_queue.append(job)
            self._total_count += 1
        self._log(f"Safeguard queued: {stem}")
        self._start_worker()
        return True

    def has_safeguard_pending(self) -> bool:
        with self._lock:
            return bool(self._safeguard_queue)

    # ── Worker ───────────────────────────────────────────────────────────

    def _start_worker(self):
        with self._lock:
            if self._processing:
                return
            self._processing = True
            self._cancelled = False
        threading.Thread(target=self._worker, daemon=True).start()

    def _worker(self):
        while True:
            with self._lock:
                if self._cancelled or (not self._queue and not self._safeguard_queue):
                    self._processing = False
                    break
                if self._safeguard_queue:
                    sg_job = self._safeguard_queue.pop(0)
                    job = None
                else:
                    job = self._queue.pop(0)
                    sg_job = None
            try:
                if sg_job is not None:
                    self._process_safeguard(sg_job)
                elif job.use_runware:
                    self._process_runware(job)
                else:
                    self._process_local(job)
            except Exception as e:
                if sg_job is not None:
                    self._fail_safeguard(sg_job, str(e))
                else:
                    self._fail_job(job, str(e))
        with self._lock:
            if not self._queue and not self._safeguard_queue:
                self._done_count = 0
                self._total_count = 0

    def _process_local(self, job: GenJob):
        if not self._generator:
            self._fail_job(job, "No local generator")
            return

        if not self._generator.is_loaded():
            if self.on_gen_status:
                self.on_gen_status("Loading models…")
            self._log("Loading models (first use)…")
            if not self._generator.load():
                self._fail_job(job, "Generator load failed (see log above)")
                return

        edge_img = decode_edge_map(job.edge_map_data, job.edge_map_encoding)
        if edge_img is None:
            self._fail_job(job, "Edge map decode failed")
            return

        prompt = (self._hesitancy.clean_caption(job.caption)
                  if self._hesitancy else job.caption)

        self._log(f"Generating {job.stem} seed={job.seed}…")
        result = self._generator.generate(
            prompt=prompt, negative_prompt=job.negative_prompt,
            edge_image=edge_img, ccs=job.ccs, cfg=job.cfg,
            steps=job.steps, seed=job.seed,
        )

        if result is None:
            self._fail_job(job, "Generation returned None")
            return

        out = self._cache.save_new(job.stem, result)
        self._finish_job(job, out, "local")

    def _process_runware(self, job: GenJob):
        if not self._runware:
            self._fail_job(job, "No Runware API key set")
            return

        prompt = job.runware_prompt or (
            self._hesitancy.clean_caption(job.caption)
            if self._hesitancy else job.caption
        )

        self._log(f"Runware: {job.stem} seed={job.seed}…")

        control_img = job.regen_control_image
        if control_img is None and job.edge_map_data:
            control_img = decode_edge_map(job.edge_map_data, job.edge_map_encoding)

        result = self._runware.generate(
            prompt=prompt, negative_prompt=job.negative_prompt,
            width=job.runware_width, height=job.runware_height,
            steps=job.steps, cfg=job.cfg, seed=job.seed,
            control_image=control_img, control_strength=job.ccs,
        )

        if result is None:
            self._fail_job(job, "Runware returned no image")
            return

        out = self._regens.save_new(job.stem, result)
        self._finish_job(job, out, "runware")

    def _process_safeguard(self, job: "SafeguardJob"):
        """Back up the original, then write the VAE-perturbed copy in place."""
        import os as _os
        import shutil as _sh

        if not check_generation_available():
            self._fail_safeguard(job, "torch/diffusers not installed")
            return

        if not _os.path.isfile(job.source_path):
            self._fail_safeguard(job, f"Source not found: {job.source_path}")
            return

        # Lazy-create the perturbator. It owns a STANDALONE fp32 VAE and does
        # NOT pull in the ControlNet/UNet/LoRA generation pipeline.
        if self._perturbator is None:
            if self.on_gen_status:
                self.on_gen_status("Loading VAE…")
            self._perturbator = SafeguardPerturbator(self._log)

        try:
            img = Image.open(job.source_path).convert("RGB")
        except Exception as e:
            self._fail_safeguard(job, f"Cannot open source: {e}")
            return

        self._log(f"Safeguard: poisoning {job.stem}…")
        poisoned = self._perturbator.poison(img)
        if poisoned is None:
            self._fail_safeguard(job, "Perturbation returned None")
            return

        # Ensure backup dir exists, move original, write poisoned copy in place
        backup_dir = _os.path.dirname(job.backup_path)
        _os.makedirs(backup_dir, exist_ok=True)
        if _os.path.exists(job.backup_path):
            # Backup already exists — don't overwrite the pristine original
            self._log(f"  backup exists, keeping first: {job.backup_path}")
        else:
            _sh.move(job.source_path, job.backup_path)
            self._log(f"  backed up -> select/backup/{_os.path.basename(job.backup_path)}")

        ext = _os.path.splitext(job.source_path)[1].lower()
        if ext == ".png":
            poisoned.save(job.source_path, "PNG")
        else:
            poisoned.save(job.source_path, "JPEG", quality=job.quality)
        self._log(f"  done poisoned -> select/{_os.path.basename(job.source_path)}")

        with self._lock:
            self._done_count += 1
        if self.on_progress:
            self.on_progress(self._done_count, self._total_count)
        if self.on_safeguard_done:
            self.on_safeguard_done(job.stem)

    def _fail_safeguard(self, job: "SafeguardJob", error: str):
        with self._lock:
            self._done_count += 1
        self._log(f"Safeguard failed {job.stem}: {error}")
        if self.on_job_failed:
            self.on_job_failed(job.stem, error)
        if self.on_progress:
            self.on_progress(self._done_count, self._total_count)

    def _finish_job(self, job: GenJob, out: str, backend: str):
        with self._lock:
            self._stem_queued[job.stem] = max(
                0, self._stem_queued.get(job.stem, 0) - 1)
            self._done_count += 1
        self._log(f"✓ {os.path.basename(out)}")
        if self.on_job_done:
            self.on_job_done(job.stem, out, backend)
        if self.on_progress:
            self.on_progress(self._done_count, self._total_count)

    def _fail_job(self, job: GenJob, error: str):
        with self._lock:
            self._stem_queued[job.stem] = max(
                0, self._stem_queued.get(job.stem, 0) - 1)
            self._done_count += 1
        self._log(f"✗ {job.stem}: {error}")
        if self.on_job_failed:
            self.on_job_failed(job.stem, error)
        if self.on_progress:
            self.on_progress(self._done_count, self._total_count)
