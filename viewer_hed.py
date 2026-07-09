#!/usr/bin/env python3
"""
viewer_hed.py — HED Edge Map Decode + Save to /hed  (Locusta 2.0.0)
AGPL v3 · ArcticWinter
"""

from __future__ import annotations

import base64
import io
import os
from typing import Optional

from PIL import Image


def decode_edge_map(data: str, encoding: str = "hex") -> Optional[Image.Image]:
    """Decode edge map from hex or base64 string."""
    if not data:
        return None

    raw_bytes = None

    # Try primary encoding
    if encoding == "base64":
        try:
            raw_bytes = base64.b64decode(data)
        except Exception:
            pass
    else:
        try:
            raw_bytes = bytes.fromhex(data)
        except Exception:
            pass

    # Fallback to other encoding
    if raw_bytes is None:
        if encoding == "base64":
            try:
                raw_bytes = bytes.fromhex(data)
            except Exception:
                pass
        else:
            try:
                raw_bytes = base64.b64decode(data)
            except Exception:
                pass

    if raw_bytes is None:
        return None

    try:
        return Image.open(io.BytesIO(raw_bytes)).convert("RGB")
    except Exception:
        return None


def save_hed_to_file(
    edge_map_data: str,
    encoding: str,
    working_dir: str,
    stem: str,
) -> Optional[str]:
    """Decode edge map and save as PNG to <working_dir>/hed/<stem>_hed.png.

    Returns the output path on success, None on failure.
    """
    img = decode_edge_map(edge_map_data, encoding)
    if img is None:
        return None

    hed_dir = os.path.join(working_dir, "hed")
    os.makedirs(hed_dir, exist_ok=True)

    out_path = os.path.join(hed_dir, f"{stem}_hed.png")
    try:
        img.save(out_path, "PNG")
        return out_path
    except Exception:
        return None
