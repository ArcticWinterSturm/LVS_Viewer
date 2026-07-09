#!/usr/bin/env python3
"""
viewer_xmp.py — XMP and BAK Sidecar Parser for LVS Viewer  (Locusta 2.0.0)
AGPL v3 · ArcticWinter

Parses Adobe XMP sidecars (.xmp) and RawTherapee backup files (.bak/.pp3).
"""

from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET
from typing import Dict, List, Optional, Tuple
from dataclasses import dataclass, field


# ═══════════════════════════════════════════════════════════════════════════
# XMP Parser (Adobe Camera Raw)
# ═══════════════════════════════════════════════════════════════════════════

# Namespace map for Adobe XMP
XMP_NS = {
    "x": "adobe:ns:meta/",
    "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
    "crs": "http://ns.adobe.com/camera-raw-settings/1.0/",
    "xmp": "http://ns.adobe.com/xap/1.0/",
    "photoshop": "http://ns.adobe.com/photoshop/1.0/",
    "dc": "http://purl.org/dc/elements/1.1/",
    "xmpMM": "http://ns.adobe.com/xap/1.0/mm/",
}

# Camera Raw settings we care about (display names → XMP attribute)
CRS_FIELDS = [
    ("Temperature", "crs:Temperature", "White Balance Temp"),
    ("Tint", "crs:Tint", "Tint"),
    ("Exposure", "crs:Exposure2012", "Exposure"),
    ("Contrast", "crs:Contrast2012", "Contrast"),
    ("Highlights", "crs:Highlights2012", "Highlights"),
    ("Shadows", "crs:Shadows2012", "Shadows"),
    ("Whites", "crs:Whites2012", "Whites"),
    ("Blacks", "crs:Blacks2012", "Blacks"),
    ("Texture", "crs:Texture", "Texture"),
    ("Clarity", "crs:Clarity2012", "Clarity"),
    ("Dehaze", "crs:Dehaze", "Dehaze"),
    ("Vibrance", "crs:Vibrance", "Vibrance"),
    ("Saturation", "crs:Saturation", "Saturation"),
    ("Sharpness", "crs:Sharpness", "Sharpness"),
    ("Luminance Smoothing", "crs:LuminanceSmoothing", "Luminance NR"),
    ("Color NR", "crs:ColorNoiseReduction", "Color NR"),
    ("Profile", "crs:CameraProfile", "Camera Profile"),
    ("White Balance", "crs:WhiteBalance", "WB Setting"),
    ("Has Crop", "crs:HasCrop", "Cropped"),
    ("Has Settings", "crs:HasSettings", "Has Settings"),
]

# Build expanded-namespace versions for ElementTree attribute lookups
CRS_NS_URI = "http://ns.adobe.com/camera-raw-settings/1.0/"

# Hue/Sat/Lum adjustments per color channel
CRS_HSL_CHANNELS = ["Red", "Orange", "Yellow", "Green", "Aqua", "Blue", "Purple", "Magenta"]


@dataclass
class XMPData:
    """Parsed Adobe XMP sidecar data."""
    found: bool = False
    path: str = ""
    settings: Dict[str, str] = field(default_factory=dict)
    tone_curve: List[Tuple[int, int]] = field(default_factory=list)
    hue_adjustments: Dict[str, str] = field(default_factory=dict)
    sat_adjustments: Dict[str, str] = field(default_factory=dict)
    lum_adjustments: Dict[str, str] = field(default_factory=dict)
    split_toning: Dict[str, str] = field(default_factory=dict)
    parametric: Dict[str, str] = field(default_factory=dict)
    error: str = ""


def parse_xmp(xmp_path: str) -> XMPData:
    """Parse an Adobe XMP sidecar file."""
    result = XMPData()
    if not os.path.isfile(xmp_path):
        return result
    result.path = xmp_path
    result.found = True

    try:
        tree = ET.parse(xmp_path)
        root = tree.getroot()

        # Find the Description element
        desc = root.find(".//rdf:Description", XMP_NS)
        if desc is None:
            # Try without namespace
            for elem in root.iter():
                if elem.tag.endswith("Description"):
                    desc = elem
                    break

        if desc is None:
            result.error = "No Description found"
            return result

        # ElementTree stores namespaced attributes as {uri}name
        crs_ns = XMP_NS.get("crs", CRS_NS_URI)
        crs_prefix = f"{{{crs_ns}}}"

        # Build a flat dict of all attributes on the Description element
        # (handles both namespaced and plain forms)
        all_attrs = dict(desc.attrib)

        def _get_attr(attr_short: str) -> Optional[str]:
            """Try multiple forms of the attribute name."""
            # Direct (some parsers keep 'crs:Temperature')
            if attr_short in all_attrs:
                return all_attrs[attr_short]
            # ET expanded namespace form
            ns_expanded = attr_short.replace("crs:", crs_prefix)
            if ns_expanded in all_attrs:
                return all_attrs[ns_expanded]
            # Try other known namespace URIs
            for prefix, uri in XMP_NS.items():
                expanded = attr_short.replace(f"{prefix}:", f"{{{uri}}}")
                if expanded in all_attrs:
                    return all_attrs[expanded]
            return None

        # Extract CRS fields
        for _key, attr, label in CRS_FIELDS:
            val = _get_attr(attr)
            if val is not None:
                result.settings[label] = val

        # Hue/Sat/Lum adjustments
        for channel in CRS_HSL_CHANNELS:
            for prefix, target in [
                ("HueAdjustment", result.hue_adjustments),
                ("SaturationAdjustment", result.sat_adjustments),
                ("LuminanceAdjustment", result.lum_adjustments),
            ]:
                attr = f"crs:{prefix}{channel}"
                val = _get_attr(attr)
                if val is not None:
                    target[channel] = val

        # Split toning
        for attr_name in ["SplitToningShadowHue", "SplitToningShadowSaturation",
                          "SplitToningHighlightHue", "SplitToningHighlightSaturation",
                          "SplitToningBalance"]:
            val = _get_attr(f"crs:{attr_name}")
            if val is not None:
                label = attr_name.replace("SplitToning", "")
                result.split_toning[label] = val

        # Parametric tone
        for attr_name in ["ParametricShadows", "ParametricDarks",
                          "ParametricLights", "ParametricHighlights",
                          "ParametricShadowSplit", "ParametricMidtoneSplit",
                          "ParametricHighlightSplit"]:
            val = _get_attr(f"crs:{attr_name}")
            if val is not None:
                label = attr_name.replace("Parametric", "")
                result.parametric[label] = val

        # Tone curve (from Seq elements)
        for tc_name in ["ToneCurvePV2012", "ToneCurvePV2012Red",
                        "ToneCurvePV2012Green", "ToneCurvePV2012Blue"]:
            seq = desc.find(f".//crs:{tc_name}/rdf:Seq", XMP_NS)
            if seq is not None:
                points = []
                for li in seq.findall("rdf:li", XMP_NS):
                    text = li.text or ""
                    parts = text.strip().split(",")
                    if len(parts) >= 2:
                        try:
                            points.append((int(parts[0].strip()), int(parts[1].strip())))
                        except ValueError:
                            pass
                if points:
                    result.tone_curve = points
                    break  # Use the first found curve

    except Exception as e:
        result.error = str(e)

    return result


