#!/usr/bin/env python3
"""
viewer_db.py — Dual-Database Reader for LVS Viewer  (Locusta 2.0.0)
AGPL v3 · ArcticWinter

Reads both ingest.db and edit.db from the working directory.
Thread-safe, read-only, schema-adaptive.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from dataclasses import dataclass, field


# ═══════════════════════════════════════════════════════════════════════════
# Data Classes
# ═══════════════════════════════════════════════════════════════════════════

@dataclass
class FileRow:
    """Row from ingest.files + previews + bursts."""
    file_id: int = 0
    file_name: str = ""
    file_path: str = ""
    file_ext: str = ""
    file_size_bytes: Optional[int] = None
    camera_make: str = ""
    camera_model: str = ""
    orientation: int = 1
    capture_time: str = ""
    shutter_speed: str = ""
    iso: Optional[int] = None
    aperture: Optional[float] = None
    focal_length_mm: Optional[float] = None
    focus_distance_m: Optional[float] = None
    shooting_mode: str = ""
    source_hash: str = ""
    session_id: Optional[int] = None
    burst_id: Optional[int] = None
    burst_index: Optional[int] = None
    burst_frame_count: Optional[int] = None
    burst_start: str = ""
    burst_end: str = ""
    # Preview fields
    preview_id: Optional[int] = None
    preview_path: str = ""
    preview_status: str = ""
    preview_verified: int = 0
    caption: str = ""
    edge_map_data: str = ""
    edge_map_encoding: str = "hex"
    edge_mapped: int = 0
    scored: int = 0
    captioned: int = 0
    extract_attempts: int = 0
    ai_updated_at: str = ""
    score_overall: Optional[float] = None
    scores: Dict[str, Optional[float]] = field(default_factory=dict)

    @property
    def stem(self) -> str:
        if self.file_name:
            return os.path.splitext(self.file_name)[0]
        return ""


@dataclass
class SessionRow:
    session_id: int = 0
    session_name: str = ""
    source_folder: str = ""
    file_count: int = 0
    burst_count: int = 0
    preview_count: int = 0
    status: str = ""
    ai_status: str = ""
    created_at: str = ""


@dataclass
class EditRow:
    """Row from edit.edits."""
    id: int = 0
    clean_name: str = ""
    rating: int = 0
    scores: Dict[str, Optional[float]] = field(default_factory=dict)
    caption: str = ""
    edit_status: str = "pending"
    edit_notes: str = ""
    edit_started_at: str = ""
    edit_completed_at: str = ""
    output_path: str = ""
    created_at: str = ""


@dataclass
class EditJobRow:
    """Row from edit.edit_job."""
    id: int = 0
    raw_path: str = ""
    preview_path: str = ""
    output_path: str = ""
    rt_pp3_path: str = ""
    canonical_recipe_json: str = ""
    status: str = ""
    error: str = ""
    renderer: str = ""
    pipeline_stage: str = ""
    xmp_path: str = ""
    xmp_bak_path: str = ""
    xmp_status: str = ""
    xmp_error: str = ""
    created_at: str = ""


@dataclass
class MaskPromptRow:
    id: int = 0
    stem: str = ""
    mask_index: int = 0
    prompt_text: str = ""
    source_path: str = ""
    source_type: str = ""
    status: str = "pending"
    model: str = ""
    seed: Optional[int] = None
    cost: Optional[float] = None


@dataclass
class RecogniseRow:
    id: int = 0
    target_stem: str = ""
    response_text: str = ""
    model_id: str = ""
    model_tier: int = 0
    latency_ms: Optional[int] = None
    status: str = ""
    is_primary: int = 0


# ═══════════════════════════════════════════════════════════════════════════
# Database Reader
# ═══════════════════════════════════════════════════════════════════════════

SCORE_CHANNELS = [
    "score_overall", "score_quality", "score_composition",
    "score_lighting", "score_color", "score_dof", "score_content",
]


class _DB:
    """Thread-safe, read-only handle to one SQLite database."""

    def __init__(self, path: str):
        self.path = path
        self._lock = threading.Lock()
        self._conn: Optional[sqlite3.Connection] = None
        self._tables: Optional[Set[str]] = None
        self._cols: Dict[str, Set[str]] = {}

    def open(self) -> bool:
        if not os.path.isfile(self.path):
            return False
        try:
            self._conn = sqlite3.connect(self.path, check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
            try:
                self._conn.execute("PRAGMA query_only = ON")
            except Exception:
                pass
            return True
        except Exception:
            return False

    def close(self):
        if self._conn:
            with self._lock:
                self._conn.close()
                self._conn = None

    @property
    def is_open(self) -> bool:
        return self._conn is not None

    def tables(self) -> Set[str]:
        if self._tables is None:
            rows = self.conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
            self._tables = {r["name"] for r in rows}
        return self._tables

    def has(self, table: str) -> bool:
        return table in self.tables()

    def cols(self, table: str) -> Set[str]:
        if table not in self._cols:
            rows = self.conn.execute(
                f"PRAGMA table_info({table})"
            ).fetchall()
            self._cols[table] = {r["name"] for r in rows}
        return self._cols[table]

    @property
    def conn(self) -> sqlite3.Connection:
        assert self._conn is not None
        return self._conn

    def _col(self, table: str, col: str, alias: str, default: str = "NULL") -> str:
        """Return 'alias.col' if column exists, else default."""
        return f"{alias}.{col}" if col in self.cols(table) else f"{default} as {col}"

    def safe_query(self, sql: str, params: tuple = ()) -> List[sqlite3.Row]:
        with self._lock:
            return self.conn.execute(sql, params).fetchall()


class ViewerDB:
    """Unified reader for ingest.db + edit.db."""

    def __init__(self, working_dir: str):
        self.working_dir = working_dir
        self.ingest: Optional[_DB] = None
        self.edit: Optional[_DB] = None
        self._open_dbs()

    def _open_dbs(self):
        for name, attr in [("ingest.db", "ingest"), ("edit.db", "edit")]:
            path = os.path.join(self.working_dir, name)
            db = _DB(path)
            if db.open():
                setattr(self, attr, db)

    def close(self):
        for db in [self.ingest, self.edit]:
            if db:
                db.close()

    @property
    def has_ingest(self) -> bool:
        return self.ingest is not None and self.ingest.is_open

    @property
    def has_edit(self) -> bool:
        return self.edit is not None and self.edit.is_open

    # ── Sessions ─────────────────────────────────────────────────────────

    def get_sessions(self) -> List[SessionRow]:
        if not self.has_ingest or not self.ingest.has("sessions"):
            return []
        rows = self.ingest.safe_query(
            "SELECT session_id, session_name, source_folder, "
            "file_count, burst_count, preview_count, status, ai_status, created_at "
            "FROM sessions ORDER BY session_id DESC"
        )
        return [SessionRow(**dict(r)) for r in rows]

    # ── File List (lightweight) ──────────────────────────────────────────

    def get_file_list(
        self,
        session_id: Optional[int] = None,
        sort_by: str = "capture_time",
        sort_desc: bool = False,
    ) -> List[FileRow]:
        if not self.has_ingest or not self.ingest.has("files"):
            return []

        fc = self.ingest.cols("files")
        hp = self.ingest.has("previews")
        hb = self.ingest.has("bursts")
        pc = self.ingest.cols("previews") if hp else set()
        bc = self.ingest.cols("bursts") if hb else set()

        sel = [
            "f.file_id",
            self._ing_col("f", "file_name", fc),
            self._ing_col("f", "file_ext", fc),
            self._ing_col("f", "capture_time", fc, "''"),
            self._ing_col("f", "camera_make", fc, "''"),
            self._ing_col("f", "camera_model", fc, "''"),
            self._ing_col("f", "session_id", fc),
            self._ing_col("f", "burst_id", fc),
        ]
        joins: List[str] = []

        if hp:
            sel += [
                "p.preview_id" if "preview_id" in pc else "NULL as preview_id",
                self._ing_col("p", "preview_path", pc, "''"),
                self._ing_col("p", "score_overall", pc),
                self._ing_col("p", "scored", pc, "0"),
                self._ing_col("p", "captioned", pc, "0"),
            ]
            joins.append("LEFT JOIN previews p ON f.file_id = p.file_id")
        else:
            sel += [
                "NULL as preview_id", "'' as preview_path",
                "NULL as score_overall", "0 as scored", "0 as captioned",
            ]

        if hb and "burst_id" in fc:
            sel += [
                self._ing_col("b", "burst_index", bc),
                "b.frame_count as burst_frame_count" if "frame_count" in bc
                else "NULL as burst_frame_count",
            ]
            joins.append("LEFT JOIN bursts b ON f.burst_id = b.burst_id")
        else:
            sel += ["NULL as burst_index", "NULL as burst_frame_count"]

        where, params = "", ()
        if session_id is not None and "session_id" in fc:
            where = "WHERE f.session_id = ?"
            params = (session_id,)

        order_map = {
            "capture_time": "f.capture_time",
            "score": "p.score_overall" if hp else "NULL",
            "name": "f.file_name",
        }
        order_col = order_map.get(sort_by, "f.capture_time")
        direction = "DESC" if sort_desc else "ASC"
        if sort_by == "score":
            order = f"ORDER BY CASE WHEN {order_col} IS NULL THEN 1 ELSE 0 END, {order_col} {direction}"
        else:
            order = f"ORDER BY {order_col} {direction}"

        sql = f"SELECT {', '.join(sel)} FROM files f {' '.join(joins)} {where} {order}"
        rows = self.ingest.safe_query(sql, params)

        results = []
        for r in rows:
            fr = FileRow(
                file_id=r["file_id"],
                file_name=r["file_name"] or "",
                file_ext=r["file_ext"] or "",
                capture_time=r["capture_time"] or "",
                camera_make=r["camera_make"] or "",
                camera_model=r["camera_model"] or "",
                session_id=r["session_id"],
                burst_id=r["burst_id"],
                preview_id=r["preview_id"],
                preview_path=r["preview_path"] or "",
                score_overall=r["score_overall"],
                scored=r["scored"] if "scored" in r.keys() else 0,
                captioned=r["captioned"] if "captioned" in r.keys() else 0,
                burst_index=r["burst_index"],
                burst_frame_count=r["burst_frame_count"],
            )
            results.append(fr)
        return results

    # ── File Details (full row) ──────────────────────────────────────────

    def get_file_details(self, file_id: int) -> Optional[FileRow]:
        if not self.has_ingest or not self.ingest.has("files"):
            return None

        fc = self.ingest.cols("files")
        hp = self.ingest.has("previews")
        hb = self.ingest.has("bursts")
        pc = self.ingest.cols("previews") if hp else set()
        bc = self.ingest.cols("bursts") if hb else set()

        sel = ["f.file_id"]
        for col, default in [
            ("file_path", "''"), ("file_name", "''"), ("file_ext", "''"),
            ("file_size_bytes", "NULL"), ("camera_make", "''"),
            ("camera_model", "''"), ("orientation", "1"),
            ("capture_time", "''"), ("shutter_speed", "''"),
            ("iso", "NULL"), ("aperture", "NULL"),
            ("focal_length_mm", "NULL"), ("focus_distance_m", "NULL"),
            ("shooting_mode", "''"), ("source_hash", "''"),
            ("session_id", "NULL"), ("burst_id", "NULL"),
        ]:
            sel.append(self._ing_col("f", col, fc, default))

        joins: List[str] = []

        if hp:
            for col, default in [
                ("preview_id", "NULL"), ("preview_path", "''"),
                ("preview_status", "''"), ("preview_verified", "0"),
                ("caption", "''"), ("edge_map_data", "''"),
                ("edge_map_encoding", "'hex'"), ("edge_mapped", "0"),
                ("scored", "0"), ("captioned", "0"),
                ("extract_attempts", "0"), ("ai_updated_at", "''"),
            ] + [(ch, "NULL") for ch in SCORE_CHANNELS]:
                sel.append(self._ing_col("p", col, pc, default))
            joins.append("LEFT JOIN previews p ON f.file_id = p.file_id")
        else:
            sel += [
                "NULL as preview_id", "'' as preview_path",
                "'' as preview_status", "0 as preview_verified",
                "'' as caption", "'' as edge_map_data",
                "'hex' as edge_map_encoding", "0 as edge_mapped",
                "0 as scored", "0 as captioned",
                "0 as extract_attempts", "'' as ai_updated_at",
            ] + [f"NULL as {ch}" for ch in SCORE_CHANNELS]

        if hb and "burst_id" in fc:
            sel += [
                self._ing_col("b", "burst_index", bc),
                "b.frame_count as burst_frame_count" if "frame_count" in bc
                else "NULL as burst_frame_count",
                self._ing_col("b", "start_time", bc, "''"),
                self._ing_col("b", "end_time", bc, "''"),
            ]
            joins.append("LEFT JOIN bursts b ON f.burst_id = b.burst_id")
        else:
            sel += [
                "NULL as burst_index", "NULL as burst_frame_count",
                "'' as start_time", "'' as end_time",
            ]

        sql = (
            f"SELECT {', '.join(sel)} FROM files f "
            f"{' '.join(joins)} WHERE f.file_id = ? LIMIT 1"
        )
        rows = self.ingest.safe_query(sql, (file_id,))
        if not rows:
            return None

        r = rows[0]
        scores = {}
        for ch in SCORE_CHANNELS:
            try:
                v = r[ch]
                if v is not None:
                    scores[ch] = float(v)
            except (IndexError, KeyError):
                pass

        return FileRow(
            file_id=r["file_id"],
            file_path=r["file_path"] or "",
            file_name=r["file_name"] or "",
            file_ext=r["file_ext"] or "",
            file_size_bytes=r["file_size_bytes"],
            camera_make=r["camera_make"] or "",
            camera_model=r["camera_model"] or "",
            orientation=r["orientation"] if "orientation" in r.keys() else 1,
            capture_time=r["capture_time"] or "",
            shutter_speed=r["shutter_speed"] or "",
            iso=r["iso"],
            aperture=r["aperture"],
            focal_length_mm=r["focal_length_mm"],
            focus_distance_m=r["focus_distance_m"],
            shooting_mode=r["shooting_mode"] or "",
            source_hash=r["source_hash"] or "",
            session_id=r["session_id"],
            burst_id=r["burst_id"],
            burst_index=r["burst_index"],
            burst_frame_count=r["burst_frame_count"],
            burst_start=r["start_time"] if "start_time" in r.keys() else "",
            burst_end=r["end_time"] if "end_time" in r.keys() else "",
            preview_id=r["preview_id"],
            preview_path=r["preview_path"] or "",
            preview_status=r["preview_status"] if "preview_status" in r.keys() else "",
            preview_verified=r["preview_verified"] if "preview_verified" in r.keys() else 0,
            caption=r["caption"] or "",
            edge_map_data=r["edge_map_data"] or "",
            edge_map_encoding=r["edge_map_encoding"] or "hex",
            edge_mapped=r["edge_mapped"] if "edge_mapped" in r.keys() else 0,
            scored=r["scored"] if "scored" in r.keys() else 0,
            captioned=r["captioned"] if "captioned" in r.keys() else 0,
            extract_attempts=r["extract_attempts"] if "extract_attempts" in r.keys() else 0,
            ai_updated_at=r["ai_updated_at"] if "ai_updated_at" in r.keys() else "",
            scores=scores,
        )

    # ── Edit DB Queries ──────────────────────────────────────────────────

    def get_edit(self, stem: str) -> Optional[EditRow]:
        if not self.has_edit or not self.edit.has("edits"):
            return None
        rows = self.edit.safe_query(
            "SELECT * FROM edits WHERE clean_name = ? ORDER BY id DESC LIMIT 1",
            (stem,)
        )
        if not rows:
            return None
        r = rows[0]
        scores = {}
        for ch in SCORE_CHANNELS:
            try:
                v = r[ch]
                if v is not None:
                    scores[ch] = float(v)
            except (IndexError, KeyError):
                pass
        return EditRow(
            id=r["id"], clean_name=r["clean_name"] or "",
            rating=r["rating"] if "rating" in r.keys() else 0,
            scores=scores,
            caption=r["caption"] if "caption" in r.keys() else "",
            edit_status=r["edit_status"] if "edit_status" in r.keys() else "pending",
            edit_notes=r["edit_notes"] if "edit_notes" in r.keys() else "",
            edit_started_at=r["edit_started_at"] if "edit_started_at" in r.keys() else "",
            edit_completed_at=r["edit_completed_at"] if "edit_completed_at" in r.keys() else "",
            output_path=r["output_path"] if "output_path" in r.keys() else "",
            created_at=r["created_at"] if "created_at" in r.keys() else "",
        )

    def get_edit_jobs(self, stem: str) -> List[EditJobRow]:
        if not self.has_edit or not self.edit.has("edit_job"):
            return []
        like = f"%{stem}%"
        rows = self.edit.safe_query(
            "SELECT id, raw_path, preview_path, output_path, rt_pp3_path, "
            "canonical_recipe_json, status, error, renderer, pipeline_stage, "
            "xmp_path, xmp_bak_path, xmp_status, xmp_error, created_at "
            "FROM edit_job WHERE raw_path LIKE ? OR preview_path LIKE ? "
            "ORDER BY id DESC",
            (like, like)
        )
        return [
            EditJobRow(
                id=r["id"], raw_path=r["raw_path"] or "",
                preview_path=r["preview_path"] or "",
                output_path=r["output_path"] or "",
                rt_pp3_path=r["rt_pp3_path"] or "",
                canonical_recipe_json=r["canonical_recipe_json"] or "",
                status=r["status"] or "",
                error=r["error"] or "",
                renderer=r["renderer"] or "",
                pipeline_stage=r["pipeline_stage"] or "",
                xmp_path=r["xmp_path"] or "",
                xmp_bak_path=r["xmp_bak_path"] or "",
                xmp_status=r["xmp_status"] or "",
                xmp_error=r["xmp_error"] or "",
                created_at=r["created_at"] or "",
            )
            for r in rows
        ]

    def get_mask_prompts(self, stem: str) -> List[MaskPromptRow]:
        if not self.has_edit or not self.edit.has("mask_prompts"):
            return []
        rows = self.edit.safe_query(
            "SELECT id, stem, mask_index, prompt_text, source_path, source_type, "
            "status, model, seed, cost "
            "FROM mask_prompts WHERE stem = ? ORDER BY mask_index",
            (stem,)
        )
        return [
            MaskPromptRow(
                id=r["id"], stem=r["stem"] or "",
                mask_index=r["mask_index"],
                prompt_text=r["prompt_text"] or "",
                source_path=r["source_path"] or "",
                source_type=r["source_type"] or "",
                status=r["status"] or "pending",
                model=r["model"] or "",
                seed=r["seed"] if "seed" in r.keys() else None,
                cost=r["cost"] if "cost" in r.keys() else None,
            )
            for r in rows
        ]

    def get_recognise(self, stem: str) -> List[RecogniseRow]:
        if not self.has_edit or not self.edit.has("recognise_responses"):
            return []
        rows = self.edit.safe_query(
            "SELECT id, target_stem, response_text, model_id, model_tier, "
            "latency_ms, status, is_primary "
            "FROM recognise_responses WHERE target_stem = ? "
            "ORDER BY is_primary DESC, id DESC",
            (stem,)
        )
        return [
            RecogniseRow(
                id=r["id"], target_stem=r["target_stem"] or "",
                response_text=r["response_text"] or "",
                model_id=r["model_id"] or "",
                model_tier=r["model_tier"] if "model_tier" in r.keys() else 0,
                latency_ms=r["latency_ms"] if "latency_ms" in r.keys() else None,
                status=r["status"] or "",
                is_primary=r["is_primary"] if "is_primary" in r.keys() else 0,
            )
            for r in rows
        ]

    # ── Stem Sets (for sort / filter) ────────────────────────────────────

    def get_burst_captions(self, burst_id: int) -> List[Dict[str, Any]]:
        """All captions for a burst, capture order.

        Returns [{"file_id": int, "caption": str}, ...] — used by the
        burst-weighted keyword labeler (burst_labels.py). Zero GPU, one query.
        """
        if (burst_id is None or not self.has_ingest
                or not self.ingest.has("files") or not self.ingest.has("previews")):
            return []
        fc = self.ingest.cols("files")
        pc = self.ingest.cols("previews")
        if "burst_id" not in fc or "caption" not in pc:
            return []
        order = "f.capture_time" if "capture_time" in fc else "f.file_id"
        try:
            rows = self.ingest.safe_query(
                f"SELECT f.file_id, p.caption FROM files f "
                f"LEFT JOIN previews p ON f.file_id = p.file_id "
                f"WHERE f.burst_id = ? AND p.caption IS NOT NULL "
                f"AND p.caption != '' ORDER BY {order}",
                (burst_id,),
            )
            return [{"file_id": r["file_id"], "caption": r["caption"]} for r in rows]
        except Exception:
            return []

    def get_caption_rows(self) -> List[Dict[str, Any]]:
        """All captioned files: [{"file_id", "burst_id", "caption"}, ...].

        One query — used to batch-build burst keywords for the Description
        tree-label mode without hammering the DB per row.
        """
        if (not self.has_ingest or not self.ingest.has("files")
                or not self.ingest.has("previews")):
            return []
        fc = self.ingest.cols("files")
        pc = self.ingest.cols("previews")
        if "caption" not in pc:
            return []
        burst_col = "f.burst_id" if "burst_id" in fc else "NULL as burst_id"
        try:
            rows = self.ingest.safe_query(
                f"SELECT f.file_id, {burst_col}, p.caption FROM files f "
                f"LEFT JOIN previews p ON f.file_id = p.file_id "
                f"WHERE p.caption IS NOT NULL AND p.caption != ''"
            )
            return [{"file_id": r["file_id"], "burst_id": r["burst_id"],
                     "caption": r["caption"]} for r in rows]
        except Exception:
            return []

    def get_edited_stems(self) -> Set[str]:
        """Return set of stems that have an edit row."""
        if not self.has_edit or not self.edit.has("edits"):
            return set()
        try:
            rows = self.edit.safe_query("SELECT DISTINCT clean_name FROM edits")
            return {r["clean_name"] for r in rows if r["clean_name"]}
        except Exception:
            return set()

    def get_masked_stems(self) -> Set[str]:
        """Return set of stems that have mask prompts."""
        if not self.has_edit or not self.edit.has("mask_prompts"):
            return set()
        try:
            rows = self.edit.safe_query("SELECT DISTINCT stem FROM mask_prompts")
            return {r["stem"] for r in rows if r["stem"]}
        except Exception:
            return set()

    # ── Stats ────────────────────────────────────────────────────────────

    def get_stats(self) -> Dict[str, Any]:
        stats: Dict[str, Any] = {}
        if self.has_ingest:
            if self.ingest.has("files"):
                stats["ingest_files"] = self.ingest.safe_query(
                    "SELECT COUNT(*) as c FROM files"
                )[0]["c"]
            if self.ingest.has("previews"):
                stats["ingest_previews"] = self.ingest.safe_query(
                    "SELECT COUNT(*) as c FROM previews"
                )[0]["c"]
                pc = self.ingest.cols("previews")
                if "captioned" in pc:
                    stats["ingest_captioned"] = self.ingest.safe_query(
                        "SELECT COUNT(*) as c FROM previews WHERE captioned=1"
                    )[0]["c"]
                if "scored" in pc:
                    stats["ingest_scored"] = self.ingest.safe_query(
                        "SELECT COUNT(*) as c FROM previews WHERE scored=1"
                    )[0]["c"]
                if "edge_mapped" in pc:
                    stats["ingest_edge_mapped"] = self.ingest.safe_query(
                        "SELECT COUNT(*) as c FROM previews WHERE edge_mapped=1"
                    )[0]["c"]
        if self.has_edit:
            if self.edit.has("edits"):
                stats["edit_count"] = self.edit.safe_query(
                    "SELECT COUNT(*) as c FROM edits"
                )[0]["c"]
            if self.edit.has("mask_prompts"):
                stats["mask_prompts"] = self.edit.safe_query(
                    "SELECT COUNT(*) as c FROM mask_prompts"
                )[0]["c"]
        return stats

    # ── Helpers ──────────────────────────────────────────────────────────

    def _ing_col(self, alias: str, col: str, available: Set[str],
                 default: str = "NULL") -> str:
        return f"{alias}.{col}" if col in available else f"{default} as {col}"
