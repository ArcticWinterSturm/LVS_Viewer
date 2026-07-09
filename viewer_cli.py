#!/usr/bin/env python3
"""
viewer_cli.py — LVS Viewer headless backend + CLI entry  ·  Locusta 2.0.0
AGPL v3 · ArcticWinter

Pure backend: no Qt is imported here. This is the command-line counterpart to
viewer_gui.py and exposes parity for everything the backend can do EXCEPT the
Runware API regeneration, which is intentionally GUI-only.

Commands:
  stats                       show ingest.db / edit.db counts
  list  [--limit N]           list files (stem · caption)
  info  <stem>                file detail: scores, caption, edge-map presence
  hed   <stem>                decode + save hed/<stem>_hed.png
  generate <stem> [opts]      local SD1.5 + ControlNet → diffusion/<stem>_genNNN.jpg
  safeguard <stem...>         VAE-adversarial poison of select/<stem>.jpg
                              (original moved to select/backup/, poison written in place)

Working directory (--dir) defaults to the current directory.
"""

from __future__ import annotations

import os
import sys
import argparse
from pathlib import Path
from typing import Optional


# ── Runtime environment (rolled in from the old cressida.py launcher) ─────

def script_dir() -> Path:
    return Path(__file__).resolve().parent


def configure_offline_env(app_dir: Path) -> None:
    """Pin HF/Diffusers to the local offline cache; never phone home.

    Shared by both entry points (viewer_gui.py imports this).
    """
    cache = app_dir / ".hf-cache"
    os.environ.setdefault("HF_HOME", str(cache))
    os.environ.setdefault("HF_HUB_CACHE", str(cache / "hub"))
    os.environ.setdefault("DIFFUSERS_CACHE", str(cache / "diffusers"))
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
    os.environ.setdefault("DIFFUSERS_OFFLINE", "1")
    os.environ.setdefault(
        "PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True,max_split_size_mb:128")
    if str(app_dir) not in sys.path:
        sys.path.insert(0, str(app_dir))


def _log(msg: str) -> None:
    print(msg, flush=True)


# ── Backend helpers ───────────────────────────────────────────────────────

def _open_db(working_dir: str):
    from viewer_db import ViewerDB
    return ViewerDB(working_dir)


def _find_file(db, stem: str):
    """Return the FileRow whose stem matches, else None."""
    for row in db.get_file_list():
        if row.stem == stem:
            return row
    return None


def _jpeg_path_for(working_dir: str, stem: str) -> Optional[str]:
    sel = os.path.join(working_dir, "select")
    for ext in (".jpg", ".jpeg", ".JPG", ".JPEG"):
        p = os.path.join(sel, stem + ext)
        if os.path.isfile(p):
            return p
    return None


# ── Commands ──────────────────────────────────────────────────────────────

def cmd_stats(args) -> int:
    db = _open_db(args.dir)
    stats = db.get_stats()
    db.close()
    if not stats:
        _log("No ingest.db/edit.db found or empty.")
        return 1
    for k, v in stats.items():
        _log(f"  {k:24} {v}")
    return 0


def cmd_list(args) -> int:
    db = _open_db(args.dir)
    rows = db.get_file_list()
    db.close()
    if not rows:
        _log("No files.")
        return 1
    shown = rows[: args.limit] if args.limit else rows
    for r in shown:
        cap = (r.caption or "").replace("\n", " ")
        if len(cap) > 70:
            cap = cap[:67] + "…"
        _log(f"  [{r.file_id:5}] {r.stem:28} {cap}")
    _log(f"\n  {len(shown)}/{len(rows)} file(s)")
    return 0


def cmd_info(args) -> int:
    db = _open_db(args.dir)
    row = _find_file(db, args.stem)
    if row is None:
        db.close()
        _log(f"Not found: {args.stem}")
        return 1
    full = db.get_file_details(row.file_id) or row
    db.close()
    _log(f"  stem        {full.stem}")
    _log(f"  file_name   {full.file_name}")
    _log(f"  camera      {full.camera_make} {full.camera_model}".rstrip())
    _log(f"  capture     {full.capture_time}")
    _log(f"  caption     {(full.caption or '').strip()}")
    _log(f"  edge_map    {'present' if full.edge_map_data else 'none'}"
         f" ({full.edge_map_encoding})")
    if full.score_overall is not None:
        _log(f"  score       {full.score_overall:.2f}")
    for ch, val in (full.scores or {}).items():
        if val is not None:
            _log(f"    {ch:14} {val:.2f}")
    return 0


def cmd_hed(args) -> int:
    from viewer_hed import save_hed_to_file
    db = _open_db(args.dir)
    row = _find_file(db, args.stem)
    if row is None:
        db.close()
        _log(f"Not found: {args.stem}")
        return 1
    full = db.get_file_details(row.file_id) or row
    db.close()
    if not full.edge_map_data:
        _log(f"No edge map for {args.stem}")
        return 1
    out = save_hed_to_file(full.edge_map_data, full.edge_map_encoding,
                           args.dir, full.stem)
    if not out:
        _log("HED decode/save failed")
        return 1
    _log(f"Saved {out}")
    return 0


