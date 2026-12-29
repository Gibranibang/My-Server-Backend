"""
Account-Level Auto-Move Music Downloads Engine & Router.

Safely moves completed music downloads (audio + companion cover/lyrics files)
from an exclusive per-account SSD watch folder to the account's HDD destination.

Hard Data-Safety Invariants:
1. Strict realpath jail: every read, unlink, and empty-dir rmdir MUST satisfy
   realpath(target).startswith(realpath(source_root) + os.sep).
2. Zero symlink following: symlinks are always skipped and never deleted.
3. Root watch folder is NEVER deleted; cleanup only calls os.rmdir on empty
   strict descendants (never shutil.rmtree).
4. Quiescence window (default 45s) + temp-extension detection: if any file in a
   folder is temporary or recently modified, the whole folder is deferred so
   audio, cover art, and .lrc files stay consistent.
5. Atomic cross-filesystem move: copy 1MB chunks to hidden temp file on target,
   fsync, verify dst_size == src_size AND source unchanged (size + mtime_ns),
   os.replace atomically, and only THEN unlink source.
6. Fast-skip when source is empty/unsettled (destination HDD stays asleep).
7. Pre-flight free space check (batch_bytes + 512MB safety margin).
8. Per-user anti-overlap lock + bounded global parallel worker limit (1..3).
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

try:
    from fastapi import APIRouter, Depends, HTTPException, Query
    from pydantic import BaseModel
except ImportError:  # pragma: no cover - allows standalone pure-Python unit tests
    Depends = lambda fn=None: fn

    class HTTPException(Exception):
        def __init__(self, status_code: int = 400, detail: str = ""):
            super().__init__(detail)
            self.status_code = status_code
            self.detail = detail

    class BaseModel:
        def __init__(self, **kw: Any):
            for k, v in kw.items():
                setattr(self, k, v)

    class APIRouter:
        def __init__(self, **kw: Any):
            pass
        def get(self, *a: Any, **kw: Any):
            return lambda f: f
        def post(self, *a: Any, **kw: Any):
            return lambda f: f
        def put(self, *a: Any, **kw: Any):
            return lambda f: f

    def Query(default: Any = None, **kw: Any) -> Any:
        return default

from app import config as app_config
from app.auth import get_current_user, verify_active_jwt_user
from app.database import get_db, get_user_by_id, list_all_users

logger = logging.getLogger("myserver.music_automove")

router = APIRouter(prefix="/api/v1/music-automove", tags=["music-automove"])

AUDIO_EXTS = {
    ".mp3", ".flac", ".wav", ".ogg", ".oga", ".opus", ".m4a",
    ".m4b", ".m4p", ".aac", ".wma", ".alac", ".aiff", ".aif",
}
COMPANION_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".lrc"}
ELIGIBLE_EXTS = AUDIO_EXTS | COMPANION_EXTS

TEMP_EXTS = {".part", ".tmp", ".ytdl", ".crdownload", ".download", ".partial"}
TEMP_SUFFIX = ".__myserver_tmp__"

ALLOWED_INTERVALS = (5, 15, 30, 60, 360)
ALLOWED_CONFLICT_MODES = ("replace_always", "replace_if_better", "skip_existing")
ALLOWED_BANDWIDTH_MBPS = (0, 20, 40, 80)

DEFAULT_SETTLE_SEC = 45.0
DEFAULT_MIN_FREE_BYTES = 512 * 1024 * 1024  # 512 MB safety margin
COPY_CHUNK_BYTES = 1024 * 1024  # 1 MB
MAX_LOGS_PER_USER = 30
SCHEDULER_TICK_SEC = 30.0
GLOBAL_MAX_PARALLEL_KEY = "music_automove_max_parallel"

_DB_LOCK = threading.Lock()
_DB_READY: set = set()

_STATE_LOCK = threading.Lock()
_USER_RUNNING: set = set()
_USER_RUN_LOCKS: Dict[int, threading.Lock] = {}
_STOP_SCHEDULER = threading.Event()
_SCHEDULER_THREAD: Optional[threading.Thread] = None


def _current_db_path() -> str:
    return getattr(app_config, "DB_PATH", "")


def _current_storage_dir() -> str:
    return getattr(app_config, "STORAGE_DIR", "")


def _parse_allowed_disks(raw: Any) -> List[str]:
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    if isinstance(raw, str):
        txt = raw.strip()
        if not txt:
            return []
        try:
            parsed = json.loads(txt)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip()]
        except Exception:
            return [x.strip() for x in txt.split(",") if x.strip()]
    return []


def _is_admin_rec(user_rec: Optional[Dict[str, Any]]) -> bool:
    if not user_rec:
        return False
    role = str(user_rec.get("role") or "").strip().lower()
    if role in ("admin", "root"):
        return True
    try:
        from app.config import is_admin_username
        return bool(is_admin_username(str(user_rec.get("username") or "")))
    except Exception:
        return False


def _norm_rel(path_val: str) -> str:
    txt = str(path_val or "").replace("\\", "/").strip()
    parts = [p for p in txt.split("/") if p]
    for p in parts:
        if p in (".", "..") or "\x00" in p:
            raise ValueError("Path tidak valid.")
    return "/".join(parts)


def _paths_overlap(rel_a: str, rel_b: str) -> bool:
    a = _norm_rel(rel_a).lower()
    b = _norm_rel(rel_b).lower()
    if not a or not b:
        return False
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def _is_strictly_inside(child_path: str, root_path: str) -> bool:
    """True strictly when realpath(child) is a descendant inside realpath(root)."""
    try:
        root_real = os.path.realpath(root_path)
        child_real = os.path.realpath(child_path)
        if not root_real or not child_real or child_real == root_real:
            return False
        return os.path.commonpath([root_real, child_real]) == root_real and child_real.startswith(root_real + os.sep)
    except (ValueError, OSError):
        return False


def _resolve_safe_abs(storage_root: str, rel_path: str) -> Tuple[str, str]:
    clean = _norm_rel(rel_path)
    if not clean:
        raise ValueError("Path tidak boleh kosong.")
    root_real = os.path.realpath(storage_root)
    candidate = os.path.normpath(os.path.join(root_real, *clean.split("/")))
    if os.path.commonpath([root_real, os.path.abspath(candidate)]) != root_real or os.path.abspath(candidate) == root_real:
        raise ValueError("Path berada di luar direktori storage.")
    # Reject symlink along any existing segment
    cur = root_real
    for seg in clean.split("/"):
        cur = os.path.join(cur, seg)
        if os.path.islink(cur):
            raise ValueError("Symlink tidak diizinkan pada path Auto-Move.")
    cand_real = os.path.realpath(candidate)
    if os.path.commonpath([root_real, cand_real]) != root_real or cand_real == root_real:
        raise ValueError("Path melompat keluar dari direktori storage.")
    return clean, cand_real


def _is_temp_name(name: str) -> bool:
    low = str(name or "").lower()
    if not low or low.startswith("."):
        return True
    if low.endswith(TEMP_SUFFIX):
        return True
    _, ext = os.path.splitext(low)
    return ext in TEMP_EXTS


def init_automove_tables(db_path: Optional[str] = None) -> None:
    target_db = db_path or _current_db_path()
    if not target_db:
        return
    with _DB_LOCK:
        if target_db in _DB_READY and os.path.exists(target_db):
            return
        with get_db(target_db) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS music_automove_rules (
                    user_id INTEGER PRIMARY KEY,
                    enabled INTEGER NOT NULL DEFAULT 0,
                    source_path TEXT NOT NULL DEFAULT '',
                    dest_path TEXT NOT NULL DEFAULT '',
                    interval_minutes INTEGER NOT NULL DEFAULT 15,
                    conflict_mode TEXT NOT NULL DEFAULT 'replace_always',
                    bandwidth_mbps INTEGER NOT NULL DEFAULT 40,
                    last_run_at INTEGER NOT NULL DEFAULT 0,
                    last_status TEXT NOT NULL DEFAULT 'idle',
                    last_summary TEXT NOT NULL DEFAULT '',
                    last_moved_count INTEGER NOT NULL DEFAULT 0,
                    last_replaced_count INTEGER NOT NULL DEFAULT 0,
                    last_skipped_count INTEGER NOT NULL DEFAULT 0,
                    last_bytes INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT NOT NULL DEFAULT '',
                    updated_at INTEGER NOT NULL DEFAULT 0,
                    updated_by TEXT NOT NULL DEFAULT ''
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS music_automove_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    started_at INTEGER NOT NULL,
                    finished_at INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    moved_count INTEGER NOT NULL DEFAULT 0,
                    replaced_count INTEGER NOT NULL DEFAULT 0,
                    skipped_count INTEGER NOT NULL DEFAULT 0,
                    deferred_count INTEGER NOT NULL DEFAULT 0,
                    bytes_moved INTEGER NOT NULL DEFAULT 0,
                    summary TEXT NOT NULL DEFAULT '',
                    error TEXT NOT NULL DEFAULT ''
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_automove_logs_user_ts ON music_automove_logs(user_id, id DESC)"
            )
        _DB_READY.add(target_db)


def get_max_parallel_jobs(db_path: Optional[str] = None) -> int:
    target_db = db_path or _current_db_path()
    try:
        with get_db(target_db) as conn:
            row = conn.execute(
                "SELECT value FROM system_settings WHERE key = ?",
                (GLOBAL_MAX_PARALLEL_KEY,),
            ).fetchone()
        if row and row["value"] is not None:
            val = int(str(row["value"]).strip())
            return max(1, min(3, val))
    except Exception:
        pass
    return 1


def set_max_parallel_jobs(val: int, db_path: Optional[str] = None) -> int:
    clean = max(1, min(3, int(val)))
    target_db = db_path or _current_db_path()
    with get_db(target_db) as conn:
        conn.execute(
            """
            INSERT INTO system_settings (key, value, updated_at)
            VALUES (?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = CURRENT_TIMESTAMP
            """,
            (GLOBAL_MAX_PARALLEL_KEY, str(clean)),
        )
    return clean


def _row_to_rule(row: Any) -> Dict[str, Any]:
    if not row:
        return {}
    return {
        "user_id": int(row["user_id"]),
        "enabled": bool(row["enabled"]),
        "source_path": str(row["source_path"] or ""),
        "dest_path": str(row["dest_path"] or ""),
        "interval_minutes": int(row["interval_minutes"] or 15),
        "conflict_mode": str(row["conflict_mode"] or "replace_always"),
        "bandwidth_mbps": int(row["bandwidth_mbps"] if row["bandwidth_mbps"] is not None else 40),
        "last_run_at": int(row["last_run_at"] or 0),
        "last_status": str(row["last_status"] or "idle"),
        "last_summary": str(row["last_summary"] or ""),
        "last_moved_count": int(row["last_moved_count"] or 0),
        "last_replaced_count": int(row["last_replaced_count"] or 0),
        "last_skipped_count": int(row["last_skipped_count"] or 0),
        "last_bytes": int(row["last_bytes"] or 0),
        "last_error": str(row["last_error"] or ""),
        "updated_at": int(row["updated_at"] or 0),
        "updated_by": str(row["updated_by"] or ""),
    }


def _default_rule(user_id: int) -> Dict[str, Any]:
    return {
        "user_id": int(user_id),
        "enabled": False,
        "source_path": "",
        "dest_path": "",
        "interval_minutes": 15,
        "conflict_mode": "replace_always",
        "bandwidth_mbps": 40,
        "last_run_at": 0,
        "last_status": "idle",
        "last_summary": "",
        "last_moved_count": 0,
        "last_replaced_count": 0,
        "last_skipped_count": 0,
        "last_bytes": 0,
        "last_error": "",
        "updated_at": 0,
        "updated_by": "",
    }


def get_rule_for_user(user_id: int, db_path: Optional[str] = None) -> Dict[str, Any]:
    target_db = db_path or _current_db_path()
    init_automove_tables(target_db)
    with get_db(target_db) as conn:
        row = conn.execute(
            "SELECT * FROM music_automove_rules WHERE user_id = ?",
            (int(user_id),),
        ).fetchone()
    return _row_to_rule(row) if row else _default_rule(user_id)


def list_all_rules(db_path: Optional[str] = None) -> List[Dict[str, Any]]:
    target_db = db_path or _current_db_path()
    init_automove_tables(target_db)
    with get_db(target_db) as conn:
        rows = conn.execute("SELECT * FROM music_automove_rules ORDER BY user_id ASC").fetchall()
    return [_row_to_rule(r) for r in rows]


def get_logs_for_user(user_id: int, limit: int = 12, db_path: Optional[str] = None) -> List[Dict[str, Any]]:
    target_db = db_path or _current_db_path()
    init_automove_tables(target_db)
    lim = max(1, min(MAX_LOGS_PER_USER, int(limit or 12)))
    with get_db(target_db) as conn:
        rows = conn.execute(
            "SELECT * FROM music_automove_logs WHERE user_id = ? ORDER BY id DESC LIMIT ?",
            (int(user_id), lim),
        ).fetchall()
    return [
        {
            "id": int(r["id"]),
            "user_id": int(r["user_id"]),
            "started_at": int(r["started_at"] or 0),
            "finished_at": int(r["finished_at"] or 0),
            "status": str(r["status"] or ""),
            "moved_count": int(r["moved_count"] or 0),
            "replaced_count": int(r["replaced_count"] or 0),
            "skipped_count": int(r["skipped_count"] or 0),
            "deferred_count": int(r["deferred_count"] or 0),
            "bytes_moved": int(r["bytes_moved"] or 0),
            "summary": str(r["summary"] or ""),
            "error": str(r["error"] or ""),
        }
        for r in rows
    ]


def validate_rule_paths(
    source_rel: str,
    dest_rel: str,
    target_user_id: int,
    *,
    storage_root: str,
    db_path: str,
    enabled: bool = True,
) -> Tuple[str, str]:
    """Validates non-empty paths, jail safety, anti-loop, and exclusive multi-user source ownership."""
    clean_src = _norm_rel(source_rel)
    clean_dst = _norm_rel(dest_rel)
    if enabled and (not clean_src or not clean_dst):
        raise ValueError("Source Watch Folder dan Destination HDD Folder wajib diisi.")
    if clean_src and clean_dst:
        if _paths_overlap(clean_src, clean_dst):
            raise ValueError("Source dan Destination tidak boleh sama atau saling berada di dalam satu sama lain.")
    if clean_src:
        _resolve_safe_abs(storage_root, clean_src)
    if clean_dst:
        _resolve_safe_abs(storage_root, clean_dst)

    if clean_src:
        other_rules = list_all_rules(db_path=db_path)
        for r in other_rules:
            if int(r["user_id"]) == int(target_user_id):
                continue
            other_src = str(r.get("source_path") or "").strip()
            if other_src and _paths_overlap(clean_src, other_src):
                raise ValueError(
                    f"Source Watch Folder '{clean_src}' bentrok dengan akun lain ('{other_src}'). "
                    "Setiap akun wajib memiliki folder sumber SSD yang terpisah."
                )
    return clean_src, clean_dst


def upsert_rule(
    target_user_id: int,
    *,
    enabled: bool,
    source_path: str,
    dest_path: str,
    interval_minutes: int,
    conflict_mode: str,
    bandwidth_mbps: int,
    updated_by: str,
    storage_root: Optional[str] = None,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    s_root = storage_root or _current_storage_dir()
    t_db = db_path or _current_db_path()
    init_automove_tables(t_db)

    clean_src, clean_dst = validate_rule_paths(
        source_path,
        dest_path,
        target_user_id,
        storage_root=s_root,
        db_path=t_db,
        enabled=enabled,
    )
    iv = int(interval_minutes or 15)
    if iv not in ALLOWED_INTERVALS:
        raise ValueError("Interval tidak valid (gunakan 5, 15, 30, 60, atau 360 menit).")
    cm = str(conflict_mode or "replace_always").strip().lower()
    if cm not in ALLOWED_CONFLICT_MODES:
        raise ValueError("Conflict policy tidak valid.")
    bw = int(bandwidth_mbps if bandwidth_mbps is not None else 40)
    if bw not in ALLOWED_BANDWIDTH_MBPS:
        raise ValueError("I/O pacing tidak valid (gunakan 0, 20, 40, atau 80 MB/s).")

    now_ts = int(time.time())
    with get_db(t_db) as conn:
        conn.execute(
            """
            INSERT INTO music_automove_rules (
                user_id, enabled, source_path, dest_path, interval_minutes,
                conflict_mode, bandwidth_mbps, updated_at, updated_by
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                enabled = excluded.enabled,
                source_path = excluded.source_path,
                dest_path = excluded.dest_path,
                interval_minutes = excluded.interval_minutes,
                conflict_mode = excluded.conflict_mode,
                bandwidth_mbps = excluded.bandwidth_mbps,
                updated_at = excluded.updated_at,
                updated_by = excluded.updated_by
            """,
            (
                int(target_user_id),
                1 if enabled else 0,
                clean_src,
                clean_dst,
                iv,
                cm,
                bw,
                now_ts,
                str(updated_by or ""),
            ),
        )
    return get_rule_for_user(target_user_id, db_path=t_db)


def _format_bytes_human(num: int) -> str:
    val = float(max(0, num))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024.0 or unit == "TB":
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return f"{int(num)} B"


def _find_free_space_anchor(dest_abs: str) -> str:
    cur = os.path.abspath(dest_abs)
    while cur and not os.path.exists(cur):
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return cur


def _scan_settled_candidates(
    source_abs: str,
    *,
    settle_seconds: float,
    now_ts: float,
) -> Tuple[List[Dict[str, Any]], int, int]:
    """
    Returns (eligible_files, deferred_folders_count, skipped_symlinks_count).
    If ANY file in a directory is temporary or modified within settle_seconds,
    every file directly in that directory is deferred to keep albums atomic.
    """
    if not os.path.isdir(source_abs) or os.path.islink(source_abs):
        return [], 0, 0

    eligible: List[Dict[str, Any]] = []
    deferred_dirs = 0
    skipped_symlinks = 0

    for root, dirs, files in os.walk(source_abs, topdown=True, followlinks=False):
        # Never descend into symlinks or hidden dirs
        safe_dirs = []
        for d in dirs:
            dp = os.path.join(root, d)
            if os.path.islink(dp):
                skipped_symlinks += 1
                continue
            if d.startswith("."):
                continue
            safe_dirs.append(d)
        dirs[:] = safe_dirs

        if not files:
            continue

        dir_dirty = False
        dir_candidates: List[Dict[str, Any]] = []
        for fname in files:
            fpath = os.path.join(root, fname)
            if os.path.islink(fpath):
                skipped_symlinks += 1
                continue
            if not _is_strictly_inside(fpath, source_abs):
                continue
            if _is_temp_name(fname):
                dir_dirty = True
                break
            try:
                st = os.stat(fpath, follow_symlinks=False)
            except OSError:
                dir_dirty = True
                break
            if (now_ts - float(st.st_mtime)) < settle_seconds:
                dir_dirty = True
                break
            _, ext = os.path.splitext(fname.lower())
            if ext in ELIGIBLE_EXTS:
                rel_inside = os.path.relpath(fpath, source_abs).replace("\\", "/")
                dir_candidates.append({
                    "abs": fpath,
                    "rel": rel_inside,
                    "name": fname,
                    "size": max(0, int(st.st_size)),
                    "mtime": float(st.st_mtime),
                    "mtime_ns": int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))),
                })
        if dir_dirty:
            deferred_dirs += 1
            continue
        eligible.extend(dir_candidates)

    return eligible, deferred_dirs, skipped_symlinks


def _copy_and_verify_atomic(
    src_abs: str,
    dst_final: str,
    *,
    source_abs: str,
    dest_abs: str,
    expected_size: int,
    expected_mtime_ns: int,
    bandwidth_mbps: int,
    test_hook_after_bytes: Optional[Callable[[int, str], None]] = None,
) -> None:
    """Copies src_abs -> hidden tmp inside dest_parent, fsyncs, verifies, atomically replaces dst_final."""
    if os.path.islink(src_abs) or not _is_strictly_inside(src_abs, source_abs):
        raise RuntimeError("Path sumber keluar dari jail watch folder atau berupa symlink.")
    dst_parent = os.path.dirname(dst_final)
    os.makedirs(dst_parent, exist_ok=True)
    if not _is_strictly_inside(dst_final, dest_abs):
        raise RuntimeError("Path tujuan berada di luar folder HDD tujuan.")
    if os.path.islink(dst_final):
        raise RuntimeError("Target tujuan berupa symlink; dibatalkan demi keamanan.")

    base = os.path.basename(dst_final)
    dst_tmp = os.path.join(dst_parent, f".{base}.{uuid.uuid4().hex[:8]}{TEMP_SUFFIX}")
    rate_bps = float(bandwidth_mbps) * 1024.0 * 1024.0 if bandwidth_mbps > 0 else 0.0
    t_start = time.monotonic()
    copied = 0
    replaced = False
    try:
        with open(src_abs, "rb") as fsrc, open(dst_tmp, "wb") as fdst:
            while True:
                buf = fsrc.read(COPY_CHUNK_BYTES)
                if not buf:
                    break
                fdst.write(buf)
                copied += len(buf)
                if test_hook_after_bytes is not None:
                    test_hook_after_bytes(copied, dst_tmp)
                if rate_bps > 0:
                    expected_elapsed = copied / rate_bps
                    actual_elapsed = time.monotonic() - t_start
                    if expected_elapsed > actual_elapsed:
                        time.sleep(min(0.25, expected_elapsed - actual_elapsed))
            fdst.flush()
            os.fsync(fdst.fileno())

        # Integrity check 1: temp destination exact size
        tmp_st = os.stat(dst_tmp, follow_symlinks=False)
        if int(tmp_st.st_size) != int(expected_size):
            raise IOError(f"Ukuran salinan tidak cocok ({tmp_st.st_size} != {expected_size}).")

        # Integrity check 2: source did not mutate during copy
        src_st_after = os.stat(src_abs, follow_symlinks=False)
        after_mtime_ns = int(getattr(src_st_after, "st_mtime_ns", int(src_st_after.st_mtime * 1e9)))
        if int(src_st_after.st_size) != int(expected_size) or after_mtime_ns != int(expected_mtime_ns):
            raise IOError("File sumber berubah saat disalin; dibatalkan untuk mencegah korupsi.")

        try:
            shutil.copystat(src_abs, dst_tmp)
        except OSError:
            pass

        # Atomic replace on destination filesystem
        os.replace(dst_tmp, dst_final)
        replaced = True
    finally:
        if not replaced and os.path.exists(dst_tmp):
            try:
                os.remove(dst_tmp)
            except OSError:
                pass


def _cleanup_empty_subdirs_safe(source_abs: str) -> int:
    """Removes strictly empty non-symlink subdirectories inside source_abs. Root is NEVER removed."""
    removed = 0
    if not os.path.isdir(source_abs) or os.path.islink(source_abs):
        return 0
    for root, dirs, _ in os.walk(source_abs, topdown=False, followlinks=False):
        if os.path.realpath(root) == os.path.realpath(source_abs):
            continue
        if os.path.islink(root):
            continue
        if not _is_strictly_inside(root, source_abs):
            continue
        try:
            if not os.listdir(root):
                os.rmdir(root)
                removed += 1
        except OSError:
            pass
    return removed


def _record_run_result(
    user_id: int,
    *,
    started_at: int,
    finished_at: int,
    status: str,
    moved_count: int,
    replaced_count: int,
    skipped_count: int,
    deferred_count: int,
    bytes_moved: int,
    summary: str,
    error: str,
    db_path: str,
) -> None:
    with get_db(db_path) as conn:
        conn.execute(
            """
            UPDATE music_automove_rules
            SET last_run_at = ?, last_status = ?, last_summary = ?,
                last_moved_count = ?, last_replaced_count = ?,
                last_skipped_count = ?, last_bytes = ?, last_error = ?
            WHERE user_id = ?
            """,
            (
                finished_at, status, summary, moved_count, replaced_count,
                skipped_count, bytes_moved, error, int(user_id),
            ),
        )
        if status != "idle":
            conn.execute(
                """
                INSERT INTO music_automove_logs (
                    user_id, started_at, finished_at, status,
                    moved_count, replaced_count, skipped_count, deferred_count,
                    bytes_moved, summary, error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(user_id), started_at, finished_at, status,
                    moved_count, replaced_count, skipped_count, deferred_count,
                    bytes_moved, summary, error,
                ),
            )
            conn.execute(
                """
                DELETE FROM music_automove_logs
                WHERE user_id = ? AND id NOT IN (
                    SELECT id FROM music_automove_logs WHERE user_id = ? ORDER BY id DESC LIMIT ?
                )
                """,
                (int(user_id), int(user_id), MAX_LOGS_PER_USER),
            )


def _emit_user_notif(user_id: int, title: str, message: str, variant: str, db_path: str) -> None:
    try:
        from app.routers import notifications as notif_mod
        notif_mod.emit_notification(
            int(user_id),
            title=title,
            message=message,
            variant=variant,
            category="storage",
            dedupe_key=f"music-automove:{user_id}:{variant}",
            action={"view": "music"},
            reset_read_on_dup=True,
            db_path=db_path,
        )
    except Exception as exc:
        logger.debug(f"[music-automove] notification skipped: {exc}")


def execute_automove_rule(
    user_id: int,
    *,
    storage_root: Optional[str] = None,
    db_path: Optional[str] = None,
    settle_seconds: float = DEFAULT_SETTLE_SEC,
    min_free_bytes: int = DEFAULT_MIN_FREE_BYTES,
    now_ts: Optional[float] = None,
    notify: bool = True,
    test_hook_after_bytes: Optional[Callable[[int, str], None]] = None,
) -> Dict[str, Any]:
    """Executes one account's Auto-Move rule safely with locking, fast-skip, and atomic move."""
    s_root = storage_root or _current_storage_dir()
    t_db = db_path or _current_db_path()
    init_automove_tables(t_db)

    with _STATE_LOCK:
        if user_id in _USER_RUNNING:
            return {"status": "busy", "moved_count": 0, "replaced_count": 0, "skipped_count": 0, "summary": "Already running"}
        lock = _USER_RUN_LOCKS.setdefault(int(user_id), threading.Lock())
        if not lock.acquire(blocking=False):
            return {"status": "busy", "moved_count": 0, "replaced_count": 0, "skipped_count": 0, "summary": "Already running"}
        _USER_RUNNING.add(int(user_id))

    started_at = int(now_ts if now_ts is not None else time.time())
    moved_count = 0
    replaced_count = 0
    skipped_count = 0
    deferred_count = 0
    bytes_moved = 0
    last_err = ""
    status = "ok"
    summary = ""

    try:
        rule = get_rule_for_user(user_id, db_path=t_db)
        src_rel = str(rule.get("source_path") or "").strip()
        dst_rel = str(rule.get("dest_path") or "").strip()
        if not src_rel or not dst_rel:
            status = "skipped"
            summary = "Rule paths not configured"
            return {"status": status, "moved_count": 0, "replaced_count": 0, "skipped_count": 0, "summary": summary}

        user_rec = get_user_by_id(int(user_id), db_path=t_db)
        if not user_rec:
            status = "skipped"
            summary = "Account no longer exists"
            return {"status": status, "moved_count": 0, "replaced_count": 0, "skipped_count": 0, "summary": summary}
        if not _is_admin_rec(user_rec):
            try:
                _assert_user_can_write_rel(user_rec, src_rel, s_root, t_db)
                _assert_user_can_write_rel(user_rec, dst_rel, s_root, t_db)
            except HTTPException as exc:
                status = "error"
                last_err = str(exc.detail)
                summary = last_err
                if notify:
                    _emit_user_notif(user_id, "Auto-Move Paused (Access Denied)", last_err, "warn", t_db)
                return {
                    "status": status,
                    "moved_count": 0,
                    "replaced_count": 0,
                    "skipped_count": 0,
                    "deferred_count": 0,
                    "bytes_moved": 0,
                    "summary": summary,
                    "error": last_err,
                }

        _, src_abs = _resolve_safe_abs(s_root, src_rel)
        _, dst_abs = _resolve_safe_abs(s_root, dst_rel)
        if _paths_overlap(src_rel, dst_rel):
            raise ValueError("Source dan Destination saling overlap.")

        if not os.path.isdir(src_abs):
            summary = "Source folder empty or missing"
            status = "idle"
            return {"status": status, "moved_count": 0, "replaced_count": 0, "skipped_count": 0, "deferred_count": 0, "bytes_moved": 0, "summary": summary}

        eff_now = float(now_ts if now_ts is not None else time.time())
        candidates, deferred_count, skipped_symlinks = _scan_settled_candidates(
            src_abs,
            settle_seconds=settle_seconds,
            now_ts=eff_now,
        )

        # Fast-skip: do NOT touch destination HDD when nothing is ready
        if not candidates:
            parts = ["Nothing ready to move"]
            if deferred_count > 0:
                parts.append(f"{deferred_count} folder(s) settling")
            if skipped_symlinks > 0:
                parts.append(f"{skipped_symlinks} symlink(s) ignored")
            summary = ", ".join(parts)
            status = "idle"
            return {
                "status": status,
                "moved_count": 0,
                "replaced_count": 0,
                "skipped_count": 0,
                "deferred_count": deferred_count,
                "bytes_moved": 0,
                "summary": summary,
            }

        # Pre-flight free space check on destination mount
        total_batch_bytes = sum(int(c["size"]) for c in candidates)
        anchor = _find_free_space_anchor(dst_abs)
        usage = shutil.disk_usage(anchor)
        required = total_batch_bytes + max(0, int(min_free_bytes))
        if int(usage.free) < required:
            status = "error"
            last_err = (
                f"Low HDD free space ({_format_bytes_human(usage.free)} free, "
                f"need {_format_bytes_human(required)})."
            )
            summary = last_err
            if notify:
                _emit_user_notif(user_id, "Auto-Move Paused (Low Space)", last_err, "warn", t_db)
            return {
                "status": status,
                "moved_count": 0,
                "replaced_count": 0,
                "skipped_count": 0,
                "deferred_count": deferred_count,
                "bytes_moved": 0,
                "summary": summary,
                "error": last_err,
            }

        conflict_mode = str(rule.get("conflict_mode") or "replace_always")
        bandwidth_mbps = int(rule.get("bandwidth_mbps") if rule.get("bandwidth_mbps") is not None else 40)
        errors: List[str] = []

        for item in candidates:
            item_src = item["abs"]
            item_rel = item["rel"]
            item_size = int(item["size"])
            item_mtime = float(item["mtime"])
            item_mtime_ns = int(item["mtime_ns"])

            if not _is_strictly_inside(item_src, src_abs) or os.path.islink(item_src):
                skipped_count += 1
                continue

            dst_final = os.path.normpath(os.path.join(dst_abs, *item_rel.split("/")))
            if os.path.commonpath([os.path.realpath(dst_abs), os.path.abspath(dst_final)]) != os.path.realpath(dst_abs):
                skipped_count += 1
                continue

            existed = os.path.exists(dst_final)
            if existed:
                if os.path.isdir(dst_final) or os.path.islink(dst_final):
                    skipped_count += 1
                    continue
                if conflict_mode == "skip_existing":
                    skipped_count += 1
                    continue
                if conflict_mode == "replace_if_better":
                    try:
                        dst_st = os.stat(dst_final, follow_symlinks=False)
                        if item_size <= int(dst_st.st_size) and item_mtime <= float(dst_st.st_mtime):
                            skipped_count += 1
                            continue
                    except OSError:
                        pass

            try:
                _copy_and_verify_atomic(
                    item_src,
                    dst_final,
                    source_abs=src_abs,
                    dest_abs=dst_abs,
                    expected_size=item_size,
                    expected_mtime_ns=item_mtime_ns,
                    bandwidth_mbps=bandwidth_mbps,
                    test_hook_after_bytes=test_hook_after_bytes,
                )
                # Final safety gate before unlinking source file
                if _is_strictly_inside(item_src, src_abs) and not os.path.islink(item_src) and os.path.isfile(item_src):
                    os.remove(item_src)
                if existed:
                    replaced_count += 1
                else:
                    moved_count += 1
                bytes_moved += item_size
            except Exception as exc:
                errors.append(f"{item['name']}: {exc}")
                logger.warning(f"[music-automove] failed moving {item_rel} for user={user_id}: {exc}")

        _cleanup_empty_subdirs_safe(src_abs)

        parts = []
        total_ok = moved_count + replaced_count
        if total_ok > 0:
            parts.append(f"{total_ok} moved ({_format_bytes_human(bytes_moved)})")
        if replaced_count > 0:
            parts.append(f"{replaced_count} replaced")
        if skipped_count > 0:
            parts.append(f"{skipped_count} skipped")
        if deferred_count > 0:
            parts.append(f"{deferred_count} folder(s) settling")
        if errors:
            status = "error" if total_ok == 0 else "partial"
            last_err = errors[0]
            parts.append(f"{len(errors)} error(s)")
        else:
            status = "ok"
        summary = ", ".join(parts) if parts else "No files moved"

        if total_ok > 0:
            try:
                from app.routers.storage import invalidate_disk_usage_cache
                invalidate_disk_usage_cache()
            except Exception:
                pass
            if notify:
                _emit_user_notif(user_id, "Auto-Move Music", summary, "ok" if not errors else "warn", t_db)
        elif errors and notify:
            _emit_user_notif(user_id, "Auto-Move Music Error", last_err, "err", t_db)

        return {
            "status": status,
            "moved_count": moved_count,
            "replaced_count": replaced_count,
            "skipped_count": skipped_count,
            "deferred_count": deferred_count,
            "bytes_moved": bytes_moved,
            "summary": summary,
            "error": last_err,
        }
    except Exception as exc:
        status = "error"
        last_err = str(exc)
        summary = last_err
        logger.error(f"[music-automove] fatal error user={user_id}: {exc}")
        if notify:
            _emit_user_notif(user_id, "Auto-Move Music Error", last_err, "err", t_db)
        return {
            "status": "error",
            "moved_count": moved_count,
            "replaced_count": replaced_count,
            "skipped_count": skipped_count,
            "deferred_count": deferred_count,
            "bytes_moved": bytes_moved,
            "summary": summary,
            "error": last_err,
        }
    finally:
        finished_at = int(now_ts if now_ts is not None else time.time())
        try:
            _record_run_result(
                user_id,
                started_at=started_at,
                finished_at=finished_at,
                status=status,
                moved_count=moved_count,
                replaced_count=replaced_count,
                skipped_count=skipped_count,
                deferred_count=deferred_count,
                bytes_moved=bytes_moved,
                summary=summary or status,
                error=last_err,
                db_path=t_db,
            )
        except Exception as exc:
            logger.debug(f"[music-automove] log persist failed: {exc}")
        with _STATE_LOCK:
            _USER_RUNNING.discard(int(user_id))
            lk = _USER_RUN_LOCKS.get(int(user_id))
            if lk and lk.locked():
                try:
                    lk.release()
                except RuntimeError:
                    pass


def _scheduler_loop() -> None:
    while not _STOP_SCHEDULER.is_set():
        try:
            t_db = _current_db_path()
            if t_db and os.path.exists(t_db):
                init_automove_tables(t_db)
                max_p = get_max_parallel_jobs(t_db)
                now_sec = int(time.time())
                due_users: List[int] = []
                for rule in list_all_rules(t_db):
                    if not rule.get("enabled"):
                        continue
                    uid = int(rule["user_id"])
                    with _STATE_LOCK:
                        if uid in _USER_RUNNING:
                            continue
                    iv_sec = max(5, int(rule.get("interval_minutes") or 15)) * 60
                    last_at = int(rule.get("last_run_at") or 0)
                    if (now_sec - last_at) >= iv_sec:
                        due_users.append(uid)

                with _STATE_LOCK:
                    avail = max(0, max_p - len(_USER_RUNNING))
                for uid in due_users[:avail]:
                    t = threading.Thread(
                        target=execute_automove_rule,
                        kwargs={"user_id": uid, "notify": True},
                        daemon=True,
                        name=f"automove-u{uid}",
                    )
                    t.start()
        except Exception as exc:
            logger.debug(f"[music-automove] scheduler tick error: {exc}")
        _STOP_SCHEDULER.wait(timeout=SCHEDULER_TICK_SEC)


def start_automove_scheduler() -> None:
    global _SCHEDULER_THREAD
    _STOP_SCHEDULER.clear()
    if _SCHEDULER_THREAD and _SCHEDULER_THREAD.is_alive():
        return
    _SCHEDULER_THREAD = threading.Thread(
        target=_scheduler_loop,
        daemon=True,
        name="music-automove-scheduler",
    )
    _SCHEDULER_THREAD.start()


def stop_automove_scheduler() -> None:
    _STOP_SCHEDULER.set()


class AutoMoveRuleRequest(BaseModel):
    target_user_id: Optional[int] = None
    enabled: bool = False
    source_path: str = ""
    dest_path: str = ""
    interval_minutes: int = 15
    conflict_mode: str = "replace_always"
    bandwidth_mbps: int = 40


class AutoMoveRunRequest(BaseModel):
    target_user_id: Optional[int] = None


class AutoMoveGlobalConfigRequest(BaseModel):
    max_parallel_jobs: int = 1


def _assert_user_can_write_rel(user_rec: Dict[str, Any], rel_path: str, storage_root: str, db_path: str) -> None:
    if not rel_path:
        return
    from app.routers.storage import resolve_effective_path_permission
    allowed = _parse_allowed_disks(user_rec.get("allowed_disks"))
    perm = resolve_effective_path_permission(rel_path, user_rec, allowed, False, db_path=db_path)
    if perm.get("level") not in ("system_admin", "owner", "administrator"):
        raise HTTPException(
            status_code=403,
            detail=f"Tidak memiliki izin tulis pada folder '{rel_path}'.",
        )


@router.get("/status")
def get_automove_status(
    target_user_id: Optional[int] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    is_admin = _is_admin_rec(user_rec)
    caller_uid = int(user_rec["id"])
    eff_uid = int(target_user_id) if (is_admin and target_user_id is not None) else caller_uid
    t_db = _current_db_path()
    init_automove_tables(t_db)

    with _STATE_LOCK:
        running_set = set(_USER_RUNNING)

    payload: Dict[str, Any] = {
        "ok": True,
        "is_admin": is_admin,
        "active_user_id": eff_uid,
        "is_running": eff_uid in running_set,
        "max_parallel_jobs": get_max_parallel_jobs(t_db),
        "rule": get_rule_for_user(eff_uid, db_path=t_db),
        "logs": get_logs_for_user(eff_uid, limit=10, db_path=t_db),
    }
    if is_admin:
        all_u = []
        try:
            for u in list_all_users(db_path=t_db):
                all_u.append({
                    "id": int(u["id"]),
                    "username": str(u.get("username") or ""),
                    "role": str(u.get("role") or "user"),
                })
        except Exception:
            pass
        u_map = {u["id"]: u["username"] for u in all_u}
        rules = list_all_rules(db_path=t_db)
        for r in rules:
            r["username"] = u_map.get(r["user_id"], f"user#{r['user_id']}")
            r["is_running"] = r["user_id"] in running_set
        payload["users"] = all_u
        payload["all_rules"] = rules
    return payload


@router.put("/rule")
def save_automove_rule(
    req: AutoMoveRuleRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    is_admin = _is_admin_rec(user_rec)
    caller_uid = int(user_rec["id"])
    eff_uid = int(req.target_user_id) if (req.target_user_id is not None) else caller_uid
    if eff_uid != caller_uid and not is_admin:
        raise HTTPException(status_code=403, detail="Hanya Admin yang dapat mengubah rule akun lain.")

    t_db = _current_db_path()
    s_root = _current_storage_dir()
    if eff_uid != caller_uid:
        target_rec = get_user_by_id(eff_uid, db_path=t_db)
        if not target_rec:
            raise HTTPException(status_code=404, detail="Akun target tidak ditemukan.")

    try:
        clean_src = _norm_rel(req.source_path)
        clean_dst = _norm_rel(req.dest_path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    if not is_admin:
        _assert_user_can_write_rel(user_rec, clean_src, s_root, t_db)
        _assert_user_can_write_rel(user_rec, clean_dst, s_root, t_db)

    try:
        rule = upsert_rule(
            eff_uid,
            enabled=bool(req.enabled),
            source_path=clean_src,
            dest_path=clean_dst,
            interval_minutes=int(req.interval_minutes or 15),
            conflict_mode=str(req.conflict_mode or "replace_always"),
            bandwidth_mbps=int(req.bandwidth_mbps if req.bandwidth_mbps is not None else 40),
            updated_by=str(user_rec.get("username") or ""),
            storage_root=s_root,
            db_path=t_db,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    return {"ok": True, "rule": rule}


@router.post("/run")
def run_automove_now(
    req: AutoMoveRunRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    is_admin = _is_admin_rec(user_rec)
    caller_uid = int(user_rec["id"])
    eff_uid = int(req.target_user_id) if (req.target_user_id is not None) else caller_uid
    if eff_uid != caller_uid and not is_admin:
        raise HTTPException(status_code=403, detail="Hanya Admin yang dapat menjalankan rule akun lain.")

    t_db = _current_db_path()
    rule = get_rule_for_user(eff_uid, db_path=t_db)
    if not rule.get("source_path") or not rule.get("dest_path"):
        raise HTTPException(status_code=400, detail="Isi Source dan Destination terlebih dahulu.")

    with _STATE_LOCK:
        if eff_uid in _USER_RUNNING:
            return {"ok": True, "started": False, "is_running": True, "message": "Auto-Move is already running."}

    t = threading.Thread(
        target=execute_automove_rule,
        kwargs={"user_id": eff_uid, "notify": True},
        daemon=True,
        name=f"automove-manual-u{eff_uid}",
    )
    t.start()
    return {"ok": True, "started": True, "is_running": True, "target_user_id": eff_uid}


@router.put("/global-config")
def update_automove_global_config(
    req: AutoMoveGlobalConfigRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    if not _is_admin_rec(user_rec):
        raise HTTPException(status_code=403, detail="Hanya Admin yang dapat mengubah batas paralel server.")
    val = set_max_parallel_jobs(int(req.max_parallel_jobs or 1), db_path=_current_db_path())
    return {"ok": True, "max_parallel_jobs": val}