# ═══════════════════════════════════════════════════════════════════════════
# PP3 / BAK Parser (RawTherapee INI-style)
# ═══════════════════════════════════════════════════════════════════════════

@dataclass
class PP3Section:
    """One INI section from a PP3/BAK file."""
    name: str = ""
    params: Dict[str, str] = field(default_factory=dict)


@dataclass
class PP3Data:
    """Parsed RawTherapee PP3/BAK data."""
    found: bool = False
    path: str = ""
    sections: List[PP3Section] = field(default_factory=list)
    header_comment: str = ""
    error: str = ""

    def get(self, section: str, key: str, default: str = "") -> str:
        for s in self.sections:
            if s.name == section:
                return s.params.get(key, default)
        return default

    def non_default_sections(self) -> List[PP3Section]:
        """Return sections that have at least one non-default value."""
        interesting = []
        for s in self.sections:
            has_active = False
            for k, v in s.params.items():
                if k == "Enabled" and v.lower() == "true":
                    has_active = True
                    break
                # Non-zero / non-default values
                if v not in ("0", "0.0", "0.0000", "false", "", "0;", "1",
                             "1.0", "1.0000", "0.5", "0.500000"):
                    has_active = True
                    break
            if has_active:
                interesting.append(s)
        return interesting


def parse_pp3(path: str) -> PP3Data:
    """Parse a RawTherapee PP3 or BAK file (INI-style)."""
    result = PP3Data()
    if not os.path.isfile(path):
        return result
    result.path = path
    result.found = True

    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            content = f.read()

        lines = content.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        current_section: Optional[PP3Section] = None
        header_lines: List[str] = []

        for line in lines:
            stripped = line.strip()
            if not stripped:
                continue

            # Section header
            if stripped.startswith("[") and stripped.endswith("]"):
                if current_section:
                    result.sections.append(current_section)
                section_name = stripped[1:-1].strip()
                current_section = PP3Section(name=section_name)
                continue

            # Comment line (before first section = header)
            if stripped.startswith("#") or stripped.startswith(";"):
                if current_section is None:
                    header_lines.append(stripped)
                continue

            # Key=Value
            if "=" in stripped and current_section is not None:
                key, _, value = stripped.partition("=")
                current_section.params[key.strip()] = value.strip()

        if current_section:
            result.sections.append(current_section)

        result.header_comment = "\n".join(header_lines)

    except Exception as e:
        result.error = str(e)

    return result


# ═══════════════════════════════════════════════════════════════════════════
# Sidecar Discovery
# ═══════════════════════════════════════════════════════════════════════════

def find_sidecars(working_dir: str, stem: str) -> Dict[str, str]:
    """Find all sidecar files for a given stem.

    Returns a dict of {type: absolute_path}.
    Types: xmp, bak, pp3
    """
    results: Dict[str, str] = {}
    search_dirs = [
        working_dir,
        os.path.join(working_dir, "editing", "raws"),
        os.path.join(working_dir, "edits", "recipes"),
    ]

    extensions = {
        ".xmp": "xmp",
        ".bak": "bak",
        ".pp3": "pp3",
    }

    for search_dir in search_dirs:
        if not os.path.isdir(search_dir):
            continue
        for ext, label in extensions.items():
            candidate = os.path.join(search_dir, f"{stem}{ext}")
            if os.path.isfile(candidate) and label not in results:
                results[label] = candidate
            # Also check _backup.bak pattern
            if ext == ".bak":
                candidate2 = os.path.join(search_dir, f"{stem}_backup{ext}")
                if os.path.isfile(candidate2) and label not in results:
                    results[label] = candidate2

    return results