def cmd_generate(args) -> int:
    from viewer_generation import (
        ImageGenerator, GenerationCache, decode_edge_map,
        DEFAULT_CCS, DEFAULT_CFG, DEFAULT_STEPS, DEFAULT_SEED,
        DEFAULT_NEGATIVE_PROMPT, check_generation_available,
    )
    if not check_generation_available():
        _log("torch/diffusers not installed — cannot generate")
        return 2

    db = _open_db(args.dir)
    row = _find_file(db, args.stem)
    if row is None:
        db.close()
        _log(f"Not found: {args.stem}")
        return 1
    full = db.get_file_details(row.file_id) or row
    db.close()

    edge = decode_edge_map(full.edge_map_data, full.edge_map_encoding)
    if edge is None:
        _log(f"No usable edge map for {args.stem}")
        return 1

    gen = ImageGenerator(log=_log)
    if not gen.load():
        _log("Generator load failed")
        return 2

    prompt = (full.caption or "").strip()
    img = gen.generate(
        prompt=prompt,
        negative_prompt=DEFAULT_NEGATIVE_PROMPT,
        edge_image=edge,
        ccs=args.ccs, cfg=args.cfg, steps=args.steps, seed=args.seed,
    )
    if img is None:
        gen.unload()
        _log("Generation returned nothing")
        return 1

    cache = GenerationCache(args.dir)
    out = cache.save_new(full.stem, img)
    gen.unload()
    _log(f"Saved {out}")
    return 0


def cmd_safeguard(args) -> int:
    import shutil
    from viewer_generation import (
        SafeguardPerturbator, check_generation_available, SAFEGUARD_QUALITY,
    )
    from PIL import Image

    if not check_generation_available():
        _log("torch/diffusers not installed — cannot safeguard")
        return 2

    backup_dir = os.path.join(args.dir, "select", "backup")
    os.makedirs(backup_dir, exist_ok=True)
    perturbator = SafeguardPerturbator(log=_log)

    failures = 0
    done = 0
    for stem in args.stems:
        source = _jpeg_path_for(args.dir, stem)
        if not source:
            _log(f"  skip {stem}: no select/{stem}.jpg")
            failures += 1
            continue
        fname = os.path.basename(source)
        backup = os.path.join(backup_dir, fname)
        if os.path.isfile(backup):
            _log(f"  skip {stem}: already safeguarded (backup exists)")
            continue
        try:
            img = Image.open(source).convert("RGB")
        except Exception as e:
            _log(f"  skip {stem}: cannot open ({e})")
            failures += 1
            continue
        _log(f"Safeguard: poisoning {stem}…")
        poisoned = perturbator.poison(img)
        if poisoned is None:
            _log(f"  fail {stem}: perturbation returned None")
            failures += 1
            continue
        shutil.move(source, backup)
        ext = os.path.splitext(source)[1].lower()
        if ext == ".png":
            poisoned.save(source, "PNG")
        else:
            poisoned.save(source, "JPEG", quality=SAFEGUARD_QUALITY)
        _log(f"  done {stem} -> select/{fname} (original in select/backup/)")
        done += 1

    perturbator.unload()
    _log(f"\nSafeguarded {done}, {failures} skipped/failed")
    return 0 if failures == 0 else 1


# ── Entry ──────────────────────────────────────────────────────────────────

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="viewer_cli",
        description="LVS Viewer (Locusta 2.0.0) headless backend.",
    )
    p.add_argument("--dir", default=os.getcwd(),
                   help="working directory with ingest.db/edit.db (default: cwd)")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("stats", help="show database counts").set_defaults(func=cmd_stats)

    pl = sub.add_parser("list", help="list files")
    pl.add_argument("--limit", type=int, default=0, help="max rows (0 = all)")
    pl.set_defaults(func=cmd_list)

    pi = sub.add_parser("info", help="file detail")
    pi.add_argument("stem")
    pi.set_defaults(func=cmd_info)

    ph = sub.add_parser("hed", help="save hed/<stem>_hed.png")
    ph.add_argument("stem")
    ph.set_defaults(func=cmd_hed)

    pg = sub.add_parser("generate", help="local SD1.5 generation")
    pg.add_argument("stem")
    pg.add_argument("--ccs", type=float, default=1.0)
    pg.add_argument("--cfg", type=float, default=1.5)
    pg.add_argument("--steps", type=int, default=4)
    pg.add_argument("--seed", type=int, default=42)
    pg.set_defaults(func=cmd_generate)

    ps = sub.add_parser("safeguard", help="VAE-adversarial poison select JPEGs")
    ps.add_argument("stems", nargs="+", help="one or more file stems")
    ps.set_defaults(func=cmd_safeguard)

    return p


def main(argv: Optional[list] = None) -> int:
    configure_offline_env(script_dir())
    parser = build_parser()
    args = parser.parse_args(argv)
    args.dir = str(Path(args.dir).resolve())
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
