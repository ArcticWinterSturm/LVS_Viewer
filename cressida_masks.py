#!/usr/bin/env python3
"""
cressida_masks.py — Mask File Discovery & Multi-Image Support
AGPL v3 · ArcticWinter

Discovers related mask files, edit outputs, generated images, etc.
for multi-image display in the viewer strip.
"""

from __future__ import annotations

import os
import re
import glob
from typing import Dict, List, Optional, Tuple
from dataclasses import dataclass, field


@dataclass
class RelatedImage:
    """A related image file discovered for a stem."""
    path: str = ""
    label: str = ""
    category: str = ""   # mask, edited, output, generated, api, hed, lightning, edge, prompt
    sort_key: int = 0
    mask_index: int = 0
    is_edited: bool = False
    mtime: float = 0.0   # file modification time (generation order)

    @property
    def exists(self) -> bool:
        return os.path.isfile(self.path)

    @property
    def filename(self) -> str:
        return os.path.basename(self.path)


def discover_related(working_dir: str, stem: str) -> List[RelatedImage]:
    """Discover all related files for a given stem.

    Search order and categories:
      1. masks/       → {stem}_edited_mask{N}.png, {stem}_mask{N}.png
      2. masks/prompts/ → {stem}_mask{N}.txt
      3. edits/output/  → {stem}_edited.jpg
      4. edits/recipes/  → {stem}.pp3
      5. editing/raws/   → {stem}.xmp, {stem}_backup.bak
      6. generated/      → {stem}_gen{N}.jpg
      7. lightning/       → {stem}_gen{N}.jpg, {stem}_gem{N}.jpg
      8. hed/             → {stem}_hed.png
    """
    results: List[RelatedImage] = []
    seen_paths: set = set()

    def _add(path: str, label: str, category: str, sort_key: int,
             mask_index: int = 0, is_edited: bool = False):
        abs_path = os.path.abspath(path)
        if abs_path not in seen_paths and os.path.isfile(abs_path):
            seen_paths.add(abs_path)
            try:
                mtime = os.path.getmtime(abs_path)
            except OSError:
                mtime = 0.0
            results.append(RelatedImage(
                path=abs_path, label=label, category=category,
                sort_key=sort_key, mask_index=mask_index, is_edited=is_edited,
                mtime=mtime,
            ))

    # ── 1. Masks ─────────────────────────────────────────────────────────
    masks_dir = os.path.join(working_dir, "masks")
    if os.path.isdir(masks_dir):
        # Edited masks: {stem}_edited_mask{N}.png
        for f in sorted(os.listdir(masks_dir)):
            full = os.path.join(masks_dir, f)
            if not os.path.isfile(full):
                continue
            # Check if this file relates to our stem
            base = os.path.basename(f)
            if not _stem_matches(base, stem):
                continue

            if "_edited_mask" in base:
                m = re.search(r"_mask(\d+)", base)
                idx = int(m.group(1)) if m else 0
                _add(full, f"edited_mask{idx}", "mask", 10, idx, True)
            elif "_mask" in base and "_edited" not in base:
                m = re.search(r"_mask(\d+)", base)
                idx = int(m.group(1)) if m else 0
                _add(full, f"mask{idx}", "mask", 11, idx, False)

    # ── 2. Mask Prompts ──────────────────────────────────────────────────
    prompts_dir = os.path.join(masks_dir, "prompts")
    if os.path.isdir(prompts_dir):
        for f in sorted(os.listdir(prompts_dir)):
            full = os.path.join(prompts_dir, f)
            base = os.path.basename(f)
            if not _stem_matches(base, stem):
                continue
            if base.endswith(".txt"):
                _add(full, f"prompt", "prompt", 12)

    # ── 3. Edit Outputs ──────────────────────────────────────────────────
    output_dir = os.path.join(working_dir, "edits", "output")
    if os.path.isdir(output_dir):
        for f in sorted(os.listdir(output_dir)):
            full = os.path.join(output_dir, f)
            base = os.path.basename(f)
            if not _stem_matches(base, stem):
                continue
            if base.lower().endswith((".jpg", ".jpeg", ".png", ".tif", ".tiff")):
                _add(full, "edited output", "output", 20, is_edited=True)

    # ── 4. PP3 Recipes ──────────────────────────────────────────────────
    recipes_dir = os.path.join(working_dir, "edits", "recipes")
    if os.path.isdir(recipes_dir):
        pp3 = os.path.join(recipes_dir, f"{stem}.pp3")
        if os.path.isfile(pp3):
            _add(pp3, "recipe (.pp3)", "recipe", 30)

    # ── 5. XMP / BAK Sidecars ───────────────────────────────────────────
    raws_dir = os.path.join(working_dir, "editing", "raws")
    for subdir in [working_dir, raws_dir]:
        if not os.path.isdir(subdir):
            continue
        for ext in [".xmp"]:
            p = os.path.join(subdir, f"{stem}{ext}")
            if os.path.isfile(p):
                _add(p, "sidecar (.xmp)", "xmp", 40)
        for suffix in ["_backup.bak", ".bak"]:
            p = os.path.join(subdir, f"{stem}{suffix}")
            if os.path.isfile(p):
                _add(p, "backup (.bak)", "bak", 41)

    # ── 6. Generated (old location) ─────────────────────────────────────
    gen_dir = os.path.join(working_dir, "generated")
    if os.path.isdir(gen_dir):
        for prefix in ["gen", "gem"]:
            pattern = os.path.join(gen_dir, f"{stem}_{prefix}*.jpg")
            for f in sorted(glob.glob(pattern)):
                base = os.path.basename(f)
                m = re.search(rf"_{prefix}(\d+)\.jpg", base)
                ver = int(m.group(1)) if m else 0
                label = f"local v{ver}" if prefix == "gen" else f"api v{ver}"
                cat = "generated" if prefix == "gen" else "api"
                _add(f, label, cat, 50 + ver)

    # ── 7. Diffusion (local SD 1.5 output) ──────────────────────────────
    diffusion_dir = os.path.join(working_dir, "diffusion")
    if os.path.isdir(diffusion_dir):
        pattern = os.path.join(diffusion_dir, f"{stem}_gen*.jpg")
        for f in sorted(glob.glob(pattern)):
            base = os.path.basename(f)
            m = re.search(r"_gen(\d+)\.jpg", base)
            ver = int(m.group(1)) if m else 0
            _add(f, f"diffusion v{ver}", "lightning", 60 + ver)

    # ── 8. Regens (Runware output) ──────────────────────────────────────
    regens_dir = os.path.join(working_dir, "regens")
    if os.path.isdir(regens_dir):
        pattern = os.path.join(regens_dir, f"{stem}_regen*.png")
        for f in sorted(glob.glob(pattern)):
            base = os.path.basename(f)
            m = re.search(r"_regen(\d+)\.png", base)
            ver = int(m.group(1)) if m else 0
            _add(f, f"regen v{ver}", "api", 65 + ver)

    # ── 9. Lightning (legacy) ───────────────────────────────────────────
    lightning_dir = os.path.join(working_dir, "lightning")
    if os.path.isdir(lightning_dir):
        for prefix in ["gen", "gem"]:
            pattern = os.path.join(lightning_dir, f"{stem}_{prefix}*.jpg")
            for f in sorted(glob.glob(pattern)):
                base = os.path.basename(f)
                m = re.search(rf"_{prefix}(\d+)\.jpg", base)
                ver = int(m.group(1)) if m else 0
                label = f"⚡ v{ver}" if prefix == "gen" else f"⚡ api v{ver}"
                cat = "lightning" if prefix == "gen" else "api"
                _add(f, label, cat, 60 + ver)

    # ── 8. HED ──────────────────────────────────────────────────────────
    hed_dir = os.path.join(working_dir, "hed")
    if os.path.isdir(hed_dir):
        hed_file = os.path.join(hed_dir, f"{stem}_hed.png")
        if os.path.isfile(hed_file):
            _add(hed_file, "HED edge", "hed", 70)

    # Sort: non-generation items by category then index; generation
    # thumbnails (local gens + API regens) strictly by file timestamp —
    # i.e. the order they were generated, so the strip can read
    # v4 gen, v1 gen, v5 gen, v2 regen if that's the actual history.
    GEN_CATS = {"generated", "api", "lightning"}
    fixed = [r for r in results if r.category not in GEN_CATS]
    gens = [r for r in results if r.category in GEN_CATS]
    fixed.sort(key=lambda r: (r.sort_key, r.mask_index))
    gens.sort(key=lambda r: r.mtime)
    return fixed + gens


def _stem_matches(filename: str, stem: str) -> bool:
    """Check if a filename relates to the given stem.

    Matches patterns like:
      DSC03830_edited_mask4.png → stem DSC03830 ✓
      DSC03830_mask4.png → stem DSC03830 ✓
      DSC03830_edited.jpg → stem DSC03830 ✓
      DSC03814_edited.jpg → stem DSC03830 ✗
    """
    base = os.path.splitext(filename)[0]
    # Exact match
    if base == stem:
        return True
    # Prefix match (stem followed by _)
    if base.startswith(stem + "_"):
        return True
    return False


def get_display_label(path: str, stem: str) -> str:
    """Extract a display label from a path, stripping the stem prefix.

    This is the 'stripped of stem name' test:
      DSC03830_edited_mask4.png → "edited_mask4"
      DSC03830_mask4.png → "mask4"
      DSC03830_edited.jpg → "edited"
      DSC03830.pp3 → "recipe"
    """
    base = os.path.splitext(os.path.basename(path))[0]
    if base == stem:
        return os.path.splitext(os.path.basename(path))[1].lstrip(".")
    if base.startswith(stem + "_"):
        return base[len(stem) + 1:]
    return base
