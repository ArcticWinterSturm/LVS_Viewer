#!/usr/bin/env python3
"""
cressida_generation.py — SD 1.5 Diffusion + Runware API Generation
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
from cressida_hed import decode_edge_map

# ── Constants ───────────────────────────────────────────────────────────

CLIP_MAX_WORDS = 77
DIFFUSION_DIR = "diffusion"
REGENS_DIR = "regens"
MAX_PER_STEM = 10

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

            try:
                self.pipe.enable_xformers_memory_efficient_attention()
            except Exception:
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

        self._lock = threading.Lock()
        self._queue: List[GenJob] = []
        self._stem_queued: Dict[str, int] = {}
        self._processing = False
        self._done_count = 0
        self._total_count = 0
        self._cancelled = False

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
            self._stem_queued.clear()
            self._cancelled = True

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
                if self._cancelled or not self._queue:
                    self._processing = False
                    break
                job = self._queue.pop(0)
            try:
                if job.use_runware:
                    self._process_runware(job)
                else:
                    self._process_local(job)
            except Exception as e:
                self._fail_job(job, str(e))
        with self._lock:
            if not self._queue:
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
