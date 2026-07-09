#!/usr/bin/env python3
# -----------------------------------------------------------------------------
#  LVS Viewer (Locusta 2.0.0) — Hesitancy Parser  (caption clean + score nudges)
#  Embedded from LVS Selection Assist v1.0.6
#  License:    AGPL-3.0-or-later
#  Developer:  ArcticWinter
# -----------------------------------------------------------------------------

from __future__ import annotations

import os
import re
import threading
from typing import Dict, List, Optional, Tuple, Any

__version__ = "1.0.6"
HESITANCY_FILENAME = "hesitancy.txt"

# ═══════════════════════════════════════════════════════════════════════════
# §1  PHRASE SCORE TABLE
# ═══════════════════════════════════════════════════════════════════════════

PHRASE_SCORE_RULES: List[Tuple[str, Dict[str, Any]]] = [
    ("background is blurred",   {"deltas": {"score_dof": +0.22}, "display": True}),
    ("blurred background",      {"deltas": {"score_dof": +0.18}, "display": True}),
    ("shallow depth of field",  {"deltas": {"score_dof": +0.20}, "display": True}),
    ("depth of field",          {"deltas": {"score_dof": +0.12}, "display": True}),
    ("out of focus",            {"deltas": {"score_dof": -0.30, "score_overall": -0.25}, "display": True}),
    ("blurry",                  {"deltas": {"score_dof": -0.35, "score_overall": -0.30}, "display": True}),
    ("high quality",            {"deltas": {"score_content": +0.12, "score_overall": +0.08}, "display": True}),
    ("high-resolution",         {"deltas": {"score_content": +0.06, "score_overall": +0.04}, "display": True}),
    ("high resolution",         {"deltas": {"score_content": +0.06, "score_overall": +0.04}, "display": True}),
]
PHRASE_SCORE_RULES.sort(key=lambda kv: len(kv[0]), reverse=True)

# ═══════════════════════════════════════════════════════════════════════════
# §2  CONSERVATIVE CAPTION CLEANER
# ═══════════════════════════════════════════════════════════════════════════

class _Rule:
    __slots__ = ("kind", "src", "dst")
    def __init__(self, kind: str, src: str, dst: str = ""):
        self.kind = kind
        self.src = src
        self.dst = dst


def _strip_inline_comment(line: str) -> str:
    if line.lstrip().startswith("#"):
        return ""
    m = re.search(r"\s#", line)
    if m:
        return line[:m.start()]
    return line


def _parse_hesitancy_text(text: str) -> List[_Rule]:
    rules: List[_Rule] = []
    for raw in text.splitlines():
        line = _strip_inline_comment(raw)
        if not line.strip():
            continue
        if "|" in line:
            left, right = line.split("|", 1)
            left_s, right_s = left.strip(), right.strip()
            if left_s == "" and right_s != "":
                rules.append(_Rule("delete_cap", right_s))
            elif right_s == "":
                rules.append(_Rule("delete", left_s))
            else:
                rules.append(_Rule("replace", left_s, right_s))
        else:
            rules.append(_Rule("delete", line.strip()))
    rules.sort(key=lambda r: len(r.src), reverse=True)
    return rules


def _capitalize_first_alpha(s: str) -> str:
    for i, ch in enumerate(s):
        if ch.isalpha():
            return s[:i] + ch.upper() + s[i + 1:]
    return s


def _apply_rules(caption: str, rules: List[_Rule]) -> str:
    out = caption
    for r in rules:
        if not r.src:
            continue
        pat = re.compile(re.escape(r.src), re.IGNORECASE)
        if r.kind == "replace":
            out = pat.sub(r.dst, out)
        elif r.kind == "delete":
            out = pat.sub("", out)
        elif r.kind == "delete_cap":
            def _del_cap(m):
                return "\x00"
            out = pat.sub(_del_cap, out)
            parts = out.split("\x00")
            rebuilt = parts[0]
            for tail in parts[1:]:
                rebuilt += _capitalize_first_alpha(tail.lstrip())
            out = rebuilt
    out = re.sub(r"\s{2,}", " ", out)
    out = re.sub(r"\s+([,.;:!?])", r"\1", out)
    out = out.strip(" ,;:-")
    out = _capitalize_first_alpha(out)
    return out


# ═══════════════════════════════════════════════════════════════════════════
# §3  PUBLIC FACADE
# ═══════════════════════════════════════════════════════════════════════════

class HesitancyParser:
    def __init__(self, workspace_dir: Optional[str] = None,
                 hesitancy_path: Optional[str] = None):
        self._workspace = workspace_dir
        self._explicit_path = hesitancy_path
        self._rules: Optional[List[_Rule]] = None
        self._rules_loaded = False
        self._lock = threading.Lock()

    def _resolve_path(self) -> Optional[str]:
        if self._explicit_path:
            return self._explicit_path
        env = os.environ.get("LVS_HESITANCY_PATH")
        if env:
            return env
        if self._workspace:
            return os.path.join(self._workspace, HESITANCY_FILENAME)
        return None

    def _ensure_rules(self) -> List[_Rule]:
        if self._rules_loaded:
            return self._rules or []
        with self._lock:
            if self._rules_loaded:
                return self._rules or []
            rules: List[_Rule] = []
            path = self._resolve_path()
            if path and os.path.isfile(path):
                try:
                    with open(path, "r", encoding="utf-8", errors="replace") as f:
                        rules = _parse_hesitancy_text(f.read())
                except Exception:
                    rules = []
            self._rules = rules
            self._rules_loaded = True
            return rules

    @property
    def has_caption_rules(self) -> bool:
        return bool(self._ensure_rules())

    def clean_caption(self, caption: Optional[str]) -> str:
        if not caption:
            return ""
        rules = self._ensure_rules()
        if not rules:
            try:
                out = re.sub(r"\s{2,}", " ", caption).strip()
                return _capitalize_first_alpha(out)
            except Exception:
                return caption
        try:
            return _apply_rules(caption, rules)
        except Exception:
            return caption

    def matched_phrases(self, caption: Optional[str]) -> List[str]:
        if not caption:
            return []
        low = caption.lower()
        found: List[str] = []
        for phrase, _meta in PHRASE_SCORE_RULES:
            if phrase in low:
                if not any(phrase in f for f in found):
                    found.append(phrase)
        return found

    def display_phrases(self, caption: Optional[str]) -> List[str]:
        return [p for p in self.matched_phrases(caption)
                if dict(PHRASE_SCORE_RULES).get(p, {}).get("display")]

    def apply_score_modifiers(
        self, caption: Optional[str],
        scores: Dict[str, Optional[float]],
    ) -> Tuple[Dict[str, Optional[float]], Dict[str, str], List[str]]:
        new_scores = dict(scores)
        arrows: Dict[str, str] = {}
        matched = self.matched_phrases(caption)
        if not matched:
            return new_scores, arrows, matched
        best: Dict[str, float] = {}
        rules = dict(PHRASE_SCORE_RULES)
        for phrase in matched:
            for ch, delta in rules.get(phrase, {}).get("deltas", {}).items():
                if ch not in best or abs(delta) > abs(best[ch]):
                    best[ch] = delta
        for ch, delta in best.items():
            base = new_scores.get(ch)
            if base is None:
                base = 0.5
            val = max(0.0, min(1.0, base + delta))
            new_scores[ch] = val
            arrows[ch] = "up" if delta > 0 else "down"
        return new_scores, arrows, matched
