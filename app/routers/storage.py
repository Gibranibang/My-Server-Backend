"""
Storage & Directory Browsing Router for MyServer Native Backend
Provides remote folder exploration and directory creation for Remote Folder Picker UI.
"""

import asyncio
import calendar
import concurrent.futures
import email.utils
import gc
import io
import os
import json
import queue
import random
import re
import secrets
import shutil
import struct
import sys
import tempfile
import zipfile
import threading
import time
import mimetypes
import hashlib
import html
import subprocess
import urllib.parse
import uuid
try:
    import pillow_heif
    pillow_heif.register_heif_opener()
except Exception:  # pragma: no cover
    pillow_heif = None

_HEIF_EXTS = {".heic", ".heif", ".hif"}
_HEIF_INSTALL_LOCK = threading.Lock()
_HEIF_INSTALL_ATTEMPTED = False


def _ensure_heif_support() -> bool:
    """Pastikan pillow-heif terdaftar; jika belum ada di container OTA lama, pasang sekali secara otomatis."""
    global pillow_heif, _HEIF_INSTALL_ATTEMPTED
    if pillow_heif is not None:
        return True
    try:
        import pillow_heif as _ph  # type: ignore
        _ph.register_heif_opener()
        pillow_heif = _ph
        return True
    except Exception:
        pass
    with _HEIF_INSTALL_LOCK:
        if pillow_heif is not None:
            return True
        if _HEIF_INSTALL_ATTEMPTED:
            return False
        _HEIF_INSTALL_ATTEMPTED = True
        if (
            os.environ.get("MYSERVER_DISABLE_AUTO_PIP", "").strip() == "1"
            or "unittest" in sys.modules
            or "pytest" in sys.modules
        ):
            return False
        try:
            subprocess.run(
                [sys.executable, "-m", "pip", "install", "--no-cache-dir", "--quiet", "pillow-heif>=0.16.0"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=45.0,
                check=False,
            )
            import pillow_heif as _ph2  # type: ignore
            _ph2.register_heif_opener()
            pillow_heif = _ph2
            return True
        except Exception as exc:
            logger.warning(f"Auto-install pillow-heif gagal: {exc}")
            return False
try:
    import aiofiles
except ImportError:  # pragma: no cover
    aiofiles = None
from datetime import datetime, timedelta, timezone
from typing import Optional, List, Dict, Any, Union, Tuple, Set
import logging
logger = logging.getLogger(__name__)
try:
    from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, File, UploadFile, Form
    from fastapi.responses import StreamingResponse, FileResponse, HTMLResponse
except ImportError:
    Depends = lambda fn=None: fn

    class APIRouter:
        def __init__(self, *a, **k): pass
        def __getattr__(self, name): return lambda *a, **k: (lambda f: f)

    from app.auth import HTTPException
    Header = Query = lambda default=None, **kw: default
    File = Form = lambda default=None, **kw: default
    Request = UploadFile = object

    class _FallbackResponse:
        def __init__(self, content=None, status_code=200, headers=None, media_type=None, path=None):
            self.content = content
            self.body = content.encode("utf-8") if isinstance(content, str) else content
            self.status_code = status_code
            self.headers = headers or {}
            self.media_type = media_type
            self.path = path

    Response = StreamingResponse = FileResponse = HTMLResponse = _FallbackResponse

import app.config
from app.config import STORAGE_DIR, TEMP_DIR, DATA_DIR, DB_PATH, is_admin_username
from app.auth import (
    create_stream_token,
    enforce_rate_limit,
    find_active_sse_desktop_target,
    get_current_user,
    list_active_sse_desktop_targets,
    list_grouped_sse_desktop_targets,
    publish_realtime_event,
    update_sse_desktop_cross_open,
    verify_active_jwt_user,
)
from app.models import BaseModel, Field
from app.models import (
    StorageBrowseFilesResponse, StorageDiskItem, StorageDisksResponse, DiskEntry,
    CloudAccountItemResponse, CloudAccountListResponse, CloudAccountConnectRequest,
    PublicShareCreateRequest, PublicShareSettingsRequest,
    InternalShareCreateRequest, InternalShareUpdateRequest, RenameRequest,
    GalleryConfigRequest, GalleryFavoriteRequest, BatchDownloadRequest,
    ArchiveExtractRequest, ArchiveCompressRequest,
)
from app.database import (
    log_activity, track_session, get_active_sessions, get_activity_logs, get_db,
    create_or_update_cloud_account, get_cloud_accounts_by_user, get_cloud_account_by_id,
    delete_cloud_account, get_or_create_user, get_user_by_id, get_user_by_username, normalize_user_role,
    get_user_preference, set_user_preference, list_all_gallery_folders,
    get_media_metadata_batch, upsert_media_metadata_batch,
    get_media_metadata_extended_batch, upsert_media_metadata_extended_batch,
    get_media_metadata_rich_batch, upsert_media_metadata_rich_batch,
    get_media_metadata_index_stats,
    toggle_media_favorite, get_user_favorite_paths,
    move_media_metadata_and_favorites, remove_media_metadata_and_favorites,
    move_music_library_paths, remove_music_library_paths,
    create_public_share, get_public_share, list_public_shares, revoke_public_share,
    get_public_base_url, set_public_base_url, get_system_setting, set_system_setting,
    upsert_internal_share, update_internal_share_role, get_internal_share_by_id,
    list_internal_shares_for_path, list_internal_shares_for_grantee, delete_internal_share,
    delete_internal_shares_under_path, list_share_account_candidates,
    record_internal_share_upload, get_internal_upload_owner, list_internal_owned_paths_in_dir,
    is_internal_dir_fully_owned_by_user, remove_internal_upload_records, move_internal_upload_records,
    move_share_target_paths,
)
from app.services.smb_manager import (
    _UPLOAD_RENAME_LOCK,
    build_content_disposition,
    build_stream_security_headers,
    is_fuse_or_remote_mount,
    is_storage_path_forbidden,
    render_media_player_html,
    resolve_non_colliding_target,
    resolve_safe_storage_target,
)

router = APIRouter(prefix="/api/v1/storage", tags=["Storage & Folder Picker"])

DISK_USAGE_CACHE_TTL_SEC = 12.0
DISK_USAGE_FUSE_CACHE_TTL_SEC = 60.0
DISK_USAGE_PROBE_TIMEOUT_SEC = 2.5
SCANDIR_FUSE_TIMEOUT_SEC = 15.0
SCANDIR_FUSE_CACHE_TTL_SEC = 30.0
_DISK_USAGE_CACHE_LOCK = threading.Lock()
_DISK_USAGE_CACHE: Dict[str, Tuple[int, int, int, float]] = {}
_DISK_USAGE_INFLIGHT: Dict[str, threading.Thread] = {}
_FUSE_SCANDIR_CACHE_LOCK = threading.Lock()
_FUSE_SCANDIR_CACHE: Dict[Tuple[str, bool], Tuple[List[Dict[str, Any]], float]] = {}
_FUSE_SCANDIR_EXECUTOR = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="fuse-scandir")
THUMB_CACHE_MAX_BYTES = max(
    1024 * 1024,
    int(os.getenv("MYSERVER_THUMB_CACHE_MAX_BYTES", str(2 * 1024 * 1024 * 1024))),
)
THUMB_CACHE_TARGET_RATIO = 0.85
THUMB_CACHE_ALLOWED_GB = (1, 2, 5, 10, 25, 100)
THUMB_PREWARM_QUEUE_MAX = 12000
_THUMB_PREVIEW_SKIP_EXTS = {".gif", ".svg"}
_THUMB_SEMAPHORE = threading.BoundedSemaphore(2)
_THUMB_PRUNE_LOCK = threading.Lock()
_THUMB_LAST_PRUNE_TS = 0.0
_THUMB_ACL_CACHE_LOCK = threading.Lock()
_THUMB_ACL_CACHE: Dict[Tuple[str, bool, str], Tuple[bool, float]] = {}
_GALLERY_SCAN_CACHE_LOCK = threading.Lock()
_GALLERY_SCAN_CACHE: Dict[Tuple[str, ...], Tuple[List[Dict[str, Any]], float]] = {}
_THUMB_PREWARM_LOCK = threading.Lock()
_THUMB_PREWARM_QUEUE: "queue.Queue[Tuple[str, str, int]]" = queue.Queue(maxsize=THUMB_PREWARM_QUEUE_MAX)
_THUMB_PREWARM_PENDING: Set[Tuple[str, int]] = set()
_THUMB_PREWARM_THREAD: Optional[threading.Thread] = None
_THUMB_PREWARM_RUNNING = False
_THUMB_PREWARM_PROCESSED = 0
_THUMB_PREWARM_SESSION_TOTAL = 0
_META_PREWARM_LOCK = threading.Lock()
_META_PREWARM_QUEUE: "queue.Queue[Tuple[str, str, bool, int, int, Optional[int]]]" = queue.Queue(maxsize=THUMB_PREWARM_QUEUE_MAX)
_META_PREWARM_PENDING: Set[str] = set()
_META_PREWARM_THREAD: Optional[threading.Thread] = None
_META_PREWARM_RUNNING = False
_META_PREWARM_PROCESSED = 0
_META_PREWARM_SESSION_TOTAL = 0
_VALID_THUMB_IMG_EXTS = {
    ".jpg", ".jpeg", ".jpe", ".jfif", ".png", ".webp", ".bmp", ".gif", ".ico",
    ".tiff", ".tif", ".avif", ".heic", ".heif", ".hif", ".jxl", ".jp2", ".j2k",
    ".psd", ".tga", ".dds", ".dng", ".raw", ".cr2", ".cr3", ".nef", ".arw",
    ".orf", ".rw2", ".raf", ".pef", ".srw",
}
_VALID_THUMB_VIDEO_EXTS = {
    ".mp4", ".m4v", ".mkv", ".webm", ".mov", ".avi", ".ts", ".m2ts", ".mts",
    ".3gp", ".3g2", ".flv", ".f4v", ".wmv", ".asf", ".mpg", ".mpeg", ".mpe",
    ".mpv", ".ogv", ".vob", ".rm", ".rmvb", ".divx", ".xvid", ".mxf",
}
_VALID_THUMB_AUDIO_EXTS = {
    ".mp3", ".flac", ".m4a", ".m4b", ".m4p", ".mp4a", ".aac", ".ogg", ".oga",
    ".opus", ".wma", ".wav", ".aif", ".aiff", ".alac", ".wv", ".ape",
}
_VALID_THUMB_APK_EXTS = {".apk"}
_AUDIO_COVER_SIDECARS = (
    "cover.jpg", "cover.jpeg", "cover.png", "cover.webp",
    "folder.jpg", "folder.jpeg", "folder.png", "folder.webp",
    "album.jpg", "album.jpeg", "album.png", "front.jpg", "artwork.jpg",
)
_MAX_EMBEDDED_ART_BYTES = 12 * 1024 * 1024
_STORAGE_JOBS_LOCK = threading.Lock()
_STORAGE_JOBS: Dict[str, Dict[str, Any]] = {}
_STORAGE_CHUNK_UPLOAD_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
STREAM_CHUNK_SIZE = 128 * 1024
FADVISE_WINDOW_BYTES = 2 * 1024 * 1024
OPEN_ENDED_RANGE_MAX_BYTES = max(1, int(os.getenv("MYSERVER_STREAM_RANGE_MAX_MB", "4"))) * 1024 * 1024


def _fadvise_dontneed(fd: int, offset: int, length: int) -> None:
    """Lepaskan Linux kernel page cache setelah chunk selesai dikirim agar RAM tidak menumpuk."""
    fn = getattr(os, "posix_fadvise", None)
    flag = getattr(os, "POSIX_FADV_DONTNEED", None)
    if fn is None or flag is None or length <= 0:
        return
    try:
        fn(fd, max(0, int(offset)), int(length), flag)
    except OSError:
        pass


def invalidate_scandir_cache(path: Optional[str] = None) -> None:
    """Invalidate cached FUSE directory listings (all or by canonical path)."""
    with _FUSE_SCANDIR_CACHE_LOCK:
        if path is None:
            _FUSE_SCANDIR_CACHE.clear()
        else:
            real_p = os.path.realpath(path)
            for key in [k for k in _FUSE_SCANDIR_CACHE if k[0] == real_p]:
                _FUSE_SCANDIR_CACHE.pop(key, None)


def _scandir_bounded(target_dir: str, include_stat: bool = False, timeout_sec: float = SCANDIR_FUSE_TIMEOUT_SEC) -> List[Dict[str, Any]]:
    """Membaca direktori secara aman dengan batas waktu & cache saat target berada di mount FUSE/remote."""
    def _collect() -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        with os.scandir(target_dir) as it:
            for entry in it:
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                    size = 0
                    mtime = 0
                    if include_stat:
                        try:
                            st = entry.stat(follow_symlinks=False)
                            size = 0 if is_dir else int(st.st_size)
                            mtime = int(st.st_mtime)
                        except Exception:
                            pass
                    rows.append({
                        "name": entry.name,
                        "is_dir": is_dir,
                        "size": size,
                        "mtime": mtime,
                    })
                except Exception:
                    continue
        return rows

    if not is_fuse_or_remote_mount(target_dir):
        return _collect()

    real_dir = os.path.realpath(target_dir)
    cache_key = (real_dir, bool(include_stat))
    now_ts = time.monotonic()
    with _FUSE_SCANDIR_CACHE_LOCK:
        cached = _FUSE_SCANDIR_CACHE.get(cache_key)
        if cached and (now_ts - cached[1]) < SCANDIR_FUSE_CACHE_TTL_SEC:
            return [dict(r) for r in cached[0]]

    fut = _FUSE_SCANDIR_EXECUTOR.submit(_collect)

    def _cache_when_done(done_fut: concurrent.futures.Future) -> None:
        try:
            res_rows = done_fut.result()
            with _FUSE_SCANDIR_CACHE_LOCK:
                _FUSE_SCANDIR_CACHE[cache_key] = ([dict(r) for r in res_rows], time.monotonic())
        except Exception:
            pass

    fut.add_done_callback(_cache_when_done)
    try:
        rows = fut.result(timeout=max(0.5, float(timeout_sec)))
        with _FUSE_SCANDIR_CACHE_LOCK:
            _FUSE_SCANDIR_CACHE[cache_key] = ([dict(r) for r in rows], time.monotonic())
        return rows
    except concurrent.futures.TimeoutError as exc:
        raise TimeoutError(f"Pembacaan direktori '{target_dir}' timeout (>{timeout_sec}s).") from exc


def invalidate_gallery_scan_cache() -> None:
    """Bersihkan cache hasil pemindaian direktori Gallery saat berkas berubah."""
    with _GALLERY_SCAN_CACHE_LOCK:
        _GALLERY_SCAN_CACHE.clear()


def invalidate_disk_usage_cache(path: Optional[str] = None) -> None:
    """Invalidate cached shutil.disk_usage(), FUSE scandir, and Gallery scan entries."""
    with _DISK_USAGE_CACHE_LOCK:
        if path is None:
            _DISK_USAGE_CACHE.clear()
        else:
            _DISK_USAGE_CACHE.pop(os.path.realpath(path), None)
    invalidate_scandir_cache(path)
    invalidate_gallery_scan_cache()


def _get_cached_disk_usage(path: str, ttl_sec: float = DISK_USAGE_CACHE_TTL_SEC) -> Tuple[int, int, int]:
    """Return cached (total, used, free) byte tuple keyed strictly by os.path.realpath(path) with timeout guard."""
    canon = os.path.realpath(path)
    effective_ttl = (
        DISK_USAGE_FUSE_CACHE_TTL_SEC
        if ttl_sec == DISK_USAGE_CACHE_TTL_SEC and is_fuse_or_remote_mount(canon)
        else ttl_sec
    )
    now_mono = time.monotonic()
    stale_entry: Optional[Tuple[int, int, int]] = None
    existing_thread: Optional[threading.Thread] = None
    with _DISK_USAGE_CACHE_LOCK:
        entry = _DISK_USAGE_CACHE.get(canon)
        if entry is not None:
            stale_entry = (entry[0], entry[1], entry[2])
            if (now_mono - entry[3]) < effective_ttl:
                return stale_entry
        cand_thread = _DISK_USAGE_INFLIGHT.get(canon)
        if cand_thread is not None and cand_thread.is_alive():
            existing_thread = cand_thread

    if existing_thread is not None:
        existing_thread.join(timeout=DISK_USAGE_PROBE_TIMEOUT_SEC)
        with _DISK_USAGE_CACHE_LOCK:
            refreshed = _DISK_USAGE_CACHE.get(canon)
            if refreshed is not None:
                return (refreshed[0], refreshed[1], refreshed[2])
        return stale_entry if stale_entry is not None else (0, 0, 0)

    result_box: Dict[str, Any] = {}

    def _probe() -> None:
        try:
            usage = shutil.disk_usage(path)
            vals = (int(usage.total), int(usage.used), int(usage.free))
            result_box["vals"] = vals
            # Warm cache even if caller already returned on timeout so next poll succeeds immediately.
            with _DISK_USAGE_CACHE_LOCK:
                _DISK_USAGE_CACHE[canon] = (vals[0], vals[1], vals[2], time.monotonic())
        except Exception as exc:
            result_box["err"] = exc
        finally:
            with _DISK_USAGE_CACHE_LOCK:
                if _DISK_USAGE_INFLIGHT.get(canon) is threading.current_thread():
                    _DISK_USAGE_INFLIGHT.pop(canon, None)

    t = threading.Thread(target=_probe, daemon=True)
    with _DISK_USAGE_CACHE_LOCK:
        _DISK_USAGE_INFLIGHT[canon] = t
    t.start()
    t.join(timeout=DISK_USAGE_PROBE_TIMEOUT_SEC)
    if t.is_alive() or "err" in result_box or "vals" not in result_box:
        return stale_entry if stale_entry is not None else (0, 0, 0)

    return result_box["vals"]


def _storage_dir() -> str:
    return str(getattr(app.config, "STORAGE_DIR", STORAGE_DIR))


def _data_dir() -> str:
    return str(getattr(app.config, "DATA_DIR", DATA_DIR))


def _temp_dir() -> str:
    cfg_temp = getattr(app.config, "TEMP_DIR", None)
    if cfg_temp and cfg_temp != TEMP_DIR:
        return str(cfg_temp)
    data_d = _data_dir()
    if data_d != DATA_DIR:
        return os.path.join(data_d, "temp_chunks")
    return str(TEMP_DIR)


def _db_path() -> str:
    return str(getattr(app.config, "DB_PATH", DB_PATH))


def _resolve_storage_or_400(storage_root: str, raw_rel: Optional[str]) -> Tuple[str, str]:
    try:
        return resolve_safe_storage_target(storage_root, raw_rel)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


class MkdirRequest(BaseModel):
    path: str
    username: Optional[str] = None


def is_forbidden_for_user(
    rel_path: str,
    username: Optional[str],
    allowed_disks: Optional[list] = None,
    is_admin: bool = False,
) -> bool:
    """Memeriksa apakah jalur mencoba mengakses namespace user lain yang privat atau disk yang tidak diizinkan di ZimaOS."""
    return is_storage_path_forbidden(rel_path, username, allowed_disks, is_admin=is_admin)


def _parse_allowed_disks_value(raw: Any) -> List[str]:
    if raw is None:
        return []
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip()]
        except Exception:
            return [x.strip() for x in raw.split(",") if x.strip()]
    return []


def _resolve_authenticated_acl(
    current_user: Any,
    username: Optional[str],
    allowed_disks: Optional[str],
    allow_stream_scope: bool = False,
    target_path: Optional[str] = None,
) -> Tuple[str, Optional[List[str]], bool]:
    """
    Menentukan identitas efektif, allowed_disks, dan status admin secara fail-closed & anti-spoofing:
    - Bila current_user berupa payload dict JWT (FastAPI DI): akun aktif, role & allowed_disks wajib ada di SQLite.
    - Bila current_user bukan dict (pemanggilan langsung dari unit test Python): fallback kompatibel ke argumen.
    """
    username = username if isinstance(username, str) else None
    allowed_disks = allowed_disks if isinstance(allowed_disks, str) else None
    if isinstance(current_user, dict):
        user_rec = verify_active_jwt_user(
            current_user,
            allow_stream_scope=allow_stream_scope,
            target_path=target_path,
        )
        jwt_user = str(user_rec.get("username") or "").strip().lower()
        caller_role = normalize_user_role(user_rec.get("role"))
        caller_is_admin = bool(caller_role in ("admin", "root") or is_admin_username(jwt_user))

        if caller_is_admin and username and username.strip():
            eff_user = username.strip()
            if eff_user.lower() == jwt_user:
                eff_is_admin = True
                target_rec = user_rec
            else:
                target_rec = get_user_by_username(eff_user)
                target_role = normalize_user_role(target_rec.get("role") if target_rec else None)
                eff_is_admin = bool(target_role in ("admin", "root") or is_admin_username(eff_user))
        else:
            eff_user = jwt_user
            eff_is_admin = caller_is_admin
            target_rec = user_rec

        if not eff_is_admin:
            if caller_is_admin and allowed_disks:
                allowed_list = [x.strip() for x in allowed_disks.split(",") if x.strip()]
            else:
                raw = target_rec.get("allowed_disks", "[]") if target_rec else "[]"
                allowed_list = _parse_allowed_disks_value(raw)
        else:
            raw_admin_disks = target_rec.get("allowed_disks", "[]") if target_rec else "[]"
            parsed_admin_disks = _parse_allowed_disks_value(raw_admin_disks)
            allowed_list = parsed_admin_disks if parsed_admin_disks else None
        return eff_user, allowed_list, eff_is_admin

    # Fallback kompatibilitas pemanggilan langsung dari Python unit test (tanpa DI FastAPI)
    safe_user = username.strip() if username else "admin"
    user_rec_direct = None
    try:
        user_rec_direct = get_user_by_username(safe_user) if safe_user else None
    except Exception:
        user_rec_direct = None
    direct_role = str((user_rec_direct.get("role") if user_rec_direct else None) or "").strip().lower()
    is_admin = bool(
        not safe_user
        or is_admin_username(safe_user)
        or direct_role in ("admin", "root")
    )
    allowed_list = [x.strip() for x in allowed_disks.split(",") if x.strip()] if allowed_disks else None
    if allowed_list is None and not is_admin and user_rec_direct and user_rec_direct.get("allowed_disks"):
        parsed = _parse_allowed_disks_value(user_rec_direct.get("allowed_disks"))
        if parsed:
            allowed_list = parsed
    return safe_user, allowed_list, is_admin


def _resolve_caller_user_record(
    current_user: Any,
    eff_user: str,
    db_path: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Resolve active SQLite user record for eff_user (works for both FastAPI JWT dicts and unit test direct calls)."""
    resolved_db = db_path or _db_path()
    if eff_user:
        try:
            rec = get_user_by_username(eff_user, db_path=resolved_db)
            if rec is not None:
                return rec
        except Exception:
            pass
    if isinstance(current_user, dict):
        uid = current_user.get("uid") or current_user.get("user_id")
        if uid is not None:
            try:
                rec = get_user_by_id(int(uid), db_path=resolved_db)
                if rec is not None:
                    return rec
            except Exception:
                pass
    return None


_INTERNAL_ROLE_RANKS: Dict[str, int] = {
    "viewer": 1,
    "editor": 2,
    "administrator": 3,
}


def resolve_effective_path_permission(
    rel_path: str,
    user_rec: Optional[Dict[str, Any]],
    allowed_list: Optional[List[str]],
    is_admin: bool,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Resolve effective permission for rel_path in strict precedence order:
    1. system_admin (is_admin=True)
    2. owner (not is_forbidden_for_user on allowed_list)
    3. highest active internal_shares grant (viewer < editor < administrator) where grantor still retains authority.
    """
    clean_rel = str(rel_path or "").strip().replace("\\", "/").strip("/")
    if "\x00" in clean_rel:
        return {"level": "none", "via": "none", "grant": None, "is_share_root": False}
    parts = [p for p in clean_rel.split("/") if p and p != "."]
    if any(p == ".." for p in parts):
        return {"level": "none", "via": "none", "grant": None, "is_share_root": False}
    norm_rel = "/".join(parts)

    eff_user = str((user_rec or {}).get("username") or "").strip().lower()
    if is_admin:
        is_trash_root = norm_rel == ".trash" or norm_rel.startswith(".trash/")
        if not allowed_list or not norm_rel or is_trash_root:
            return {"level": "system_admin", "via": "admin", "grant": None, "is_share_root": False}
        root_norm = parts[0].lower().replace(" ", "_")
        allowed_norms = {
            str(a).lower().replace("/media/", "").replace("/data/", "").strip("/").replace(" ", "_").split("/")[0]
            for a in allowed_list
            if str(a).strip()
        }
        in_scoped_pc_backups = root_norm == "pc_backups" and "pc_backups" not in allowed_norms
        if not in_scoped_pc_backups and not is_forbidden_for_user(norm_rel, eff_user, allowed_list, is_admin=True):
            return {"level": "system_admin", "via": "admin", "grant": None, "is_share_root": False}

    if norm_rel and eff_user and not is_forbidden_for_user(norm_rel, eff_user, allowed_list, is_admin=False):
        return {"level": "owner", "via": "disk", "grant": None, "is_share_root": False}

    uid = (user_rec or {}).get("id")
    if norm_rel and uid is not None:
        resolved_db = db_path or _db_path()
        try:
            grants = list_internal_shares_for_grantee(int(uid), db_path=resolved_db)
        except Exception:
            grants = []
        best_grant: Optional[Dict[str, Any]] = None
        best_rank = 0
        best_tp_len = -1
        for g in grants:
            tp = str(g.get("target_path") or "").strip().replace("\\", "/").strip("/")
            if not tp:
                continue
            is_dir_grant = bool(g.get("is_dir"))
            if not (norm_rel == tp or (is_dir_grant and norm_rel.startswith(tp + "/"))):
                continue
            role = str(g.get("role") or "viewer").strip().lower()
            rank = _INTERNAL_ROLE_RANKS.get(role, 0)
            if rank <= 0:
                continue

            # Verify grantor still exists and retains authority on target_path
            owner_rec = None
            owner_uname = str(g.get("owner_username") or "").strip()
            if owner_uname:
                owner_rec = get_user_by_username(owner_uname, db_path=resolved_db)
            if owner_rec is None and g.get("owner_user_id") is not None:
                owner_rec = get_user_by_id(int(g["owner_user_id"]), db_path=resolved_db)
            if owner_rec is None:
                continue
            owner_uname_eff = str(owner_rec.get("username") or "").strip()
            owner_role = normalize_user_role(owner_rec.get("role"))
            owner_is_admin = bool(owner_role in ("admin", "root") or is_admin_username(owner_uname_eff))
            owner_disks = _parse_allowed_disks_value(owner_rec.get("allowed_disks", "[]"))
            if is_forbidden_for_user(tp, owner_uname_eff, owner_disks, is_admin=owner_is_admin):
                continue

            if rank > best_rank or (rank == best_rank and len(tp) > best_tp_len):
                best_grant = g
                best_rank = rank
                best_tp_len = len(tp)

        if best_grant is not None:
            best_tp = str(best_grant.get("target_path") or "").strip().replace("\\", "/").strip("/")
            return {
                "level": str(best_grant.get("role") or "viewer").strip().lower(),
                "via": "internal_share",
                "grant": best_grant,
                "is_share_root": (norm_rel == best_tp),
            }

    return {"level": "none", "via": "none", "grant": None, "is_share_root": False}


def _is_trash_rel(rel_path: str) -> bool:
    norm = str(rel_path or "").strip().replace("\\", "/").strip("/")
    return norm == ".trash" or norm.startswith(".trash/")


def _is_protected_trash_meta_rel(rel_path: str) -> bool:
    norm = str(rel_path or "").strip().replace("\\", "/").strip("/")
    if not norm:
        return False
    parts = [p for p in norm.split("/") if p and p != "."]
    if not parts:
        return False
    if parts[-1].lower() == ".trash_meta.json":
        return True
    return len(parts) >= 2 and parts[0].lower() == ".trash" and parts[1].lower() == ".trash_meta.json"


def _trash_top_entry_name(rel_path: str) -> Optional[str]:
    norm = str(rel_path or "").strip().replace("\\", "/").strip("/")
    if not norm.startswith(".trash/"):
        return None
    rest = norm[len(".trash/"):]
    top = rest.split("/", 1)[0].strip()
    return top or None


def _can_access_trash_entry(
    storage_root: str,
    canonical_rel: str,
    eff_user: str,
    is_admin: bool,
    meta: Optional[Dict[str, Dict[str, Any]]] = None,
) -> bool:
    top_entry = _trash_top_entry_name(canonical_rel)
    if top_entry == ".trash_meta.json":
        return False
    if is_admin:
        return True
    if not top_entry:
        return False
    trash_meta = meta if meta is not None else _load_trash_meta(storage_root)
    deleted_by = str((trash_meta.get(top_entry) or {}).get("deleted_by") or "").strip().lower()
    clean_u = str(eff_user or "").strip().lower()
    return bool(clean_u and deleted_by and deleted_by == clean_u)


def _resolve_clipboard_owner(current_user: Any) -> Tuple[str, bool]:
    if isinstance(current_user, dict):
        user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
        uid = int(user_rec.get("id") or 0)
        uname = str(user_rec.get("username") or "").strip().lower()
        role = normalize_user_role(user_rec.get("role"))
        caller_is_admin = bool(role in ("admin", "root") or is_admin_username(uname))
        return f"u:{uid}", caller_is_admin
    return "u:0", True


def _resolve_simple_user(
    current_user: Any,
    username: Optional[str],
    default_user: str = "admin",
) -> Tuple[str, bool]:
    if isinstance(current_user, dict):
        u_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
        jwt_user = str(u_rec.get("username") or "").strip().lower()
        role = normalize_user_role(u_rec.get("role"))
        caller_is_admin = bool(role in ("admin", "root") or is_admin_username(jwt_user))
        if caller_is_admin and username and username.strip():
            return username.strip(), caller_is_admin
        return jwt_user, caller_is_admin
    safe_u = username.strip() if username else default_user
    return safe_u, bool(not safe_u or is_admin_username(safe_u))


@router.get("/disks", response_model=StorageDisksResponse)
def get_storage_disks(
    username: Optional[str] = Query(default=None),
    allowed_disks: Optional[str] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """
    Mengembalikan daftar mount storage/partisi fisik & virtual dan status izin akses akun (Role-Based ACL).
    """
    safe_user, allowed_list, is_admin = _resolve_authenticated_acl(current_user, username, allowed_disks)

    disks: List[StorageDiskItem] = []
    seen_names = set()

    target_storage = _storage_dir()
    os.makedirs(target_storage, exist_ok=True)

    # 1. Pindai subdirektori langsung di dalam target_storage (partisi / storage pool lokal)
    try:
        for entry in os.scandir(target_storage):
            if entry.is_dir():
                if entry.name in (".trash", ".myserver-backup", ".myserver_thumbs"):
                    continue
                sub_rel = entry.name
                is_accessible = not is_forbidden_for_user(sub_rel, safe_user, allowed_list, is_admin=is_admin)

                if not is_accessible:
                    continue

                total_b, used_b, free_b = _get_cached_disk_usage(entry.path)
                is_remote = bool(is_fuse_or_remote_mount(os.path.realpath(entry.path)))

                disks.append(StorageDiskItem(
                    name=entry.name,
                    relative_path=sub_rel,
                    label=entry.name,
                    mount_point=entry.path,
                    total_bytes=total_b,
                    used_bytes=used_b,
                    free_bytes=free_b,
                    is_accessible=is_accessible,
                    is_remote=is_remote,
                ))
                seen_names.add(entry.name.lower())
    except Exception as e:
        logger.warning(f"Gagal memindai subdirektori storage: {e}")

    # 2. Jika tidak ada subdirektori atau disk sama sekali di target_storage, daftarkan sebagai root disk default (hanya untuk admin tanpa filter disk)
    if not disks and is_admin and not allowed_list:
        total_b, used_b, free_b = _get_cached_disk_usage(target_storage)
        is_remote = bool(is_fuse_or_remote_mount(os.path.realpath(target_storage)))

        disks.append(StorageDiskItem(
            name="Storage",
            relative_path="",
            label="Storage Utama",
            mount_point=os.path.abspath(target_storage),
            total_bytes=total_b,
            used_bytes=used_b,
            free_bytes=free_b,
            is_accessible=True,
            is_remote=is_remote,
        ))

    disks.sort(key=lambda d: d.name.lower())

    return StorageDisksResponse(
        disks=disks,
        total_disks=len(disks),
        username=safe_user,
        is_admin=is_admin
    )


# ==============================================================================
# CLOUD / GOOGLE DRIVE MULTI-ACCOUNT ENDPOINTS
# ==============================================================================

@router.get("/cloud-accounts", response_model=CloudAccountListResponse)
def get_cloud_accounts(
    username: Optional[str] = Query(default="admin"),
    provider: Optional[str] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Mengambil daftar akun cloud (Google Drive, OneDrive) yang tersimpan untuk user yang bersangkutan."""
    eff_user, _ = _resolve_simple_user(current_user, username, default_user="admin")
    u = get_user_by_username(eff_user)
    user_id = u["id"] if u else get_or_create_user(eff_user)
    accounts = get_cloud_accounts_by_user(user_id, provider=provider)
    
    items = [
        CloudAccountItemResponse(
            id=a["id"],
            user_id=a["user_id"],
            provider=a["provider"],
            email=a["email"],
            display_name=a.get("display_name"),
            quota_total=a.get("quota_total", 0),
            quota_used=a.get("quota_used", 0),
            status=a.get("status", "connected"),
            created_at=str(a.get("created_at") or ""),
            updated_at=str(a.get("updated_at") or "")
        )
        for a in accounts
    ]
    return CloudAccountListResponse(
        accounts=items,
        total_count=len(items),
        username=eff_user
    )


@router.post("/cloud-accounts", response_model=CloudAccountItemResponse)
def connect_cloud_account(
    req: CloudAccountConnectRequest,
    username: Optional[str] = Query(default="admin"),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Menyambungkan atau memperbarui akun Google Drive / Cloud storage untuk akun pengguna."""
    eff_user, _ = _resolve_simple_user(current_user, username, default_user="admin")
    u = get_user_by_username(eff_user)
    user_id = u["id"] if u else get_or_create_user(eff_user)
    
    account = create_or_update_cloud_account(
        user_id=user_id,
        email=req.email,
        provider=req.provider,
        display_name=req.display_name,
        access_token=req.access_token,
        refresh_token=req.refresh_token,
        token_expiry=req.token_expiry,
        quota_total=req.quota_total or 16106127360,
        quota_used=req.quota_used or 0,
        status="connected"
    )
    return CloudAccountItemResponse(
        id=account["id"],
        user_id=account["user_id"],
        provider=account["provider"],
        email=account["email"],
        display_name=account.get("display_name"),
        quota_total=account.get("quota_total", 0),
        quota_used=account.get("quota_used", 0),
        status=account.get("status", "connected"),
        created_at=str(account.get("created_at") or ""),
        updated_at=str(account.get("updated_at") or "")
    )


@router.delete("/cloud-accounts/{account_id}")
def remove_cloud_account(
    account_id: int,
    username: Optional[str] = Query(default="admin"),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Memutus koneksi akun cloud storage."""
    eff_user, caller_is_admin = _resolve_simple_user(current_user, username, default_user="admin")
    u = get_user_by_username(eff_user)
    user_id = u["id"] if u else None
    
    is_admin = bool(caller_is_admin or not eff_user or is_admin_username(eff_user) or (u and u.get("role") in ("admin", "root")))
    del_user_id = None if is_admin else user_id
    
    ok = delete_cloud_account(account_id, user_id=del_user_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Akun cloud tidak ditemukan atau tidak memiliki akses")
    return {"status": "success", "message": "Akun cloud berhasil diputus", "account_id": account_id}




@router.get("/browse")
def browse_storage(
    path: Optional[str] = Query(default=""),
    username: Optional[str] = Query(default=None),
    allowed_disks: Optional[str] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """
    Menjelajahi direktori folder & disk yang ada di server storage.
    Mendukung penjelajahan multi-disk dan proteksi isolasi multi-user berbasis API ZimaOS.
    """
    storage_root = _storage_dir()
    canonical_rel, target_dir = _resolve_storage_or_400(storage_root, path)
    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(current_user, username, allowed_disks)
    user_rec = _resolve_caller_user_record(current_user, eff_user)

    if canonical_rel:
        if canonical_rel.startswith(".trash/") and not _can_access_trash_entry(storage_root, canonical_rel, eff_user, is_admin):
            raise HTTPException(status_code=403, detail="Tidak diizinkan mengakses item Trash milik pengguna lain.")
        perm = resolve_effective_path_permission(canonical_rel, user_rec, allowed_list, is_admin)
        if perm["level"] == "none":
            raise HTTPException(status_code=403, detail="Tidak diizinkan mengakses direktori milik pengguna lain atau disk yang tidak diotorisasi.")
        if perm["via"] == "internal_share":
            if not os.path.exists(target_dir):
                raise HTTPException(status_code=404, detail="Direktori tidak ditemukan.")
            if not os.path.isdir(target_dir):
                raise HTTPException(status_code=400, detail="Target adalah berkas, bukan direktori.")
        else:
            os.makedirs(target_dir, exist_ok=True)
    else:
        if is_forbidden_for_user(canonical_rel, eff_user, allowed_list, is_admin=is_admin):
            raise HTTPException(status_code=403, detail="Tidak diizinkan mengakses direktori milik pengguna lain atau disk yang tidak diotorisasi.")
        perm = {"level": "system_admin" if is_admin else "owner", "via": "admin" if is_admin else "disk", "grant": None, "is_share_root": False}
        os.makedirs(target_dir, exist_ok=True)

    trash_meta = _load_trash_meta(storage_root) if canonical_rel == ".trash" else {}
    dirs = []
    try:
        for entry in _scandir_bounded(target_dir, include_stat=False):
            if entry["is_dir"]:
                if canonical_rel == ".trash" and entry["name"] == ".trash_meta.json":
                    continue
                raw_sub = f"{canonical_rel}/{entry['name']}" if canonical_rel else entry["name"]
                try:
                    sub_rel, _ = resolve_safe_storage_target(storage_root, raw_sub)
                except ValueError:
                    continue
                if canonical_rel == ".trash" and not is_admin and not _can_access_trash_entry(storage_root, sub_rel, eff_user, is_admin, meta=trash_meta):
                    continue
                if perm["via"] != "internal_share" and is_forbidden_for_user(sub_rel, eff_user, allowed_list, is_admin=is_admin):
                    continue
                dirs.append({
                    "name": entry["name"],
                    "relative_path": sub_rel
                })
    except TimeoutError as e:
        raise HTTPException(status_code=504, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Gagal membaca direktori: {e}")

    dirs.sort(key=lambda x: x["name"].lower())
    parent = os.path.dirname(canonical_rel).replace("\\", "/") if canonical_rel else ""

    return {
        "current_path": canonical_rel,
        "parent_path": parent,
        "directories": dirs
    }


@router.post("/mkdir")
def make_directory(
    req: MkdirRequest,
    username: Optional[str] = Query(default=None),
    allowed_disks: Optional[str] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Membuat direktori baru di dalam storage server dengan proteksi hak akses multi-user."""
    storage_root = _storage_dir()
    dir_name, target_dir = _resolve_storage_or_400(storage_root, req.path)
    if not dir_name:
        raise HTTPException(status_code=400, detail="Path direktori tidak boleh kosong")

    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(
        current_user, username or req.username, allowed_disks
    )
    if _is_protected_trash_meta_rel(dir_name) or (not is_admin and _is_trash_rel(dir_name)):
        raise HTTPException(status_code=403, detail="Tidak diizinkan membuat direktori di dalam Trash.")
    user_rec = _resolve_caller_user_record(current_user, eff_user)
    db_path = _db_path()
    perm = resolve_effective_path_permission(dir_name, user_rec, allowed_list, is_admin, db_path=db_path)
    if perm["level"] not in ("system_admin", "owner", "administrator", "editor"):
        raise HTTPException(status_code=403, detail="Tidak diizinkan membuat direktori di dalam ruang akun pengguna lain atau disk yang tidak diotorisasi.")

    if perm["level"] == "editor":
        parent_rel = os.path.dirname(dir_name).replace("\\", "/").strip("/")
        base_name = os.path.basename(dir_name)
        parent_abs = os.path.dirname(target_dir)
        os.makedirs(parent_abs, exist_ok=True)
        with _UPLOAD_RENAME_LOCK:
            saved_name, final_abs, renamed = resolve_non_colliding_target(parent_abs, base_name, is_dir=True)
            actual_rel = f"{parent_rel}/{saved_name}" if parent_rel else saved_name
            os.makedirs(final_abs, exist_ok=True)
        caller_uid = user_rec.get("id") if user_rec else None
        if caller_uid is not None:
            record_internal_share_upload(actual_rel, int(caller_uid), eff_user, is_dir=True, db_path=db_path)
        invalidate_disk_usage_cache()
        try:
            log_activity(None, None, "STORAGE_MKDIR", f"User '{eff_user or 'anonymous'}' membuat direktori '{actual_rel}'", {"path": actual_rel, "renamed": renamed})
        except Exception:
            pass
        return {"success": True, "created_path": actual_rel, "saved_name": saved_name, "renamed": renamed}

    os.makedirs(target_dir, exist_ok=True)
    invalidate_disk_usage_cache()
    try:
        log_activity(None, None, "STORAGE_MKDIR", f"User '{eff_user or 'anonymous'}' membuat direktori '{dir_name}'", {"path": dir_name})
    except Exception:
        pass
    return {"success": True, "created_path": dir_name}


@router.get("/browse-files", response_model=StorageBrowseFilesResponse)
def browse_files_and_folders(
    path: Optional[str] = Query(default=""),
    username: Optional[str] = Query(default=None),
    allowed_disks: Optional[str] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """
    Menjelajahi berkas dan folder (metadata lengkap: ukuran, ekstensi, mime_type, mtime) di server storage.
    Mendukung isolasi hak akses multi-user dan integrasi ZimaOS multi-disk.
    """
    storage_root = _storage_dir()
    canonical_rel, target_dir = _resolve_storage_or_400(storage_root, path)
    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(current_user, username, allowed_disks)
    user_rec = _resolve_caller_user_record(current_user, eff_user)
    db_path = _db_path()

    if canonical_rel:
        if canonical_rel.startswith(".trash/") and not _can_access_trash_entry(storage_root, canonical_rel, eff_user, is_admin):
            raise HTTPException(status_code=403, detail="Tidak diizinkan mengakses item Trash milik pengguna lain.")
        perm = resolve_effective_path_permission(canonical_rel, user_rec, allowed_list, is_admin, db_path=db_path)
        if perm["level"] == "none":
            raise HTTPException(status_code=403, detail="Tidak diizinkan mengakses direktori milik pengguna lain atau disk yang tidak diotorisasi.")
        if canonical_rel == ".trash" and perm["via"] != "internal_share":
            os.makedirs(target_dir, exist_ok=True)
        else:
            if not os.path.exists(target_dir):
                raise HTTPException(status_code=404, detail="Direktori tidak ditemukan.")
            if not os.path.isdir(target_dir):
                raise HTTPException(status_code=400, detail="Target adalah berkas, bukan direktori.")
    else:
        if is_forbidden_for_user(canonical_rel, eff_user, allowed_list, is_admin=is_admin):
            raise HTTPException(status_code=403, detail="Tidak diizinkan mengakses direktori milik pengguna lain atau disk yang tidak diotorisasi.")
        perm = {"level": "system_admin" if is_admin else "owner", "via": "admin" if is_admin else "disk", "grant": None, "is_share_root": False}
        os.makedirs(target_dir, exist_ok=True)

    caller_uid = user_rec.get("id") if user_rec else None
    owned_children = set()
    if perm["level"] == "editor" and caller_uid is not None:
        owned_children = list_internal_owned_paths_in_dir(canonical_rel, int(caller_uid), db_path=db_path)

    trash_meta = {}
    if canonical_rel == ".trash":
        trash_meta = _load_trash_meta(storage_root)

    items = []
    try:
        for entry in _scandir_bounded(target_dir, include_stat=True):
            if entry["name"] in (".myserver-backup", ".myserver_thumbs", ".trash_meta.json"):
                continue
            raw_sub = f"{canonical_rel}/{entry['name']}" if canonical_rel else entry["name"]
            try:
                sub_rel, _ = resolve_safe_storage_target(storage_root, raw_sub)
            except ValueError:
                continue
            if perm["via"] != "internal_share" and is_forbidden_for_user(sub_rel, eff_user, allowed_list, is_admin=is_admin):
                continue

            is_dir = entry["is_dir"]
            size = entry["size"]
            mtime = entry["mtime"]

            ext = "" if is_dir else os.path.splitext(entry["name"])[1].lower()
            mime_type = "inode/directory" if is_dir else (mimetypes.guess_type(entry["name"])[0] or "application/octet-stream")
            if perm["level"] in ("system_admin", "owner", "administrator"):
                can_delete = True
            elif perm["level"] == "editor":
                can_delete = sub_rel in owned_children
            else:
                can_delete = False

            row_obj = {
                "name": entry["name"],
                "relative_path": sub_rel,
                "is_dir": is_dir,
                "size": size,
                "mtime": mtime,
                "extension": ext,
                "mime_type": mime_type,
                "can_delete": can_delete,
            }
            if canonical_rel == ".trash":
                tmeta = trash_meta.get(entry["name"]) or {}
                deleted_by = str(tmeta.get("deleted_by") or "").strip().lower()
                orig_path = str(tmeta.get("original_path") or "").strip()
                if not is_admin:
                    owner_ok = bool(deleted_by and eff_user and deleted_by == eff_user.strip().lower())
                    if not owner_ok:
                        continue
                row_obj["is_trash_item"] = True
                if tmeta:
                    row_obj["original_path"] = orig_path
                    row_obj["original_name"] = tmeta.get("original_name", entry["name"])
                    row_obj["deleted_at"] = tmeta.get("deleted_at", mtime)
                    row_obj["deleted_by"] = tmeta.get("deleted_by", "")
            items.append(row_obj)
    except TimeoutError as e:
        raise HTTPException(status_code=504, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Gagal membaca direktori berkas: {e}")

    items.sort(key=lambda x: (not x["is_dir"], x["name"].lower()))
    parent = os.path.dirname(canonical_rel).replace("\\", "/") if canonical_rel else ""
    folders_count = sum(1 for x in items if x["is_dir"])
    files_count = len(items) - folders_count

    return {
        "current_path": canonical_rel,
        "parent_path": parent,
        "items": items,
        "total_count": len(items),
        "folders_count": folders_count,
        "files_count": files_count,
        "effective_role": perm["level"],
        "is_share_root": bool(perm.get("is_share_root")),
    }


def _parse_single_byte_range(
    range_header: str,
    file_size: int,
    max_open_ended_bytes: Optional[int] = None,
) -> Tuple[str, Optional[Tuple[int, int]]]:
    """
    Parser HTTP Range RFC 9110:
    Mengembalikan ('ok', (start, end)) | ('unsatisfiable', None) | ('ignore', None).
    Mendukung bytes=start-end (termasuk clamping end >= file_size), bytes=start- (dengan batas window opsional), dan suffix bytes=-N.
    """
    h_val = str(range_header or "").strip()
    if not h_val:
        return "ignore", None
    if not h_val.lower().startswith("bytes="):
        return "ignore", None
    range_spec = h_val[6:].strip()
    if not range_spec or "," in range_spec:
        return "ignore", None
    parts = range_spec.split("-")
    if len(parts) != 2:
        return "unsatisfiable", None
    start_str, end_str = parts[0].strip(), parts[1].strip()
    if file_size <= 0:
        return "unsatisfiable", None
    try:
        if not start_str and not end_str:
            return "unsatisfiable", None
        if not start_str:
            # Suffix range bytes=-N
            suffix_len = int(end_str)
            if suffix_len <= 0:
                return "unsatisfiable", None
            start = max(0, file_size - suffix_len)
            end = file_size - 1
            return "ok", (start, end)
        start = int(start_str)
        if end_str:
            end = int(end_str)
        elif max_open_ended_bytes and max_open_ended_bytes > 0:
            end = min(file_size - 1, start + int(max_open_ended_bytes) - 1)
        else:
            end = file_size - 1
        if start < 0 or start >= file_size:
            return "unsatisfiable", None
        if end < start:
            return "unsatisfiable", None
        end = min(end, file_size - 1)
        return "ok", (start, end)
    except ValueError:
        return "unsatisfiable", None


def _guess_media_mime(full_path: str) -> str:
    mime_type, _ = mimetypes.guess_type(full_path)
    if mime_type:
        return mime_type
    ext = os.path.splitext(full_path)[1].lower()
    ext_map = {
        ".mkv": "video/x-matroska",
        ".webm": "video/webm",
        ".mov": "video/quicktime",
        ".m4v": "video/x-m4v",
        ".3gp": "video/3gpp",
        ".3g2": "video/3gpp2",
        ".ts": "video/mp2t",
        ".m2ts": "video/mp2t",
        ".mts": "video/mp2t",
        ".flv": "video/x-flv",
        ".f4v": "video/x-f4v",
        ".wmv": "video/x-ms-wmv",
        ".asf": "video/x-ms-asf",
        ".ogv": "video/ogg",
        ".vob": "video/dvd",
        ".mpg": "video/mpeg",
        ".mpeg": "video/mpeg",
        ".mpe": "video/mpeg",
        ".mpv": "video/mpv",
        ".rm": "application/vnd.rn-realmedia",
        ".rmvb": "application/vnd.rn-realmedia-vbr",
        ".divx": "video/divx",
        ".xvid": "video/x-xvid",
        ".mxf": "application/mxf",
        ".flac": "audio/flac",
        ".m4a": "audio/mp4",
        ".m4b": "audio/mp4",
        ".m4p": "audio/mp4",
        ".aac": "audio/aac",
        ".opus": "audio/opus",
        ".oga": "audio/ogg",
        ".ogg": "audio/ogg",
        ".wav": "audio/wav",
        ".wma": "audio/x-ms-wma",
        ".alac": "audio/alac",
        ".aif": "audio/aiff",
        ".aiff": "audio/aiff",
        ".ape": "audio/x-ape",
        ".amr": "audio/amr",
        ".ac3": "audio/ac3",
        ".dts": "audio/vnd.dts",
        ".wv": "audio/x-wavpack",
        ".mka": "audio/x-matroska",
        ".mid": "audio/midi",
        ".midi": "audio/midi",
        ".caf": "audio/x-caf",
        ".dsf": "audio/x-dsf",
        ".heic": "image/heic",
        ".heif": "image/heif",
        ".hif": "image/heif",
        ".avif": "image/avif",
        ".webp": "image/webp",
        ".jxl": "image/jxl",
        ".jp2": "image/jp2",
        ".j2k": "image/jp2",
        ".jpe": "image/jpeg",
        ".jfif": "image/jpeg",
        ".tif": "image/tiff",
        ".tiff": "image/tiff",
        ".psd": "image/vnd.adobe.photoshop",
        ".tga": "image/x-tga",
        ".dds": "image/vnd.ms-dds",
        ".dng": "image/x-adobe-dng",
        ".raw": "image/x-raw",
        ".cr2": "image/x-canon-cr2",
        ".cr3": "image/x-canon-cr3",
        ".nef": "image/x-nikon-nef",
        ".arw": "image/x-sony-arw",
        ".orf": "image/x-olympus-orf",
        ".rw2": "image/x-panasonic-rw2",
        ".raf": "image/x-fuji-raf",
        ".pef": "image/x-pentax-pef",
        ".srw": "image/x-samsung-srw",
    }
    return ext_map.get(ext, "application/octet-stream")


def stream_file_range(
    full_path: str,
    range_header: Optional[str] = None,
    request_headers: Optional[Any] = None,
    method: str = "GET",
    inline: bool = False,
    request: Optional[Any] = None,
    cap_open_ended: bool = True,
):
    """Membangun StreamingResponse dengan HTTP Range 206, 416, ETag, Last-Modified, If-Range, HEAD, async streaming, dan pelepasan page cache."""
    st = os.stat(full_path)
    file_size = int(st.st_size)
    mtime_epoch = int(st.st_mtime)
    etag = f'"{file_size:x}-{mtime_epoch:x}"'
    last_modified = email.utils.formatdate(mtime_epoch, usegmt=True)
    mime_type = _guess_media_mime(full_path)

    sec_headers = build_stream_security_headers(full_path, inline=inline)
    base_cache_headers = {
        "Accept-Ranges": "bytes",
        "ETag": etag,
        "Last-Modified": last_modified,
        **sec_headers,
    }
    if mime_type.startswith("audio/") and "Cache-Control" not in base_cache_headers:
        base_cache_headers["Cache-Control"] = "private, max-age=300"
    head_only = str(method or "GET").strip().upper() == "HEAD"

    def _hdr_get(name: str) -> Optional[str]:
        if request_headers is None:
            return None
        getter = getattr(request_headers, "get", None)
        if callable(getter):
            return getter(name) or getter(name.lower())
        return None

    if_none_match = str(_hdr_get("if-none-match") or "").strip()
    if if_none_match and (if_none_match == "*" or etag in if_none_match):
        return StreamingResponse(iter(()), status_code=304, headers=base_cache_headers)

    if_range = str(_hdr_get("if-range") or "").strip()
    effective_range = range_header
    if if_range and effective_range:
        if if_range != etag and if_range != last_modified:
            effective_range = None

    use_async = StreamingResponse.__name__ != "_FallbackResponse"

    async def _is_client_gone() -> bool:
        if request is None:
            return False
        checker = getattr(request, "is_disconnected", None)
        if callable(checker):
            try:
                return bool(await checker())
            except Exception:
                return False
        return False

    def _sync_range_generator(start_pos: int, length: int):
        fadv_offset = start_pos
        fadv_bytes = 0
        with open(full_path, "rb") as f:
            fd = f.fileno()
            f.seek(start_pos)
            remaining = length
            try:
                while remaining > 0:
                    data = f.read(min(STREAM_CHUNK_SIZE, remaining))
                    if not data:
                        break
                    remaining -= len(data)
                    fadv_bytes += len(data)
                    if fadv_bytes >= FADVISE_WINDOW_BYTES:
                        _fadvise_dontneed(fd, fadv_offset, fadv_bytes)
                        fadv_offset += fadv_bytes
                        fadv_bytes = 0
                    yield data
            finally:
                if fadv_bytes > 0:
                    _fadvise_dontneed(fd, fadv_offset, fadv_bytes)

    async def _async_range_generator(start_pos: int, length: int):
        fadv_offset = start_pos
        fadv_bytes = 0
        remaining = length
        if aiofiles is not None:
            async with aiofiles.open(full_path, "rb") as f:
                fd = f.fileno()
                await f.seek(start_pos)
                try:
                    while remaining > 0:
                        if await _is_client_gone():
                            break
                        data = await f.read(min(STREAM_CHUNK_SIZE, remaining))
                        if not data:
                            break
                        remaining -= len(data)
                        fadv_bytes += len(data)
                        if fadv_bytes >= FADVISE_WINDOW_BYTES:
                            _fadvise_dontneed(fd, fadv_offset, fadv_bytes)
                            fadv_offset += fadv_bytes
                            fadv_bytes = 0
                        yield data
                finally:
                    if fadv_bytes > 0:
                        _fadvise_dontneed(fd, fadv_offset, fadv_bytes)
        else:
            f = await asyncio.to_thread(open, full_path, "rb")
            fd = f.fileno()
            try:
                await asyncio.to_thread(f.seek, start_pos)
                while remaining > 0:
                    if await _is_client_gone():
                        break
                    data = await asyncio.to_thread(f.read, min(STREAM_CHUNK_SIZE, remaining))
                    if not data:
                        break
                    remaining -= len(data)
                    fadv_bytes += len(data)
                    if fadv_bytes >= FADVISE_WINDOW_BYTES:
                        _fadvise_dontneed(fd, fadv_offset, fadv_bytes)
                        fadv_offset += fadv_bytes
                        fadv_bytes = 0
                    yield data
            finally:
                if fadv_bytes > 0:
                    _fadvise_dontneed(fd, fadv_offset, fadv_bytes)
                await asyncio.to_thread(f.close)

    if effective_range:
        range_cap = OPEN_ENDED_RANGE_MAX_BYTES if cap_open_ended else None
        kind, bounds = _parse_single_byte_range(effective_range, file_size, max_open_ended_bytes=range_cap)
        if kind == "unsatisfiable":
            return StreamingResponse(
                iter(()),
                status_code=416,
                headers={
                    "Content-Range": f"bytes */{file_size}",
                    "Accept-Ranges": "bytes",
                    "Content-Type": mime_type,
                    **sec_headers,
                },
            )
        if kind == "ok" and bounds is not None:
            start, end = bounds
            content_length = end - start + 1
            headers = {
                "Content-Range": f"bytes {start}-{end}/{file_size}",
                "Content-Length": str(content_length),
                "Content-Type": mime_type,
                **base_cache_headers,
            }
            if head_only:
                body_gen = iter(())
            elif use_async:
                body_gen = _async_range_generator(start, content_length)
            else:
                body_gen = _sync_range_generator(start, content_length)
            return StreamingResponse(body_gen, status_code=206, headers=headers)

    headers = {
        "Content-Length": str(file_size),
        "Content-Type": mime_type,
        **base_cache_headers,
    }
    if head_only:
        body_gen = iter(())
    elif use_async:
        body_gen = _async_range_generator(0, file_size)
    else:
        body_gen = _sync_range_generator(0, file_size)
    return StreamingResponse(body_gen, status_code=200, headers=headers)


@router.get("/stream")
@router.head("/stream")
def stream_media(
    request: Request,
    path: str = Query(...),
    username: Optional[str] = Query(default=None),
    allowed_disks: Optional[str] = Query(default=None),
    inline: bool = Query(default=False),
    full_range: bool = Query(default=False),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """
    Streaming HTTP Range 206 Partial Content untuk pemutaran video, audio, dan dokumen langsung dari server.
    Mendukung SEEK, ETag/If-Range, 416, serta metode HEAD.
    """
    storage_root = _storage_dir()
    canonical_rel, target_file = _resolve_storage_or_400(storage_root, path)
    if not canonical_rel:
        raise HTTPException(status_code=400, detail="Path tidak boleh kosong")

    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(
        current_user,
        username,
        allowed_disks,
        allow_stream_scope=True,
        target_path=canonical_rel,
    )
    if canonical_rel.startswith(".trash/") and not _can_access_trash_entry(storage_root, canonical_rel, eff_user, is_admin):
        raise HTTPException(status_code=403, detail="Tidak diizinkan mengakses item Trash milik pengguna lain.")
    user_rec = _resolve_caller_user_record(current_user, eff_user)
    perm = resolve_effective_path_permission(canonical_rel, user_rec, allowed_list, is_admin)
    if perm["level"] == "none":
        raise HTTPException(status_code=403, detail="Tidak diizinkan mengakses berkas dari direktori terlarang.")

    if not os.path.exists(target_file):
        raise HTTPException(status_code=404, detail="Berkas tidak ditemukan")
    if os.path.isdir(target_file):
        raise HTTPException(status_code=400, detail="Target adalah direktori, bukan berkas.")

    req_headers = getattr(request, "headers", None) if request is not None else None
    req_method = getattr(request, "method", "GET") if request is not None else "GET"
    range_header = req_headers.get("range") if req_headers is not None else None
    ua = str((req_headers.get("user-agent") if req_headers is not None else "") or "").lower()
    is_native_player = bool(full_range) or any(
        k in ua for k in ("exoplayer", "androidxmedia3", "myserverandroid-media3", "vlc", "mpv", "lavf")
    )
    session_id = (req_headers.get("x-session-id") if req_headers is not None else None) or f"sess_{abs(hash(target_file))}_{int(time.time() // 60)}"
    client_ip = request.client.host if (request is not None and request.client and request.client.host) else "unknown"
    try:
        if str(req_method).upper() != "HEAD":
            track_session(session_id, eff_user or "anonymous", canonical_rel, client_ip, session_type="stream")
            if not range_header or range_header.startswith("bytes=0-"):
                log_activity(None, None, "STORAGE_STREAM", f"User '{eff_user or 'anonymous'}' memutar stream '{os.path.basename(target_file)}'", {"path": canonical_rel, "ip": client_ip})
    except Exception:
        pass
    return stream_file_range(
        target_file,
        range_header,
        request_headers=req_headers,
        method=req_method,
        inline=inline,
        request=request,
        cap_open_ended=(not is_native_player),
    )


@router.get("/player", response_class=HTMLResponse)
def get_media_player(
    request: Request,
    path: str = Query(...),
    username: Optional[str] = Query(default=None),
    allowed_disks: Optional[str] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """
    Menyediakan UI Web Player modern (HTML5) yang seragam antara Browser dan Native Desktop App (Edge App Mode).
    Mendukung video, audio, gambar dengan keyboard shortcuts, range seeking, dan responsif.
    """
    storage_root = _storage_dir()
    canonical_rel, target_file = _resolve_storage_or_400(storage_root, path)
    if not canonical_rel:
        raise HTTPException(status_code=400, detail="Path tidak boleh kosong")

    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(current_user, username, allowed_disks)
    user_rec = _resolve_caller_user_record(current_user, eff_user)
    perm = resolve_effective_path_permission(canonical_rel, user_rec, allowed_list, is_admin)
    if perm["level"] == "none":
        raise HTTPException(status_code=403, detail="Tidak diizinkan mengakses berkas.")

    if not os.path.exists(target_file):
        raise HTTPException(status_code=404, detail="Berkas tidak ditemukan")
    if os.path.isdir(target_file):
        raise HTTPException(status_code=400, detail="Target adalah direktori, bukan berkas.")

    scoped_token = ""
    if isinstance(current_user, dict):
        uid_val = current_user.get("uid")
        tv_rec = user_rec
        if uid_val is None and eff_user:
            u_rec = get_user_by_username(eff_user)
            if u_rec:
                uid_val = u_rec.get("id")
                tv_rec = u_rec
        if eff_user and uid_val is not None:
            try:
                tv_val = int((tv_rec or {}).get("token_version") or current_user.get("tv") or 1)
                scoped_token = create_stream_token(
                    eff_user,
                    int(uid_val),
                    canonical_rel,
                    ttl_seconds=300,
                    token_version=tv_val,
                )
            except Exception:
                scoped_token = ""

    raw_token = scoped_token
    if not raw_token and isinstance(current_user, dict) and request is not None:
        qp = getattr(request, "query_params", None)
        if qp and hasattr(qp, "get"):
            raw_token = str(qp.get("token") or "").strip()
        if not raw_token:
            hdrs = getattr(request, "headers", None)
            if hdrs and hasattr(hdrs, "get"):
                auth_hdr = str(hdrs.get("authorization") or hdrs.get("Authorization") or "").strip()
                if auth_hdr.lower().startswith("bearer "):
                    raw_token = auth_hdr[7:].strip()

    filename = os.path.basename(target_file)
    stream_url = f"/api/v1/storage/stream?path={urllib.parse.quote(canonical_rel)}"
    download_url = f"/api/v1/storage/download?path={urllib.parse.quote(canonical_rel)}"
    if raw_token:
        tok_q = f"&token={urllib.parse.quote(raw_token)}"
        stream_url += tok_q
        download_url += tok_q

    html_content = render_media_player_html(filename, canonical_rel, stream_url, download_url)
    return HTMLResponse(content=html_content)


@router.get("/download")
@router.head("/download")
def download_file(
    path: str = Query(...),
    username: Optional[str] = Query(default=None),
    allowed_disks: Optional[str] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user),
    request: Request = None,
):
    """Mengunduh berkas langsung dari server storage tanpa kompresi ZIP."""
    storage_root = _storage_dir()
    canonical_rel, target_file = _resolve_storage_or_400(storage_root, path)
    if not canonical_rel:
        raise HTTPException(status_code=400, detail="Path tidak boleh kosong")

    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(
        current_user,
        username,
        allowed_disks,
        allow_stream_scope=True,
        target_path=canonical_rel,
    )
    if canonical_rel.startswith(".trash/") and not _can_access_trash_entry(storage_root, canonical_rel, eff_user, is_admin):
        raise HTTPException(status_code=403, detail="Tidak diizinkan mengunduh item Trash milik pengguna lain.")
    user_rec = _resolve_caller_user_record(current_user, eff_user)
    perm = resolve_effective_path_permission(canonical_rel, user_rec, allowed_list, is_admin)
    if perm["level"] == "none":
        raise HTTPException(status_code=403, detail="Tidak diizinkan mengunduh berkas dari direktori terlarang.")

    if not os.path.exists(target_file):
        raise HTTPException(status_code=404, detail="Berkas tidak ditemukan")
    if os.path.isdir(target_file):
        raise HTTPException(status_code=400, detail="Target adalah direktori, bukan berkas.")

    filename = os.path.basename(target_file)
    file_size = os.path.getsize(target_file)
    mime_type, _ = mimetypes.guess_type(target_file)
    mime_type = mime_type or "application/octet-stream"

    try:
        log_activity(None, None, "STORAGE_DOWNLOAD", f"User '{eff_user or 'anonymous'}' mengunduh '{filename}'", {"path": canonical_rel, "size": file_size})
    except Exception:
        pass

    async def file_streamer():
        fadv_offset = 0
        fadv_bytes = 0
        if aiofiles is not None:
            async with aiofiles.open(target_file, "rb") as f:
                fd = f.fileno()
                try:
                    while True:
                        if request is not None and callable(getattr(request, "is_disconnected", None)):
                            try:
                                if await request.is_disconnected():
                                    break
                            except Exception:
                                pass
                        chunk = await f.read(STREAM_CHUNK_SIZE)
                        if not chunk:
                            break
                        fadv_bytes += len(chunk)
                        if fadv_bytes >= FADVISE_WINDOW_BYTES:
                            _fadvise_dontneed(fd, fadv_offset, fadv_bytes)
                            fadv_offset += fadv_bytes
                            fadv_bytes = 0
                        yield chunk
                finally:
                    if fadv_bytes > 0:
                        _fadvise_dontneed(fd, fadv_offset, fadv_bytes)
        else:
            f = await asyncio.to_thread(open, target_file, "rb")
            fd = f.fileno()
            try:
                while True:
                    chunk = await asyncio.to_thread(f.read, STREAM_CHUNK_SIZE)
                    if not chunk:
                        break
                    fadv_bytes += len(chunk)
                    if fadv_bytes >= FADVISE_WINDOW_BYTES:
                        _fadvise_dontneed(fd, fadv_offset, fadv_bytes)
                        fadv_offset += fadv_bytes
                        fadv_bytes = 0
                    yield chunk
            finally:
                if fadv_bytes > 0:
                    _fadvise_dontneed(fd, fadv_offset, fadv_bytes)
                await asyncio.to_thread(f.close)

    def sync_file_streamer():
        fadv_offset = 0
        fadv_bytes = 0
        with open(target_file, "rb") as f:
            fd = f.fileno()
            try:
                while chunk := f.read(STREAM_CHUNK_SIZE):
                    fadv_bytes += len(chunk)
                    if fadv_bytes >= FADVISE_WINDOW_BYTES:
                        _fadvise_dontneed(fd, fadv_offset, fadv_bytes)
                        fadv_offset += fadv_bytes
                        fadv_bytes = 0
                    yield chunk
            finally:
                if fadv_bytes > 0:
                    _fadvise_dontneed(fd, fadv_offset, fadv_bytes)

    headers = {
        "Content-Disposition": build_content_disposition("attachment", filename),
        "Content-Length": str(file_size),
        "Content-Type": mime_type,
        "Accept-Ranges": "bytes",
        "X-Content-Type-Options": "nosniff",
    }
    head_only = request is not None and str(getattr(request, "method", "GET")).upper() == "HEAD"
    if head_only:
        body_stream = iter(())
    elif StreamingResponse.__name__ != "_FallbackResponse":
        body_stream = file_streamer()
    else:
        body_stream = sync_file_streamer()
    return StreamingResponse(body_stream, headers=headers)


@router.post("/upload")
async def upload_direct_file(
    file: UploadFile = File(...),
    path: Optional[str] = Form(default=None),
    path_param: Optional[str] = Query(default=None, alias="path"),
    filename: Optional[str] = Query(default=None),
    filename_form: Optional[str] = Form(default=None, alias="filename"),
    username: Optional[str] = Query(default=None),
    allowed_disks: Optional[str] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Mengunggah berkas langsung ke direktori storage secara non-blocking & atomik."""
    resolved_path = (path if path is not None else path_param) or ""
    storage_root = _storage_dir()
    canonical_rel, target_dir = _resolve_storage_or_400(storage_root, resolved_path)
    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(current_user, username, allowed_disks)
    user_rec = _resolve_caller_user_record(current_user, eff_user)
    db_path = _db_path()
    dir_perm = resolve_effective_path_permission(canonical_rel, user_rec, allowed_list, is_admin, db_path=db_path)
    if (not is_admin and not canonical_rel) or dir_perm["level"] not in ("system_admin", "owner", "administrator", "editor"):
        raise HTTPException(status_code=403, detail="Tidak diizinkan mengunggah berkas ke direktori terlarang.")

    chosen_name = filename or filename_form or getattr(file, "filename", "") or ""
    clean_filename = os.path.basename(chosen_name.strip().replace("\\", "/"))
    if not clean_filename or clean_filename in (".", ".."):
        raise HTTPException(status_code=400, detail="Nama berkas tidak valid")

    file_candidate_rel = f"{canonical_rel}/{clean_filename}" if canonical_rel else clean_filename
    actual_rel, target_file = _resolve_storage_or_400(storage_root, file_candidate_rel)
    if _is_protected_trash_meta_rel(actual_rel) or (not is_admin and (_is_trash_rel(canonical_rel) or _is_trash_rel(actual_rel))):
        raise HTTPException(status_code=403, detail="Tidak diizinkan mengunggah berkas ke dalam Trash.")
    file_perm = resolve_effective_path_permission(actual_rel, user_rec, allowed_list, is_admin, db_path=db_path)
    if (not is_admin and not actual_rel) or file_perm["level"] not in ("system_admin", "owner", "administrator", "editor"):
        raise HTTPException(status_code=403, detail="Tidak diizinkan mengunggah berkas ke direktori terlarang.")

    max_upload = int(getattr(app.config, "MAX_UPLOAD_SIZE_BYTES", 4096 * 1024 * 1024))
    tmp_file = f"{target_file}.tmp.{uuid.uuid4().hex[:8]}"
    await asyncio.to_thread(os.makedirs, target_dir, exist_ok=True)

    is_internal_editor = (dir_perm["level"] == "editor")
    saved_name = clean_filename
    renamed = False
    bytes_written = 0
    f_out = await asyncio.to_thread(open, tmp_file, "wb")
    try:
        while True:
            chunk = await file.read(256 * 1024)
            if not chunk:
                break
            bytes_written += len(chunk)
            if bytes_written > max_upload:
                raise HTTPException(
                    status_code=413,
                    detail=f"Ukuran unggahan melebihi batas maksimal ({max_upload // (1024 * 1024)} MB).",
                )
            await asyncio.to_thread(f_out.write, chunk)

        def _finalize_atomic():
            nonlocal saved_name, renamed, actual_rel, target_file
            f_out.flush()
            os.fsync(f_out.fileno())
            f_out.close()
            if is_internal_editor:
                with _UPLOAD_RENAME_LOCK:
                    saved_name, final_abs, renamed = resolve_non_colliding_target(
                        target_dir, clean_filename, is_dir=False
                    )
                    actual_rel = f"{canonical_rel}/{saved_name}" if canonical_rel else saved_name
                    target_file = final_abs
                    os.replace(tmp_file, final_abs)
            else:
                os.replace(tmp_file, target_file)

        await asyncio.to_thread(_finalize_atomic)
    except Exception:
        try:
            f_out.close()
        except Exception:
            pass
        if os.path.exists(tmp_file):
            try:
                await asyncio.to_thread(os.remove, tmp_file)
            except Exception:
                pass
        raise

    if is_internal_editor:
        caller_uid = user_rec.get("id") if user_rec else None
        if caller_uid is not None:
            await asyncio.to_thread(
                record_internal_share_upload,
                actual_rel,
                int(caller_uid),
                eff_user,
                False,
                db_path,
            )

    try:
        await asyncio.to_thread(
            log_activity,
            None,
            None,
            "STORAGE_UPLOAD",
            f"User '{eff_user or 'anonymous'}' mengunggah '{saved_name}'",
            {"path": actual_rel, "bytes": bytes_written, "renamed": renamed},
        )
    except Exception:
        pass

    invalidate_disk_usage_cache()
    _enqueue_file_prewarm_if_media(actual_rel, target_file)
    return {
        "success": True,
        "filename": saved_name,
        "saved_name": saved_name,
        "renamed": renamed,
        "bytes_written": bytes_written,
        "relative_path": actual_rel,
    }


@router.post("/upload-chunk")
async def upload_explorer_chunk(
    upload_id: str = Form(...),
    chunk_index: int = Form(...),
    total_chunks: int = Form(...),
    file: UploadFile = File(...),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Endpoint upload chunked untuk Web Explorer agar file besar tahan timeout Cloudflare/WAN."""
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    caller_uid = int((user_rec or {}).get("id") or 0)
    clean_uid = str(upload_id or "").strip()
    if not _STORAGE_CHUNK_UPLOAD_ID_RE.match(clean_uid):
        raise HTTPException(status_code=400, detail="Format upload_id tidak valid.")
    if total_chunks <= 0 or chunk_index < 0 or chunk_index >= total_chunks or total_chunks > 10000:
        raise HTTPException(status_code=400, detail="Indeks chunk tidak valid.")

    max_upload = int(getattr(app.config, "MAX_UPLOAD_SIZE_BYTES", 4096 * 1024 * 1024))
    chunk_dir = os.path.join(_temp_dir(), f"web_u{caller_uid}_{clean_uid}")
    chunk_path = os.path.join(chunk_dir, f"part_{chunk_index:06d}.tmp")
    stage_path = f"{chunk_path}.{uuid.uuid4().hex[:6]}"
    await asyncio.to_thread(os.makedirs, chunk_dir, exist_ok=True)
    current_name = f"part_{chunk_index:06d}.tmp"
    existing_staged_bytes = 0
    try:
        for entry in os.scandir(chunk_dir):
            if entry.is_file(follow_symlinks=False) and entry.name.startswith("part_") and entry.name.endswith(".tmp") and entry.name != current_name:
                try:
                    existing_staged_bytes += int(entry.stat(follow_symlinks=False).st_size)
                except OSError:
                    pass
    except OSError:
        pass
    bytes_written = 0
    fh = await asyncio.to_thread(open, stage_path, "wb")
    try:
        while True:
            part = await file.read(256 * 1024)
            if not part:
                break
            bytes_written += len(part)
            if (existing_staged_bytes + bytes_written) > max_upload:
                raise HTTPException(
                    status_code=413,
                    detail=f"Ukuran unggahan melebihi batas maksimal ({max_upload // (1024 * 1024)} MB).",
                )
            await asyncio.to_thread(fh.write, part)

        def _commit_chunk():
            fh.flush()
            os.fsync(fh.fileno())
            fh.close()
            os.replace(stage_path, chunk_path)

        await asyncio.to_thread(_commit_chunk)
    except Exception:
        try:
            fh.close()
        except Exception:
            pass
        if os.path.exists(stage_path):
            try:
                await asyncio.to_thread(os.remove, stage_path)
            except Exception:
                pass
        raise
    return {"success": True, "upload_id": clean_uid, "chunk_index": chunk_index, "bytes_written": bytes_written}


@router.post("/upload-commit")
def commit_explorer_chunked_upload(
    upload_id: str = Query(...),
    path: str = Query(default=""),
    filename: str = Query(...),
    total_chunks: int = Query(...),
    username: Optional[str] = Query(default=None),
    allowed_disks: Optional[str] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Menggabungkan seluruh chunk upload Web Explorer menjadi berkas atomik di storage."""
    clean_uid = str(upload_id or "").strip()
    if not _STORAGE_CHUNK_UPLOAD_ID_RE.match(clean_uid):
        raise HTTPException(status_code=400, detail="Format upload_id tidak valid.")
    if total_chunks <= 0 or total_chunks > 10000:
        raise HTTPException(status_code=400, detail="Jumlah chunk tidak valid.")
    storage_root = _storage_dir()
    canonical_rel, target_dir = _resolve_storage_or_400(storage_root, path)
    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(current_user, username, allowed_disks)
    user_rec = _resolve_caller_user_record(current_user, eff_user)
    if isinstance(current_user, dict):
        caller_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
        caller_uid = int((caller_rec or {}).get("id") or 0)
    else:
        caller_uid = int((user_rec or {}).get("id") or 0)
    db_path = _db_path()
    clean_filename = os.path.basename(filename.strip().replace("\\", "/"))
    if not clean_filename or clean_filename in (".", ".."):
        raise HTTPException(status_code=400, detail="Nama berkas tidak valid.")
    actual_rel, target_file = _resolve_storage_or_400(
        storage_root, f"{canonical_rel}/{clean_filename}" if canonical_rel else clean_filename
    )
    if _is_protected_trash_meta_rel(actual_rel) or (not is_admin and (_is_trash_rel(canonical_rel) or _is_trash_rel(actual_rel))):
        raise HTTPException(status_code=403, detail="Tidak diizinkan mengunggah berkas ke dalam Trash.")
    perm = resolve_effective_path_permission(actual_rel, user_rec, allowed_list, is_admin, db_path=db_path)
    if (not is_admin and not actual_rel) or perm["level"] not in ("system_admin", "owner", "administrator", "editor"):
        raise HTTPException(status_code=403, detail="Tidak diizinkan mengunggah ke direktori terlarang.")

    max_upload = int(getattr(app.config, "MAX_UPLOAD_SIZE_BYTES", 4096 * 1024 * 1024))
    chunk_dir = os.path.join(_temp_dir(), f"web_u{caller_uid}_{clean_uid}")
    staged_total = 0
    for idx in range(total_chunks):
        cpath = os.path.join(chunk_dir, f"part_{idx:06d}.tmp")
        if not os.path.isfile(cpath):
            raise HTTPException(status_code=400, detail=f"Potongan chunk ke-{idx} belum tersedia.")
        staged_total += int(os.path.getsize(cpath))
    if staged_total > max_upload:
        raise HTTPException(
            status_code=413,
            detail=f"Ukuran unggahan melebihi batas maksimal ({max_upload // (1024 * 1024)} MB).",
        )

    os.makedirs(target_dir, exist_ok=True)
    try:
        if shutil.disk_usage(target_dir).free < staged_total:
            raise HTTPException(status_code=507, detail="Ruang disk server tidak mencukupi untuk menggabungkan unggahan.")
    except HTTPException:
        raise
    except OSError:
        pass
    tmp_target = f"{target_file}.tmp.{uuid.uuid4().hex[:8]}"
    bytes_written = 0
    is_internal_editor = (perm["level"] == "editor")
    saved_name = clean_filename
    renamed = False
    try:
        with open(tmp_target, "wb") as f_out:
            for idx in range(total_chunks):
                with open(os.path.join(chunk_dir, f"part_{idx:06d}.tmp"), "rb") as f_in:
                    while buf := f_in.read(256 * 1024):
                        bytes_written += len(buf)
                        if bytes_written > max_upload:
                            raise HTTPException(
                                status_code=413,
                                detail=f"Ukuran unggahan melebihi batas maksimal ({max_upload // (1024 * 1024)} MB).",
                            )
                        f_out.write(buf)
            f_out.flush()
            os.fsync(f_out.fileno())
        if is_internal_editor:
            with _UPLOAD_RENAME_LOCK:
                saved_name, final_abs, renamed = resolve_non_colliding_target(
                    target_dir, clean_filename, is_dir=False
                )
                actual_rel = f"{canonical_rel}/{saved_name}" if canonical_rel else saved_name
                os.replace(tmp_target, final_abs)
        else:
            os.replace(tmp_target, target_file)
    except Exception:
        if os.path.exists(tmp_target):
            try:
                os.remove(tmp_target)
            except Exception:
                pass
        raise
    shutil.rmtree(chunk_dir, ignore_errors=True)
    if is_internal_editor:
        caller_uid = user_rec.get("id") if user_rec else None
        if caller_uid is not None:
            record_internal_share_upload(actual_rel, int(caller_uid), eff_user, is_dir=False, db_path=db_path)
    try:
        log_activity(None, None, "STORAGE_UPLOAD", f"User '{eff_user or 'anonymous'}' mengunggah (chunked) '{saved_name}'", {"path": actual_rel, "bytes": bytes_written, "renamed": renamed})
    except Exception:
        pass
    invalidate_disk_usage_cache()
    final_uploaded_abs = final_abs if is_internal_editor else target_file
    _enqueue_file_prewarm_if_media(actual_rel, final_uploaded_abs)
    return {"success": True, "filename": saved_name, "saved_name": saved_name, "renamed": renamed, "bytes_written": bytes_written, "relative_path": actual_rel}


@router.get("/activity-logs")
def get_storage_activity_logs(
    limit: int = Query(default=50, ge=1, le=500),
    username: Optional[str] = Query(default=None),
    action: Optional[str] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Mengambil riwayat log aktivitas dan operasi storage (upload, download, stream, dll)."""
    if isinstance(current_user, dict):
        eff_user, caller_is_admin = _resolve_simple_user(current_user, username, default_user="")
        query_user = username if (caller_is_admin and username is not None) else (None if caller_is_admin else eff_user)
    else:
        query_user = username
    logs = get_activity_logs(limit=limit, username=query_user, action=action)
    return {"logs": logs, "total": len(logs)}


@router.get("/sessions")
def get_storage_sessions(
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Mengambil daftar sesi aktif streaming dan akses berkas."""
    sessions = get_active_sessions()
    if isinstance(current_user, dict):
        eff_user, caller_is_admin = _resolve_simple_user(current_user, None, default_user="")
        if not caller_is_admin:
            sessions = [s for s in sessions if str(s.get("username") or "").strip().lower() == eff_user]
    return {"sessions": sessions, "active_count": len(sessions)}


@router.api_route("/cleanup-temp", methods=["GET", "POST"])
def cleanup_temp_storage(
    max_age_hours: float = Query(default=1.0, ge=0.01),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """
    Membersihkan berkas sementara, potongan chunk kadaluarsa (.part),
    dan sesi unggah terputus yang lebih tua dari batas jam yang ditentukan (default 1 jam).
    """
    if isinstance(current_user, dict):
        _, caller_is_admin = _resolve_simple_user(current_user, None, default_user="")
        if not caller_is_admin:
            raise HTTPException(status_code=403, detail="Hanya administrator yang diizinkan membersihkan cache sementara.")

    cutoff_time = time.time() - (max_age_hours * 3600)
    deleted_files = []
    freed_bytes = 0

    temp_root = _temp_dir()

    if os.path.exists(temp_root):
        for root, dirs, files in os.walk(temp_root, topdown=False):
            for f in files:
                fpath = os.path.join(root, f)
                try:
                    st = os.stat(fpath)
                    if st.st_mtime < cutoff_time:
                        fsize = st.st_size
                        os.remove(fpath)
                        deleted_files.append(f)
                        freed_bytes += fsize
                except Exception:
                    pass
            if root != temp_root:
                try:
                    if not os.listdir(root):
                        os.rmdir(root)
                except Exception:
                    pass

    # Potongan unggahan (.part) hanya dibuat di temp_root; jangan pernah melakukan os.walk()
    # terhadap storage_root karena share FUSE/cloud (mis. Google Drive ZimaOS) akan ter-crawl penuh
    # setiap 30 menit dan memicu rate-limit/freeze File Explorer.

    try:
        with get_db(_db_path()) as conn:
            conn.execute("""
                UPDATE upload_sessions 
                SET status = 'failed' 
                WHERE status IN ('pending', 'uploading') 
                AND strftime('%s', 'now') - strftime('%s', created_at) > ?
            """, (int(max_age_hours * 3600),))
    except Exception:
        pass

    try:
        log_activity(
            device_id=None,
            task_id=None,
            action="TEMP_CLEANUP",
            message=f"Pembersihan temp chunk: {len(deleted_files)} berkas dihapus ({freed_bytes} bytes dibebaskan).",
            details={"deleted_count": len(deleted_files), "freed_bytes": freed_bytes}
        )
    except Exception:
        pass

    invalidate_disk_usage_cache()
    return {
        "success": True,
        "total_deleted": len(deleted_files),
        "freed_bytes": freed_bytes,
        "deleted_files": deleted_files[:100]
    }


def _thumb_cache_dir() -> str:
    thumb_dir = os.path.join(_data_dir(), ".thumbnails")
    os.makedirs(thumb_dir, exist_ok=True)
    return thumb_dir


def _thumb_cache_key(canonical_rel: str, file_mtime: int, size: int) -> str:
    return hashlib.md5(f"v4_{canonical_rel}_{file_mtime}_{size}".encode("utf-8")).hexdigest()


def _find_cached_thumb(thumb_dir: str, cache_key: str) -> Optional[Tuple[str, str]]:
    for ext, mime in ((".webp", "image/webp"), (".jpg", "image/jpeg"), (".png", "image/png")):
        cand = os.path.join(thumb_dir, f"{cache_key}{ext}")
        try:
            if os.path.isfile(cand) and os.path.getsize(cand) > 0:
                return cand, mime
        except OSError:
            pass
    return None


def _has_cached_noart(thumb_dir: str, cache_key: str) -> bool:
    cand = os.path.join(thumb_dir, f"{cache_key}.noart")
    try:
        return os.path.isfile(cand)
    except OSError:
        return False


def _write_cached_noart(thumb_dir: str, cache_key: str) -> None:
    cand = os.path.join(thumb_dir, f"{cache_key}.noart")
    try:
        with open(cand, "wb"):
            pass
    except OSError:
        pass


def _detect_image_mime_from_bytes(data: bytes) -> Optional[str]:
    if not data or len(data) < 12:
        return None
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:2] == b"BM":
        return "image/bmp"
    return None


def _synchsafe_int(b: bytes) -> int:
    if len(b) < 4:
        return 0
    return ((b[0] & 0x7F) << 21) | ((b[1] & 0x7F) << 14) | ((b[2] & 0x7F) << 7) | (b[3] & 0x7F)


def _id3_unsync_decode(data: bytes) -> bytes:
    if b"\xff\x00" not in data:
        return data
    return data.replace(b"\xff\x00", b"\xff")


def _parse_flac_picture_block(block: bytes) -> Optional[Tuple[int, bytes]]:
    if len(block) < 32:
        return None
    pos = 0
    pic_type = struct.unpack_from(">I", block, pos)[0]
    pos += 4
    mime_len = struct.unpack_from(">I", block, pos)[0]
    pos += 4
    if mime_len > 256 or pos + mime_len > len(block):
        return None
    mime_str = block[pos:pos + mime_len].decode("ascii", "ignore").strip().lower()
    pos += mime_len
    if mime_str == "-->":
        return None
    if pos + 4 > len(block):
        return None
    desc_len = struct.unpack_from(">I", block, pos)[0]
    pos += 4
    if pos + desc_len + 20 > len(block):
        return None
    pos += desc_len + 16  # skip description + width/height/depth/colors
    data_len = struct.unpack_from(">I", block, pos)[0]
    pos += 4
    if data_len <= 0 or data_len > _MAX_EMBEDDED_ART_BYTES or pos + data_len > len(block):
        return None
    img = block[pos:pos + data_len]
    if _detect_image_mime_from_bytes(img) is None:
        return None
    return pic_type, img


def _skip_id3_string(buf: bytes, start: int, encoding: int) -> int:
    n = len(buf)
    if start >= n:
        return n
    if encoding in (1, 2):  # UTF-16 / UTF-16BE
        i = start
        while i + 1 < n:
            if buf[i] == 0 and buf[i + 1] == 0:
                return i + 2
            i += 2
        return n
    idx = buf.find(b"\x00", start)
    return idx + 1 if idx >= 0 else n


def _extract_id3v2_cover(f, max_tag_bytes: int = 24 * 1024 * 1024, start_offset: int = 0) -> Optional[bytes]:
    f.seek(start_offset)
    hdr = f.read(10)
    if len(hdr) < 10 or hdr[:3] != b"ID3":
        return None
    ver_major = hdr[3]
    flags = hdr[5]
    if ver_major not in (2, 3, 4):
        return None
    tag_size = _synchsafe_int(hdr[6:10])
    if tag_size <= 0 or tag_size > max_tag_bytes:
        return None
    tag_data = f.read(tag_size)
    if len(tag_data) < 10:
        return None
    if flags & 0x80 and ver_major <= 3:
        tag_data = _id3_unsync_decode(tag_data)

    pos = 0
    if flags & 0x40 and len(tag_data) >= 4:
        if ver_major == 4:
            ext_size = _synchsafe_int(tag_data[:4])
            pos = max(4, ext_size)
        elif ver_major == 3:
            ext_size = struct.unpack_from(">I", tag_data, 0)[0]
            pos = 4 + ext_size

    best_img: Optional[bytes] = None
    best_prio = 999
    data_len_total = len(tag_data)

    while pos < data_len_total:
        if tag_data[pos] == 0:
            break
        if ver_major == 2:
            if pos + 6 > data_len_total:
                break
            fid = tag_data[pos:pos + 3]
            fsize = (tag_data[pos + 3] << 16) | (tag_data[pos + 4] << 8) | tag_data[pos + 5]
            pos += 6
            if fsize <= 0 or pos + fsize > data_len_total:
                break
            if fid == b"PIC":
                frame = tag_data[pos:pos + fsize]
                if len(frame) > 6:
                    enc = frame[0]
                    fmt_str = frame[1:4].decode("ascii", "ignore").upper()
                    if fmt_str != "-->":
                        pic_type = frame[4]
                        img_off = _skip_id3_string(frame, 5, enc)
                        img = frame[img_off:]
                        if 0 < len(img) <= _MAX_EMBEDDED_ART_BYTES and _detect_image_mime_from_bytes(img):
                            prio = 0 if pic_type == 3 else (1 if pic_type in (0, 6) else 2)
                            if prio < best_prio:
                                best_prio = prio
                                best_img = img
                                if prio == 0:
                                    return best_img
            pos += fsize
        else:
            if pos + 10 > data_len_total:
                break
            fid = tag_data[pos:pos + 4]
            if ver_major == 4:
                fsize = _synchsafe_int(tag_data[pos + 4:pos + 8])
            else:
                fsize = struct.unpack_from(">I", tag_data, pos + 4)[0]
            fflags_lo = tag_data[pos + 9]
            pos += 10
            if fsize <= 0 or pos + fsize > data_len_total:
                break
            if fid == b"APIC":
                frame = tag_data[pos:pos + fsize]
                f_off = 0
                if ver_major == 4:
                    if fflags_lo & 0x01 and len(frame) >= 4:
                        f_off += 4
                    if fflags_lo & 0x02:
                        frame = _id3_unsync_decode(frame[f_off:])
                        f_off = 0
                elif fflags_lo & 0x01:
                    f_off += 4
                if f_off < len(frame):
                    enc = frame[f_off]
                    mime_end = frame.find(b"\x00", f_off + 1)
                    if mime_end > f_off:
                        mime_str = frame[f_off + 1:mime_end].decode("ascii", "ignore").strip().lower()
                        if mime_str != "-->" and mime_end + 2 < len(frame):
                            pic_type = frame[mime_end + 1]
                            img_off = _skip_id3_string(frame, mime_end + 2, enc)
                            img = frame[img_off:]
                            if _detect_image_mime_from_bytes(img) is None and b"\xff\x00" in img[:64]:
                                img = _id3_unsync_decode(img)
                            if 0 < len(img) <= _MAX_EMBEDDED_ART_BYTES and _detect_image_mime_from_bytes(img):
                                prio = 0 if pic_type == 3 else (1 if pic_type in (0, 6) else 2)
                                if prio < best_prio:
                                    best_prio = prio
                                    best_img = img
                                    if prio == 0:
                                        return best_img
            pos += fsize
    return best_img


def _extract_flac_cover(f) -> Optional[bytes]:
    f.seek(0)
    if f.read(4) != b"fLaC":
        return None
    best_img: Optional[bytes] = None
    best_prio = 999
    for _ in range(128):
        bh = f.read(4)
        if len(bh) < 4:
            break
        is_last = bool(bh[0] & 0x80)
        btype = bh[0] & 0x7F
        blen = (bh[1] << 16) | (bh[2] << 8) | bh[3]
        if blen > _MAX_EMBEDDED_ART_BYTES + 8192:
            f.seek(blen, os.SEEK_CUR)
        elif btype == 6:
            payload = f.read(blen)
            parsed = _parse_flac_picture_block(payload)
            if parsed is not None:
                pic_type, img = parsed
                prio = 0 if pic_type == 3 else (1 if pic_type in (0, 6) else 2)
                if prio < best_prio:
                    best_prio = prio
                    best_img = img
                    if prio == 0:
                        return best_img
        else:
            f.seek(blen, os.SEEK_CUR)
        if is_last:
            break
    return best_img


def _iter_mp4_boxes(f, start: int, end: int):
    pos = start
    while pos + 8 <= end:
        f.seek(pos)
        hdr = f.read(8)
        if len(hdr) < 8:
            break
        size = struct.unpack(">I", hdr[:4])[0]
        btype = hdr[4:8]
        hdr_len = 8
        if size == 1:
            ext = f.read(8)
            if len(ext) < 8:
                break
            size = struct.unpack(">Q", ext)[0]
            hdr_len = 16
        elif size == 0:
            size = end - pos
        if size < hdr_len or pos + size > end:
            break
        yield btype, pos + hdr_len, pos + size
        pos += size


def _find_mp4_covr(f, start: int, end: int, path_idx: int = 0) -> Optional[bytes]:
    target_path = (b"moov", b"udta", b"meta", b"ilst", b"covr")
    if path_idx >= len(target_path):
        for btype, b_start, b_end in _iter_mp4_boxes(f, start, end):
            if btype == b"data":
                payload_start = b_start + 8
                payload_len = b_end - payload_start
                if 12 <= payload_len <= _MAX_EMBEDDED_ART_BYTES:
                    f.seek(payload_start)
                    img = f.read(payload_len)
                    if _detect_image_mime_from_bytes(img) is not None:
                        return img
        return None
    want = target_path[path_idx]
    for btype, b_start, b_end in _iter_mp4_boxes(f, start, end):
        if btype == want:
            sub_start = b_start
            if want == b"meta" and b_end - b_start >= 12:
                f.seek(b_start + 4)
                probe = f.read(4)
                # FullBox meta has 4-byte version/flags before first child box
                if probe not in (b"hdlr", b"ilst", b"keys", b"mhdr"):
                    sub_start = b_start + 4
            hit = _find_mp4_covr(f, sub_start, b_end, path_idx + 1)
            if hit is not None:
                return hit
    return None


def _extract_mp4_cover(f, file_size: int) -> Optional[bytes]:
    return _find_mp4_covr(f, 0, file_size, 0)


def _extract_ogg_cover(f) -> Optional[bytes]:
    import base64
    f.seek(0)
    stream = bytearray()
    max_raw = 4 * 1024 * 1024
    raw_read = 0
    while raw_read < max_raw:
        hdr = f.read(27)
        if len(hdr) < 27 or hdr[:4] != b"OggS":
            break
        nseg = hdr[26]
        segs = f.read(nseg)
        if len(segs) < nseg:
            break
        body_len = sum(segs)
        body = f.read(body_len)
        if len(body) < body_len:
            break
        stream.extend(body)
        raw_read += 27 + nseg + body_len
        marker = b"METADATA_BLOCK_PICTURE="
        mpos = stream.find(marker)
        if mpos >= 0 and mpos >= 4:
            # Scan forward until base64 ends (non-base64 byte) or end of stream
            val_start = mpos + len(marker)
            declared_len = struct.unpack_from("<I", stream, mpos - 4)[0]
            if 0 < declared_len <= _MAX_EMBEDDED_ART_BYTES * 2:
                val_end = mpos - 4 + 4 + declared_len
                if val_end <= len(stream):
                    b64_bytes = bytes(stream[val_start:val_end])
                    try:
                        decoded = base64.b64decode(b64_bytes)
                        parsed = _parse_flac_picture_block(decoded)
                        if parsed is not None:
                            return parsed[1]
                    except Exception:
                        pass
                    return None
        elif len(stream) > 256 * 1024 and b"METADATA_BLOCK_PICTURE=" not in stream:
            return None
    return None


def _extract_wav_id3_cover(f, file_size: int) -> Optional[bytes]:
    f.seek(0)
    hdr = f.read(12)
    if len(hdr) < 12 or hdr[:4] != b"RIFF" or hdr[8:12] != b"WAVE":
        return None
    pos = 12
    while pos + 8 <= file_size:
        f.seek(pos)
        ch = f.read(8)
        if len(ch) < 8:
            break
        cid = ch[:4]
        csize = struct.unpack("<I", ch[4:8])[0]
        if cid in (b"id3 ", b"ID3 "):
            return _extract_id3v2_cover(f, max_tag_bytes=min(csize + 16, 24 * 1024 * 1024), start_offset=pos + 8)
        pos += 8 + csize + (csize & 1)
    return None


def _extract_embedded_audio_cover_bytes(target_file: str, ext: str) -> Optional[bytes]:
    try:
        file_size = os.path.getsize(target_file)
        if file_size <= 16:
            return None
        with open(target_file, "rb") as f:
            magic = f.read(12)
            if magic[:3] == b"ID3":
                img = _extract_id3v2_cover(f, start_offset=0)
                if img is not None:
                    return img
            if magic[:4] == b"fLaC" or ext == ".flac":
                img = _extract_flac_cover(f)
                if img is not None:
                    return img
            if (len(magic) >= 8 and magic[4:8] == b"ftyp") or ext in (".m4a", ".m4b", ".m4p", ".mp4a", ".alac", ".aac"):
                img = _extract_mp4_cover(f, file_size)
                if img is not None:
                    return img
            if magic[:4] == b"OggS" or ext in (".ogg", ".oga", ".opus"):
                img = _extract_ogg_cover(f)
                if img is not None:
                    return img
            if magic[:4] == b"RIFF" and magic[8:12] == b"WAVE":
                img = _extract_wav_id3_cover(f, file_size)
                if img is not None:
                    return img
    except Exception:
        return None
    return None


def _find_audio_sidecar_cover(target_file: str) -> Optional[str]:
    parent = os.path.dirname(target_file)
    if not parent or not os.path.isdir(parent):
        return None
    for fname in _AUDIO_COVER_SIDECARS:
        cand = os.path.join(parent, fname)
        try:
            if os.path.isfile(cand) and os.path.getsize(cand) > 0:
                return cand
        except OSError:
            pass
    return None


def _read_image_dims_header(raw: bytes) -> Optional[Tuple[int, int]]:
    """Baca dimensi gambar dari header PNG/WebP tanpa decode penuh."""
    if not raw or len(raw) < 24:
        return None
    if raw[:8] == b"\x89PNG\r\n\x1a\n" and raw[12:16] == b"IHDR":
        w, h = struct.unpack(">II", raw[16:24])
        return (w, h) if w > 0 and h > 0 else None
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        chunk = raw[12:16]
        if chunk == b"VP8X" and len(raw) >= 30:
            w = 1 + int.from_bytes(raw[24:27], "little")
            h = 1 + int.from_bytes(raw[27:30], "little")
            return (w, h) if w > 0 and h > 0 else None
        if chunk == b"VP8L" and len(raw) >= 25 and raw[20] == 0x2F:
            bits = int.from_bytes(raw[21:25], "little")
            w = (bits & 0x3FFF) + 1
            h = ((bits >> 14) & 0x3FFF) + 1
            return (w, h) if w > 0 and h > 0 else None
        if chunk == b"VP8 " and len(raw) >= 30 and raw[23:26] == b"\x9d\x01\x2a":
            w = int.from_bytes(raw[26:28], "little") & 0x3FFF
            h = int.from_bytes(raw[28:30], "little") & 0x3FFF
            return (w, h) if w > 0 and h > 0 else None
    return None


def _extract_apk_icon_bytes(target_file: str) -> Optional[bytes]:
    """Ekstrak ikon launcher dari berkas APK menggunakan zipfile murni & aman dari zip-bomb."""
    max_entry_bytes = 4 * 1024 * 1024
    raster_exts = (".png", ".webp", ".jpg", ".jpeg")
    try:
        with zipfile.ZipFile(target_file, "r") as zf:
            best_info = None
            best_score = -10_000
            fallback_candidates = []
            for info in zf.infolist():
                if info.is_dir():
                    continue
                sz = info.file_size
                if sz <= 200 or sz > max_entry_bytes:
                    continue
                low = info.filename.replace("\\", "/").lower()
                if low.endswith(".9.png") or not low.endswith(raster_exts):
                    continue
                base = os.path.basename(low)
                stem = os.path.splitext(base)[0]

                name_score = 0
                if stem in ("ic_launcher", "ic_launcher_round"):
                    name_score = 40
                elif "ic_launcher_foreground" in stem:
                    name_score = 20
                elif "ic_launcher" in stem:
                    name_score = 15
                    if "_background" in stem or "_monochrome" in stem:
                        name_score -= 30
                elif "app_icon" in stem or "launcher_icon" in stem or "icon_launcher" in stem:
                    name_score = 25
                elif "/icon." in low:
                    name_score = 10

                if name_score > 0:
                    score = name_score
                    if "mipmap" in low:
                        score += 15
                    elif "drawable" in low:
                        score += 8
                    if "xxxhdpi" in low:
                        score += 12
                    elif "xxhdpi" in low:
                        score += 10
                    elif "xhdpi" in low:
                        score += 8
                    elif "hdpi" in low:
                        score += 6
                    elif "mdpi" in low:
                        score += 4
                    elif "anydpi" in low:
                        score += 2
                    tie = min(sz, 1_000_000) / 1_000_000.0
                    full_score = score + tie
                    if full_score > best_score:
                        best_score = full_score
                        best_info = info
                elif low.startswith("res/") and low.endswith((".png", ".webp")) and 500 <= sz <= 2_000_000:
                    fallback_candidates.append(info)

            if best_info is not None:
                with zf.open(best_info, "r") as fp:
                    raw = fp.read(max_entry_bytes + 1)
                if 0 < len(raw) <= max_entry_bytes and _detect_image_mime_from_bytes(raw):
                    return raw

            # Strategi 2: APK ter-obfuscate (AAPT2/R8) seperti res/XY.png
            fallback_candidates.sort(key=lambda inf: inf.file_size, reverse=True)
            chosen_info = None
            chosen_rank = (-1, -1)
            for info in fallback_candidates[:25]:
                try:
                    with zf.open(info, "r") as fp:
                        hdr = fp.read(64)
                    dims = _read_image_dims_header(hdr)
                    if not dims:
                        continue
                    w, h = dims
                    if 48 <= w <= 512 and 48 <= h <= 512:
                        ratio = w / float(h)
                        if 0.85 <= ratio <= 1.15:
                            # Prioritaskan ikon tepat persegi dan ukuran >= 96px
                            is_exact_sq = 1 if w == h else 0
                            rank = (is_exact_sq, min(w, h), info.file_size)
                            if rank > chosen_rank:
                                chosen_rank = rank
                                chosen_info = info
                except Exception:
                    continue
            if chosen_info is not None:
                with zf.open(chosen_info, "r") as fp:
                    raw = fp.read(max_entry_bytes + 1)
                if 0 < len(raw) <= max_entry_bytes and _detect_image_mime_from_bytes(raw):
                    return raw
    except Exception:
        return None
    return None


def _save_alpha_icon_bytes_as_thumb(
    raw_bytes: bytes,
    size: int,
    webp_cache: str,
    png_cache: str,
    tmp_paths: List[str],
) -> Tuple[str, str]:
    """Simpan ikon APK sebagai thumbnail WebP/PNG dengan menjaga transparansi RGBA."""
    rand_tag = uuid.uuid4().hex[:6]
    tmp_webp = f"{webp_cache}.tmp.{rand_tag}"
    tmp_png = f"{png_cache}.tmp.{rand_tag}"
    tmp_paths.extend([tmp_webp, tmp_png])
    try:
        from PIL import Image, ImageOps
        Image.MAX_IMAGE_PIXELS = 40_000_000
        with Image.open(io.BytesIO(raw_bytes)) as im:
            im = ImageOps.exif_transpose(im)
            resample_name = "LANCZOS" if size <= 256 else "BICUBIC"
            resample_filter = getattr(getattr(Image, "Resampling", Image), resample_name, Image.BICUBIC)
            im.thumbnail((size, size), resample=resample_filter)
            if im.mode not in ("RGBA", "RGB"):
                im = im.convert("RGBA")
            try:
                im.save(tmp_webp, format="WEBP", quality=86, method=1)
                os.replace(tmp_webp, webp_cache)
                return webp_cache, "image/webp"
            except Exception:
                im.save(tmp_png, format="PNG", optimize=True)
                os.replace(tmp_png, png_cache)
                return png_cache, "image/png"
    except Exception:
        mime = _detect_image_mime_from_bytes(raw_bytes)
        if mime == "image/webp":
            with open(tmp_webp, "wb") as wf:
                wf.write(raw_bytes)
            os.replace(tmp_webp, webp_cache)
            return webp_cache, "image/webp"
        with open(tmp_png, "wb") as pf:
            pf.write(raw_bytes)
        os.replace(tmp_png, png_cache)
        return png_cache, mime or "image/png"


def _save_raw_image_bytes_as_thumb(raw_bytes: bytes, size: int, webp_cache: str, jpg_cache: str, tmp_paths: List[str]) -> Tuple[str, str]:
    rand_tag = uuid.uuid4().hex[:6]
    tmp_webp = f"{webp_cache}.tmp.{rand_tag}"
    tmp_jpg = f"{jpg_cache}.tmp.{rand_tag}"
    tmp_paths.extend([tmp_webp, tmp_jpg])
    try:
        from PIL import Image, ImageOps
        Image.MAX_IMAGE_PIXELS = 40_000_000
        with Image.open(io.BytesIO(raw_bytes)) as im:
            im = ImageOps.exif_transpose(im)
            resample_name = "BICUBIC" if size <= 512 else "LANCZOS"
            resample_filter = getattr(getattr(Image, "Resampling", Image), resample_name, Image.BICUBIC)
            im.thumbnail((size, size), resample=resample_filter)
            if im.mode in ("RGBA", "LA", "P"):
                bg = Image.new("RGB", im.size, (255, 255, 255))
                if im.mode == "P":
                    im = im.convert("RGBA")
                if im.mode in ("RGBA", "LA"):
                    bg.paste(im, mask=im.split()[-1])
                else:
                    bg.paste(im)
                im = bg
            elif im.mode != "RGB":
                im = im.convert("RGB")
            try:
                webp_q = 78 if size <= 256 else (92 if size >= 1024 else 84)
                webp_method = 2 if size >= 1024 else 1
                im.save(tmp_webp, format="WEBP", quality=webp_q, method=webp_method)
                os.replace(tmp_webp, webp_cache)
                return webp_cache, "image/webp"
            except Exception:
                jpg_q = 92 if size >= 1024 else 84
                im.save(tmp_jpg, format="JPEG", quality=jpg_q, optimize=True)
                os.replace(tmp_jpg, jpg_cache)
                return jpg_cache, "image/jpeg"
    except Exception:
        mime = _detect_image_mime_from_bytes(raw_bytes)
        if mime == "image/webp":
            with open(tmp_webp, "wb") as wf:
                wf.write(raw_bytes)
            os.replace(tmp_webp, webp_cache)
            return webp_cache, "image/webp"
        with open(tmp_jpg, "wb") as jf:
            jf.write(raw_bytes)
        os.replace(tmp_jpg, jpg_cache)
        return jpg_cache, mime or "image/jpeg"


def _get_thumb_cache_max_bytes(db_path: Optional[str] = None) -> int:
    """Ambil batas disk cache thumbnail aktif (opsi UI 1/2/5/10/25/100 GB atau env default 2 GB)."""
    try:
        raw = get_system_setting("thumb_cache_max_gb", "", db_path=db_path or _db_path())
        if raw:
            gb = int(str(raw).strip())
            if gb in THUMB_CACHE_ALLOWED_GB:
                return gb * 1024 * 1024 * 1024
    except Exception:
        pass
    return THUMB_CACHE_MAX_BYTES


def _prune_thumb_cache(
    thumb_dir: str,
    max_bytes: Optional[int] = None,
    force: bool = False,
) -> Tuple[int, int]:
    """Pangkas cache thumbnail LRU di disk bila total ukuran melewati batas (default 2 GB)."""
    global _THUMB_LAST_PRUNE_TS
    if not os.path.isdir(thumb_dir):
        return 0, 0
    limit = int(max_bytes) if max_bytes is not None else _get_thumb_cache_max_bytes()
    limit = max(1, limit)
    target = int(limit * THUMB_CACHE_TARGET_RATIO)

    with _THUMB_PRUNE_LOCK:
        now_mono = time.monotonic()
        if not force and (now_mono - _THUMB_LAST_PRUNE_TS) < 120.0:
            return 0, 0
        _THUMB_LAST_PRUNE_TS = now_mono
        entries: List[Tuple[str, int, float]] = []
        total_bytes = 0
        try:
            with os.scandir(thumb_dir) as it:
                for entry in it:
                    name_low = entry.name.lower()
                    if not (name_low.endswith(".webp") or name_low.endswith(".jpg")):
                        continue
                    try:
                        if not entry.is_file(follow_symlinks=False):
                            continue
                        st = entry.stat(follow_symlinks=False)
                        fsize = int(st.st_size)
                        atime = float(max(st.st_atime, st.st_mtime))
                        entries.append((entry.path, fsize, atime))
                        total_bytes += fsize
                    except OSError:
                        pass
        except OSError:
            return 0, 0

        if total_bytes <= limit:
            return 0, 0

        entries.sort(key=lambda item: item[2])
        deleted_count = 0
        freed_bytes = 0
        for fpath, fsize, _ in entries:
            if total_bytes <= target:
                break
            try:
                os.remove(fpath)
                total_bytes -= fsize
                freed_bytes += fsize
                deleted_count += 1
            except OSError:
                pass
        return deleted_count, freed_bytes


def _ffmpeg_generate_jpeg(src_path: str, dst_tmp: str, size: int, is_video: bool) -> bool:
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        return False
    scale_filter = f"scale='min({int(size)},iw)':-2"
    seek_candidates = ("00:00:01", "00:00:00") if is_video else (None,)
    for seek_ts in seek_candidates:
        cmd = [ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-threads", "1", "-y"]
        if seek_ts is not None:
            cmd.extend(["-ss", seek_ts])
        cmd.extend([
            "-i", src_path,
            "-frames:v", "1",
            "-vf", scale_filter,
            "-q:v", "7",
            "-f", "image2",
            "-vcodec", "mjpeg",
            dst_tmp,
        ])
        try:
            proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10.0)
            if proc.returncode == 0 and os.path.isfile(dst_tmp) and os.path.getsize(dst_tmp) > 0:
                return True
        except Exception:
            pass
        if os.path.exists(dst_tmp):
            try:
                os.remove(dst_tmp)
            except OSError:
                pass
    return False


def _heif_convert_generate_jpeg(src_path: str, dst_tmp: str, size: int) -> bool:
    """Fallback native libheif (`heif-convert`) untuk merakit grid HEIC penuh warna (bukan ffmpeg tile)."""
    heif_bin = shutil.which("heif-convert")
    if not heif_bin:
        return False
    try:
        with tempfile.TemporaryDirectory() as tmp_d:
            out_jpg = os.path.join(tmp_d, "primary.jpg")
            proc = subprocess.run(
                [heif_bin, "-q", "88", src_path, out_jpg],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15.0,
                check=False,
            )
            cand_path = out_jpg
            if not (os.path.isfile(cand_path) and os.path.getsize(cand_path) > 0):
                alt_jpg = os.path.join(tmp_d, "primary-1.jpg")
                if os.path.isfile(alt_jpg) and os.path.getsize(alt_jpg) > 0:
                    cand_path = alt_jpg
            if proc.returncode == 0 and os.path.isfile(cand_path) and os.path.getsize(cand_path) > 0:
                try:
                    from PIL import Image, ImageOps
                    with Image.open(cand_path) as im:
                        im = ImageOps.exif_transpose(im)
                        resample_filter = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.BICUBIC)
                        im.thumbnail((size, size), resample=resample_filter)
                        if im.mode != "RGB":
                            im = im.convert("RGB")
                        im.save(dst_tmp, format="JPEG", quality=85, optimize=True)
                except Exception:
                    shutil.copyfile(cand_path, dst_tmp)
                return os.path.isfile(dst_tmp) and os.path.getsize(dst_tmp) > 0
    except Exception:
        pass
    return False


def _generate_thumbnail_to_disk(
    canonical_rel: str,
    target_file: str,
    size: int,
    thumb_dir: str,
    sem_timeout: float = 10.0,
) -> Tuple[str, str, str]:
    """Generate thumbnail WebP/JPEG ke disk dengan batas semaphore & tanpa menahan RAM."""
    ext = os.path.splitext(target_file)[1].lower()
    if (
        ext not in _VALID_THUMB_IMG_EXTS
        and ext not in _VALID_THUMB_VIDEO_EXTS
        and ext not in _VALID_THUMB_AUDIO_EXTS
        and ext not in _VALID_THUMB_APK_EXTS
    ):
        raise HTTPException(status_code=415, detail=f"Pembuatan thumbnail tidak didukung untuk tipe berkas {ext}")

    if ext in _VALID_THUMB_AUDIO_EXTS:
        try:
            ovr_cover = _audio_cover_override_path(canonical_rel)
            if os.path.isfile(ovr_cover) and os.path.getsize(ovr_cover) > 0:
                ovr_mime = "image/jpeg"
                try:
                    with open(ovr_cover, "rb") as _cf:
                        ovr_mime = _validate_image_magic(_cf.read(16)) or "image/jpeg"
                except Exception:
                    pass
                return ovr_cover, ovr_mime, f"ovr-{canonical_rel}-{int(os.path.getmtime(ovr_cover))}"
        except Exception:
            pass

    file_mtime = int(os.path.getmtime(target_file))
    cache_key = _thumb_cache_key(canonical_rel, file_mtime, size)
    hit = _find_cached_thumb(thumb_dir, cache_key)
    if hit is not None:
        return hit[0], hit[1], cache_key

    is_heif = ext in _HEIF_EXTS
    if is_heif:
        _ensure_heif_support()

    acquired = _THUMB_SEMAPHORE.acquire(timeout=sem_timeout)
    if not acquired:
        raise HTTPException(status_code=503, detail="Generator thumbnail sedang sibuk, coba sebentar lagi.")

    tmp_paths: List[str] = []
    try:
        hit = _find_cached_thumb(thumb_dir, cache_key)
        if hit is not None:
            return hit[0], hit[1], cache_key

        jpg_cache = os.path.join(thumb_dir, f"{cache_key}.jpg")
        webp_cache = os.path.join(thumb_dir, f"{cache_key}.webp")
        rand_tag = uuid.uuid4().hex[:6]

        # Fast-path: downscale from an already-cached larger thumbnail (avoids re-decoding 40MP RAW/HEIC or spawning ffmpeg)
        for larger_sz in (256, 512, 1280, 1920):
            if larger_sz <= size:
                continue
            larger_hit = _find_cached_thumb(thumb_dir, _thumb_cache_key(canonical_rel, file_mtime, larger_sz))
            if larger_hit is not None:
                tmp_webp_fast = f"{webp_cache}.tmp.{rand_tag}"
                tmp_paths.append(tmp_webp_fast)
                try:
                    from PIL import Image
                    with Image.open(larger_hit[0]) as cached_im:
                        fast_resample = getattr(getattr(Image, "Resampling", Image), "BICUBIC", Image.BICUBIC)
                        cached_im.thumbnail((size, size), resample=fast_resample)
                        if cached_im.mode != "RGB":
                            cached_im = cached_im.convert("RGB")
                        cached_im.save(tmp_webp_fast, format="WEBP", quality=78 if size <= 256 else 82, method=1)
                        os.replace(tmp_webp_fast, webp_cache)
                        _prune_thumb_cache(thumb_dir)
                        return webp_cache, "image/webp", cache_key
                except Exception:
                    pass

        if ext in _VALID_THUMB_AUDIO_EXTS:
            art_bytes = _extract_embedded_audio_cover_bytes(target_file, ext)
            if art_bytes:
                out_path, out_mime = _save_raw_image_bytes_as_thumb(art_bytes, size, webp_cache, jpg_cache, tmp_paths)
                _prune_thumb_cache(thumb_dir)
                return out_path, out_mime, cache_key
            tmp_jpg_audio = f"{jpg_cache}.tmp.{rand_tag}"
            tmp_paths.append(tmp_jpg_audio)
            if _ffmpeg_generate_jpeg(target_file, tmp_jpg_audio, size, is_video=False):
                os.replace(tmp_jpg_audio, jpg_cache)
                _prune_thumb_cache(thumb_dir)
                return jpg_cache, "image/jpeg", cache_key
            sidecar = _find_audio_sidecar_cover(target_file)
            if sidecar:
                try:
                    with open(sidecar, "rb") as sf:
                        sc_bytes = sf.read(_MAX_EMBEDDED_ART_BYTES + 1)
                    if 0 < len(sc_bytes) <= _MAX_EMBEDDED_ART_BYTES:
                        out_path, out_mime = _save_raw_image_bytes_as_thumb(sc_bytes, size, webp_cache, jpg_cache, tmp_paths)
                        _prune_thumb_cache(thumb_dir)
                        return out_path, out_mime, cache_key
                except Exception:
                    pass
            _write_cached_noart(thumb_dir, cache_key)
            raise HTTPException(status_code=404, detail="Album art tidak ditemukan")

        if ext in _VALID_THUMB_APK_EXTS:
            icon_bytes = _extract_apk_icon_bytes(target_file)
            if icon_bytes:
                png_cache = os.path.join(thumb_dir, f"{cache_key}.png")
                out_path, out_mime = _save_alpha_icon_bytes_as_thumb(icon_bytes, size, webp_cache, png_cache, tmp_paths)
                _prune_thumb_cache(thumb_dir)
                return out_path, out_mime, cache_key
            _write_cached_noart(thumb_dir, cache_key)
            raise HTTPException(status_code=404, detail="Ikon APK tidak ditemukan")

        if ext in _VALID_THUMB_VIDEO_EXTS:
            tmp_jpg = f"{jpg_cache}.tmp.{rand_tag}"
            tmp_paths.append(tmp_jpg)
            if not _ffmpeg_generate_jpeg(target_file, tmp_jpg, size, is_video=True):
                raise HTTPException(status_code=415, detail=f"Thumbnail video tidak tersedia untuk {ext}")
            os.replace(tmp_jpg, jpg_cache)
            _prune_thumb_cache(thumb_dir)
            return jpg_cache, "image/jpeg", cache_key

        out_path = webp_cache
        out_mime = "image/webp"
        tmp_webp = f"{webp_cache}.tmp.{rand_tag}"
        tmp_jpg = f"{jpg_cache}.tmp.{rand_tag}"
        tmp_paths.extend([tmp_webp, tmp_jpg])

        try:
            from PIL import Image, ImageOps
            # Batas aman anti-decompression-bomb (~40 megapiksel) agar kontainer NAS hemat RAM
            Image.MAX_IMAGE_PIXELS = 40_000_000
            with Image.open(target_file) as im:
                if not is_heif:
                    try:
                        im.draft("RGB", (size * 2, size * 2))
                    except Exception:
                        pass
                im = ImageOps.exif_transpose(im)
                resample_name = "BICUBIC" if size <= 512 else "LANCZOS"
                resample_filter = getattr(getattr(Image, "Resampling", Image), resample_name, Image.BICUBIC)
                im.thumbnail((size, size), resample=resample_filter)
                if im.mode in ("RGBA", "LA", "P"):
                    background = Image.new("RGB", im.size, (255, 255, 255))
                    if im.mode == "P":
                        im = im.convert("RGBA")
                    if im.mode in ("RGBA", "LA"):
                        background.paste(im, mask=im.split()[-1])
                    else:
                        background.paste(im)
                    im = background
                elif im.mode != "RGB":
                    im = im.convert("RGB")
                try:
                    webp_q = 78 if size <= 256 else (90 if size >= 1024 else 82)
                    im.save(tmp_webp, format="WEBP", quality=webp_q, method=1)
                    os.replace(tmp_webp, webp_cache)
                    out_path, out_mime = webp_cache, "image/webp"
                except Exception:
                    jpg_q = 90 if size >= 1024 else 82
                    im.save(tmp_jpg, format="JPEG", quality=jpg_q, optimize=True)
                    os.replace(tmp_jpg, jpg_cache)
                    out_path, out_mime = jpg_cache, "image/jpeg"
        except Exception as pil_exc:
            # Untuk HEIC/HEIF jangan pernah fallback ke ffmpeg karena menghasilkan HDR gain-map B&W atau potongan tile 512x512 ter-zoom.
            if is_heif:
                if _heif_convert_generate_jpeg(target_file, tmp_jpg, size):
                    os.replace(tmp_jpg, jpg_cache)
                    out_path, out_mime = jpg_cache, "image/jpeg"
                else:
                    raise HTTPException(
                        status_code=415,
                        detail="Dekoder HEIC (pillow-heif/libheif) belum aktif; silakan rebuild/tarik image container terbaru.",
                    )
            elif _ffmpeg_generate_jpeg(target_file, tmp_jpg, size, is_video=False):
                os.replace(tmp_jpg, jpg_cache)
                out_path, out_mime = jpg_cache, "image/jpeg"
            else:
                raise pil_exc

        _prune_thumb_cache(thumb_dir)
        return out_path, out_mime, cache_key
    finally:
        for tp in tmp_paths:
            if os.path.exists(tp):
                try:
                    os.remove(tp)
                except OSError:
                    pass
        _THUMB_SEMAPHORE.release()


def _thumb_prewarm_worker() -> None:
    """Worker latar prioritas rendah yang mengisi cache thumbnail ke disk tanpa menahan RAM."""
    global _THUMB_PREWARM_RUNNING, _THUMB_PREWARM_PROCESSED
    processed_since_gc = 0
    try:
        thumb_dir = _thumb_cache_dir()
        while True:
            try:
                canonical_rel, target_file, size = _THUMB_PREWARM_QUEUE.get(timeout=2.0)
            except queue.Empty:
                break
            try:
                with _THUMB_PREWARM_LOCK:
                    _THUMB_PREWARM_PENDING.discard((canonical_rel, size))
                if os.path.isfile(target_file):
                    try:
                        file_mtime = int(os.path.getmtime(target_file))
                        cache_key = _thumb_cache_key(canonical_rel, file_mtime, size)
                        if _find_cached_thumb(thumb_dir, cache_key) is None:
                            _generate_thumbnail_to_disk(canonical_rel, target_file, size, thumb_dir, sem_timeout=0.15)
                            processed_since_gc += 1
                            if processed_since_gc >= 40:
                                processed_since_gc = 0
                                gc.collect()
                            time.sleep(0.10)
                    except Exception:
                        pass
            finally:
                with _THUMB_PREWARM_LOCK:
                    _THUMB_PREWARM_PROCESSED += 1
                _THUMB_PREWARM_QUEUE.task_done()
    finally:
        with _THUMB_PREWARM_LOCK:
            _THUMB_PREWARM_RUNNING = False


def _enqueue_thumbnail_prewarm(items: List[Tuple[str, str]], size: int = 256, force_start: bool = False) -> int:
    """Masukkan berkas media ke antrean pre-warm berbatas secara aman RAM."""
    global _THUMB_PREWARM_THREAD, _THUMB_PREWARM_RUNNING, _THUMB_PREWARM_PROCESSED, _THUMB_PREWARM_SESSION_TOTAL
    if not items:
        return 0
    queued = 0
    is_test_env = "unittest" in sys.modules or "pytest" in sys.modules
    with _THUMB_PREWARM_LOCK:
        was_running = _THUMB_PREWARM_RUNNING
        for canonical_rel, target_file in items:
            ext = os.path.splitext(target_file)[1].lower()
            if ext not in _VALID_THUMB_IMG_EXTS and ext not in _VALID_THUMB_VIDEO_EXTS:
                continue
            key = (canonical_rel, int(size))
            if key in _THUMB_PREWARM_PENDING:
                continue
            try:
                _THUMB_PREWARM_QUEUE.put_nowait((canonical_rel, target_file, int(size)))
                _THUMB_PREWARM_PENDING.add(key)
                queued += 1
            except queue.Full:
                break
        if queued > 0:
            if not was_running:
                _THUMB_PREWARM_PROCESSED = 0
                _THUMB_PREWARM_SESSION_TOTAL = queued
            else:
                _THUMB_PREWARM_SESSION_TOTAL += queued
        if queued > 0 and not _THUMB_PREWARM_RUNNING and (force_start or not is_test_env):
            _THUMB_PREWARM_RUNNING = True
            _THUMB_PREWARM_THREAD = threading.Thread(
                target=_thumb_prewarm_worker,
                name="thumb-prewarm-worker",
                daemon=True,
            )
            _THUMB_PREWARM_THREAD.start()
    return queued


def _meta_prewarm_worker(db_path: str) -> None:
    """Worker latar prioritas rendah untuk membaca timestamp, dimensi visual, EXIF, & lokasi GPS ke SQLite."""
    global _META_PREWARM_RUNNING, _META_PREWARM_PROCESSED
    pending_writes: List[Tuple[str, int, int, Optional[int], Optional[float], Optional[float], Optional[str]]] = []
    pending_rich: List[Tuple[str, Optional[int], Optional[int], Optional[float], Optional[str], Optional[str]]] = []
    try:
        while True:
            try:
                safe_rel, abs_path, is_vid, fs_mtime, file_size, existing_taken_at = _META_PREWARM_QUEUE.get(timeout=2.0)
            except queue.Empty:
                break
            try:
                with _META_PREWARM_LOCK:
                    _META_PREWARM_PENDING.discard(safe_rel)
                if os.path.isfile(abs_path):
                    try:
                        taken_at = existing_taken_at
                        if taken_at is None:
                            taken_at = _resolve_media_taken_at(abs_path, is_vid)
                        lat, lon, location_name = _resolve_media_location(abs_path, is_vid)
                        ext = os.path.splitext(abs_path)[1].lower()
                        details = _extract_media_info_details(abs_path, ext, False)
                        pending_writes.append((safe_rel, fs_mtime, file_size, taken_at, lat, lon, location_name))
                        if (
                            details.get("width") is not None
                            or details.get("duration_sec") is not None
                            or details.get("camera_model")
                            or details.get("camera_make")
                        ):
                            pending_rich.append((
                                safe_rel,
                                details.get("width"),
                                details.get("height"),
                                details.get("duration_sec"),
                                details.get("camera_make"),
                                details.get("camera_model"),
                            ))
                        if len(pending_writes) >= 25:
                            upsert_media_metadata_extended_batch(pending_writes, db_path=db_path)
                            pending_writes.clear()
                            if pending_rich:
                                upsert_media_metadata_rich_batch(pending_rich, db_path=db_path)
                                pending_rich.clear()
                        time.sleep(0.015)
                    except Exception:
                        pass
            finally:
                with _META_PREWARM_LOCK:
                    _META_PREWARM_PROCESSED += 1
                _META_PREWARM_QUEUE.task_done()
        if pending_writes:
            upsert_media_metadata_extended_batch(pending_writes, db_path=db_path)
            pending_writes.clear()
        if pending_rich:
            upsert_media_metadata_rich_batch(pending_rich, db_path=db_path)
            pending_rich.clear()
    finally:
        with _META_PREWARM_LOCK:
            _META_PREWARM_RUNNING = False


def _enqueue_metadata_prewarm(
    items: List[Tuple[str, str, bool, int, int, Optional[int]]],
    db_path: Optional[str] = None,
    force_start: bool = False,
) -> int:
    """Masukkan berkas media ke antrean background indexing metadata & lokasi GPS."""
    global _META_PREWARM_THREAD, _META_PREWARM_RUNNING, _META_PREWARM_PROCESSED, _META_PREWARM_SESSION_TOTAL
    if not items:
        return 0
    queued = 0
    is_test_env = "unittest" in sys.modules or "pytest" in sys.modules
    target_db = db_path or _db_path()
    with _META_PREWARM_LOCK:
        was_running = _META_PREWARM_RUNNING
        for safe_rel, abs_path, is_vid, fs_mtime, file_size, existing_taken_at in items:
            if not safe_rel or safe_rel in _META_PREWARM_PENDING:
                continue
            try:
                _META_PREWARM_QUEUE.put_nowait((safe_rel, abs_path, bool(is_vid), int(fs_mtime), int(file_size), existing_taken_at))
                _META_PREWARM_PENDING.add(safe_rel)
                queued += 1
            except queue.Full:
                break
        if queued > 0:
            if not was_running:
                _META_PREWARM_PROCESSED = 0
                _META_PREWARM_SESSION_TOTAL = queued
            else:
                _META_PREWARM_SESSION_TOTAL += queued
        if queued > 0 and not _META_PREWARM_RUNNING and (force_start or not is_test_env):
            _META_PREWARM_RUNNING = True
            _META_PREWARM_THREAD = threading.Thread(
                target=_meta_prewarm_worker,
                args=(target_db,),
                name="meta-prewarm-worker",
                daemon=True,
            )
            _META_PREWARM_THREAD.start()
    return queued


def _queue_folders_metadata_prewarm(
    storage_root: str,
    rel_folders: List[str],
    db_path: Optional[str] = None,
    max_files: int = 8000,
    force_start: bool = False,
) -> int:
    """Memindai folder Gallery dan mengantrekan berkas yang belum terindeks meta_version=2."""
    if not rel_folders or not os.path.isdir(storage_root):
        return 0
    target_db = db_path or _db_path()
    scanned: List[Tuple[str, str, bool, int, int]] = []
    seen: Set[str] = set()
    for rel_folder in rel_folders:
        if len(scanned) >= max_files:
            break
        try:
            root_rel, root_abs = resolve_safe_storage_target(storage_root, rel_folder)
        except ValueError:
            continue
        if not os.path.isdir(root_abs):
            continue
        for dirpath, dirnames, filenames in os.walk(root_abs):
            dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in {".myserver_thumbs", "@eaDir", "#recycle"}]
            for fname in filenames:
                if fname.startswith("."):
                    continue
                ext = os.path.splitext(fname)[1].lower()
                is_img = ext in _VALID_THUMB_IMG_EXTS
                is_vid = ext in _VALID_THUMB_VIDEO_EXTS
                if not is_img and not is_vid:
                    continue
                abs_p = os.path.join(dirpath, fname)
                rel_sub = os.path.relpath(abs_p, storage_root).replace("\\", "/")
                if rel_sub in seen:
                    continue
                seen.add(rel_sub)
                try:
                    st = os.stat(abs_p)
                except OSError:
                    continue
                scanned.append((rel_sub, abs_p, is_vid, int(st.st_mtime), int(st.st_size)))
                if len(scanned) >= max_files:
                    break
            if len(scanned) >= max_files:
                break
    if not scanned:
        return 0
    cached = get_media_metadata_extended_batch([row[0] for row in scanned], db_path=target_db)
    to_queue: List[Tuple[str, str, bool, int, int, Optional[int]]] = []
    regeo_updates: List[Tuple[str, int, int, Optional[int], Optional[float], Optional[float], Optional[str]]] = []
    for safe_rel, abs_p, is_vid, fs_mtime, file_size in scanned:
        hit = cached.get(safe_rel)
        if hit and hit[0] == fs_mtime and hit[1] == file_size and hit[6] >= 4 and not str(hit[5] or "").startswith("Area "):
            continue
        if hit and hit[0] == fs_mtime and hit[1] == file_size and hit[6] >= 2:
            if hit[3] is not None and hit[4] is not None:
                regeo_updates.append((safe_rel, fs_mtime, file_size, hit[2], hit[3], hit[4], _reverse_geocode_offline(hit[3], hit[4])))
            elif str(hit[5] or "").startswith("Area "):
                regeo_updates.append((safe_rel, fs_mtime, file_size, hit[2], None, None, None))
            continue
        existing_taken = hit[2] if (hit and hit[0] == fs_mtime and hit[1] == file_size) else None
        to_queue.append((safe_rel, abs_p, is_vid, fs_mtime, file_size, existing_taken))
    if regeo_updates:
        upsert_media_metadata_extended_batch(regeo_updates, db_path=target_db)
    if not to_queue:
        return 0
    return _enqueue_metadata_prewarm(to_queue, db_path=target_db, force_start=force_start)


def trigger_auto_metadata_prewarm(
    db_path: Optional[str] = None,
    storage_root: Optional[str] = None,
    max_files: int = 8000,
) -> int:
    """Memicu background indexing metadata & GPS untuk semua folder Gallery terkonfigurasi."""
    target_db = db_path or _db_path()
    root_dir = storage_root or _storage_dir()
    folders = list_all_gallery_folders(db_path=target_db)
    if not folders:
        return 0
    return _queue_folders_metadata_prewarm(root_dir, folders, db_path=target_db, max_files=max_files)


def _metadata_index_stats_snapshot(db_path: Optional[str] = None) -> Dict[str, Any]:
    target_db = db_path or _db_path()
    db_stats = get_media_metadata_index_stats(db_path=target_db)
    with _META_PREWARM_LOCK:
        running = _META_PREWARM_RUNNING
        queued = _META_PREWARM_QUEUE.qsize()
        processed = _META_PREWARM_PROCESSED
        session_total = _META_PREWARM_SESSION_TOTAL
    if running and session_total > 0:
        pct = min(99, max(0, int(round((processed * 100.0) / float(session_total)))))
    elif db_stats["total_cached"] > 0:
        pct = min(100, max(0, int(round((db_stats["indexed_v2"] * 100.0) / float(db_stats["total_cached"])))))
    else:
        pct = 100 if not running else 0
    return {
        **db_stats,
        "running": running,
        "queued": queued,
        "processed": processed,
        "session_total": session_total,
        "percent": pct,
    }


def _enqueue_file_prewarm_if_media(canonical_rel: str, target_file: str, size: int = 256) -> int:
    ext = os.path.splitext(target_file)[1].lower()
    is_vid = ext in _VALID_THUMB_VIDEO_EXTS
    if ext not in _VALID_THUMB_IMG_EXTS and not is_vid:
        return 0
    if "unittest" in sys.modules or "pytest" in sys.modules:
        return 0
    queued = _enqueue_thumbnail_prewarm([(canonical_rel, target_file)], size=256)
    if not is_vid and ext not in _THUMB_PREVIEW_SKIP_EXTS:
        queued += _enqueue_thumbnail_prewarm([(canonical_rel, target_file)], size=1920)
    try:
        st = os.stat(target_file)
        _enqueue_metadata_prewarm([(canonical_rel, target_file, is_vid, int(st.st_mtime), int(st.st_size), None)])
    except OSError:
        pass
    return queued


def _queue_folders_prewarm(
    storage_root: str,
    rel_folders: List[str],
    max_files: int = 4000,
    size: int = 256,
    sizes: Optional[Tuple[int, ...]] = None,
    force_start: bool = False,
) -> int:
    """Kumpulkan berkas media terbaru dari folder Gallery terpilih dan pre-warm thumbnail (256) + preview HD (1920)."""
    target_sizes = tuple(sizes) if sizes is not None else (256, 1920)
    collected: List[Tuple[int, str, str, bool, str]] = []
    seen: Set[str] = set()
    scan_cap = max(max_files * 2, max_files)
    for raw_rel in rel_folders:
        if len(collected) >= scan_cap:
            break
        try:
            canon_rel, base_abs = resolve_safe_storage_target(storage_root, str(raw_rel))
        except ValueError:
            continue
        if not canon_rel or not os.path.isdir(base_abs):
            continue
        for root_dir, dirnames, filenames in os.walk(base_abs):
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            for fn in filenames:
                if fn.startswith("."):
                    continue
                ext = os.path.splitext(fn)[1].lower()
                is_vid = ext in _VALID_THUMB_VIDEO_EXTS
                if ext not in _VALID_THUMB_IMG_EXTS and not is_vid:
                    continue
                full_p = os.path.join(root_dir, fn)
                rel_from_root = os.path.relpath(full_p, storage_root).replace("\\", "/")
                if rel_from_root in seen:
                    continue
                try:
                    mtime = int(os.path.getmtime(full_p))
                except OSError:
                    continue
                seen.add(rel_from_root)
                collected.append((mtime, rel_from_root, full_p, is_vid, ext))
                if len(collected) >= scan_cap:
                    break
            if len(collected) >= scan_cap:
                break

    if not collected:
        return 0
    collected.sort(key=lambda item: item[0], reverse=True)
    collected = collected[:max_files]

    thumb_dir = _thumb_cache_dir()
    total_queued = 0
    # Prioritaskan semua thumbnail grid (256) terlebih dahulu, lalu preview HD (1920)
    ordered_sizes = sorted(set(int(s) for s in target_sizes))
    for sz in ordered_sizes:
        batch: List[Tuple[str, str]] = []
        for mtime, rel_from_root, full_p, is_vid, ext in collected:
            if sz > 512 and (is_vid or ext in _THUMB_PREVIEW_SKIP_EXTS):
                continue
            cache_key = _thumb_cache_key(rel_from_root, mtime, sz)
            if _find_cached_thumb(thumb_dir, cache_key) is not None:
                continue
            batch.append((rel_from_root, full_p))
        if batch:
            total_queued += _enqueue_thumbnail_prewarm(batch, size=sz, force_start=force_start)
    return total_queued


def trigger_auto_gallery_prewarm(
    db_path: Optional[str] = None,
    storage_root: Optional[str] = None,
    max_files: int = 4000,
    force_start: bool = False,
) -> int:
    """Scan otomatis semua folder Gallery terdaftar dan isi cache thumbnail + preview di latar belakang."""
    resolved_db = db_path or _db_path()
    resolved_storage = storage_root or _storage_dir()
    folders = list_all_gallery_folders(db_path=resolved_db)
    if not folders:
        return 0
    return _queue_folders_prewarm(
        resolved_storage,
        folders,
        max_files=max_files,
        sizes=(256, 1920),
        force_start=force_start,
    )


def _thumb_cache_stats_snapshot(thumb_dir: str) -> Dict[str, Any]:
    file_count = 0
    total_bytes = 0
    if os.path.isdir(thumb_dir):
        try:
            with os.scandir(thumb_dir) as it:
                for entry in it:
                    name_low = entry.name.lower()
                    if not (name_low.endswith(".webp") or name_low.endswith(".jpg")):
                        continue
                    try:
                        if entry.is_file(follow_symlinks=False):
                            file_count += 1
                            total_bytes += int(entry.stat(follow_symlinks=False).st_size)
                    except OSError:
                        pass
        except OSError:
            pass
    with _THUMB_PREWARM_LOCK:
        prewarm_queued = _THUMB_PREWARM_QUEUE.qsize()
        prewarm_running = _THUMB_PREWARM_RUNNING
        prewarm_processed = _THUMB_PREWARM_PROCESSED
        prewarm_session_total = _THUMB_PREWARM_SESSION_TOTAL
    if prewarm_running and prewarm_session_total > 0:
        prewarm_percent = min(99, max(0, int(round((prewarm_processed * 100.0) / float(prewarm_session_total)))))
    elif not prewarm_running and (prewarm_session_total > 0 or file_count > 0):
        prewarm_percent = 100
    else:
        prewarm_percent = 0
    max_bytes = _get_thumb_cache_max_bytes()
    usage_pct = round((total_bytes / float(max_bytes)) * 100.0, 2) if max_bytes > 0 else 0.0
    max_gb = max(1, int(round(max_bytes / float(1024 * 1024 * 1024))))
    return {
        "file_count": file_count,
        "total_bytes": total_bytes,
        "max_bytes": max_bytes,
        "max_gb": max_gb,
        "allowed_gb_options": list(THUMB_CACHE_ALLOWED_GB),
        "usage_percent": usage_pct,
        "prewarm_queued": prewarm_queued,
        "prewarm_running": prewarm_running,
        "prewarm_processed": prewarm_processed,
        "prewarm_session_total": prewarm_session_total,
        "prewarm_percent": prewarm_percent,
    }


class ThumbCacheSettingsRequest(BaseModel):
    max_gb: int


@router.put("/thumbnails/settings")
def update_thumbnail_cache_settings(
    req: ThumbCacheSettingsRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Mengubah batas maksimum disk cache thumbnail (1, 2, 5, 10, 25, atau 100 GB; khusus admin)."""
    _eff_user, _allowed, is_admin = _resolve_authenticated_acl(current_user, None, None)
    if not is_admin:
        raise HTTPException(status_code=403, detail="Hanya admin yang dapat mengubah pengaturan cache thumbnail.")
    gb = int(getattr(req, "max_gb", 0) or 0)
    if gb not in THUMB_CACHE_ALLOWED_GB:
        raise HTTPException(status_code=400, detail=f"Pilihan batas cache tidak valid. Pilih: {list(THUMB_CACHE_ALLOWED_GB)} GB.")
    set_system_setting("thumb_cache_max_gb", str(gb), db_path=_db_path())
    thumb_dir = _thumb_cache_dir()
    pruned_count, freed_bytes = _prune_thumb_cache(thumb_dir, max_bytes=gb * 1024 * 1024 * 1024, force=True)
    return {
        "pruned_count": pruned_count,
        "freed_bytes": freed_bytes,
        **_thumb_cache_stats_snapshot(thumb_dir),
    }


@router.get("/thumbnails/stats")
def get_thumbnail_cache_stats(current_user: Dict[str, Any] = Depends(get_current_user)):
    """Statistik pemakaian disk cache thumbnail & status antrean pre-warm (khusus admin)."""
    _eff_user, _allowed, is_admin = _resolve_authenticated_acl(current_user, None, None)
    if not is_admin:
        raise HTTPException(status_code=403, detail="Hanya admin yang dapat mengelola cache thumbnail.")
    return _thumb_cache_stats_snapshot(_thumb_cache_dir())


@router.post("/thumbnails/clear")
def clear_thumbnail_cache(current_user: Dict[str, Any] = Depends(get_current_user)):
    """Menghapus seluruh berkas cache thumbnail di disk (khusus admin)."""
    _eff_user, _allowed, is_admin = _resolve_authenticated_acl(current_user, None, None)
    if not is_admin:
        raise HTTPException(status_code=403, detail="Hanya admin yang dapat membersihkan cache thumbnail.")
    thumb_dir = _thumb_cache_dir()
    deleted_count = 0
    freed_bytes = 0
    if os.path.isdir(thumb_dir):
        with _THUMB_PRUNE_LOCK:
            try:
                with os.scandir(thumb_dir) as it:
                    for entry in it:
                        name_low = entry.name.lower()
                        if not (name_low.endswith(".webp") or name_low.endswith(".jpg") or ".tmp." in name_low):
                            continue
                        try:
                            if entry.is_file(follow_symlinks=False):
                                sz = int(entry.stat(follow_symlinks=False).st_size)
                                os.remove(entry.path)
                                deleted_count += 1
                                freed_bytes += sz
                        except OSError:
                            pass
            except OSError:
                pass
    return {
        "deleted_count": deleted_count,
        "freed_bytes": freed_bytes,
        **_thumb_cache_stats_snapshot(thumb_dir),
    }


@router.post("/thumbnails/prewarm")
def prewarm_thumbnail_cache(current_user: Dict[str, Any] = Depends(get_current_user)):
    """Memicu pre-warm cache thumbnail Gallery di latar belakang tanpa menahan RAM (khusus admin)."""
    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(current_user, None, None)
    if not is_admin:
        raise HTTPException(status_code=403, detail="Hanya admin yang dapat menjalankan pre-warm thumbnail.")
    db_path = _db_path()
    user_rec = _resolve_caller_user_record(current_user, eff_user, db_path=db_path)
    uid = user_rec.get("id") if user_rec else None
    storage_root = _storage_dir()

    folders = _load_gallery_folders_pref(uid, db_path)
    if not folders and os.path.isdir(storage_root):
        try:
            with os.scandir(storage_root) as it:
                for entry in it:
                    if entry.name.startswith(".") or not entry.is_dir(follow_symlinks=False):
                        continue
                    perm = resolve_effective_path_permission(entry.name, user_rec, allowed_list, is_admin, db_path=db_path)
                    if perm["level"] != "none":
                        folders.append(entry.name)
        except OSError:
            pass

    queued = _queue_folders_prewarm(storage_root, folders, max_files=4000, sizes=(256, 1920))
    snap = _thumb_cache_stats_snapshot(_thumb_cache_dir())
    return {
        "queued": queued,
        "folders": folders,
        **snap,
    }


@router.get("/metadata/stats")
def get_metadata_index_stats_endpoint(current_user: Dict[str, Any] = Depends(get_current_user)):
    """Mengambil statistik indeks metadata & lokasi GPS Gallery (khusus admin)."""
    _eff_user, _allowed, is_admin = _resolve_authenticated_acl(current_user, None, None)
    if not is_admin:
        raise HTTPException(status_code=403, detail="Hanya admin yang dapat melihat status indeks metadata.")
    return _metadata_index_stats_snapshot(db_path=_db_path())


@router.post("/metadata/prewarm")
def prewarm_metadata_index_endpoint(current_user: Dict[str, Any] = Depends(get_current_user)):
    """Memicu background indexing metadata & lokasi GPS untuk seluruh folder Gallery (khusus admin)."""
    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(current_user, None, None)
    if not is_admin:
        raise HTTPException(status_code=403, detail="Hanya admin yang dapat menjalankan indexing metadata.")
    db_path = _db_path()
    user_rec = _resolve_caller_user_record(current_user, eff_user, db_path=db_path)
    uid = user_rec.get("id") if user_rec else None
    storage_root = _storage_dir()

    folders = list_all_gallery_folders(db_path=db_path)
    if not folders:
        folders = _load_gallery_folders_pref(uid, db_path)
    if not folders and os.path.isdir(storage_root):
        try:
            with os.scandir(storage_root) as it:
                for entry in it:
                    if entry.name.startswith(".") or not entry.is_dir(follow_symlinks=False):
                        continue
                    perm = resolve_effective_path_permission(entry.name, user_rec, allowed_list, is_admin, db_path=db_path)
                    if perm["level"] != "none":
                        folders.append(entry.name)
        except OSError:
            pass

    queued = _queue_folders_metadata_prewarm(storage_root, folders, db_path=db_path, max_files=8000)
    snap = _metadata_index_stats_snapshot(db_path=db_path)
    return {
        "queued": queued,
        "folders": folders,
        **snap,
    }


def _resolve_thumb_permission_cached(
    canonical_rel: str,
    eff_user: str,
    allowed_list: Optional[List[str]],
    is_admin: bool,
    current_user: Dict[str, Any],
) -> bool:
    """Cache izin baca thumbnail per path kanonik selama 5 detik (tanpa kebocoran sibling single-file share)."""
    if canonical_rel.startswith(".trash/"):
        if not _can_access_trash_entry(_storage_dir(), canonical_rel, eff_user, is_admin):
            return False
    if is_admin and not allowed_list:
        return True
    cache_key = (str(eff_user or ""), bool(is_admin), tuple(allowed_list or ()), canonical_rel)
    now_mono = time.monotonic()
    if not ("unittest" in sys.modules or "pytest" in sys.modules):
        with _THUMB_ACL_CACHE_LOCK:
            cached = _THUMB_ACL_CACHE.get(cache_key)
            if cached and (now_mono - cached[1]) < 5.0:
                return cached[0]
    user_rec = _resolve_caller_user_record(current_user, eff_user)
    perm = resolve_effective_path_permission(canonical_rel, user_rec, allowed_list, is_admin)
    allowed = perm["level"] != "none"
    with _THUMB_ACL_CACHE_LOCK:
        if len(_THUMB_ACL_CACHE) >= 1024:
            _THUMB_ACL_CACHE.clear()
        _THUMB_ACL_CACHE[cache_key] = (allowed, now_mono)
    return allowed


def _touch_thumb_atime_if_stale(hit_path: str) -> None:
    """Hindari disk write di setiap request: perbarui atime hanya jika lebih tua dari 24 jam."""
    try:
        st = os.stat(hit_path)
        if (time.time() - st.st_atime) > 86400.0:
            os.utime(hit_path, None)
    except OSError:
        pass


@router.get("/thumbnail")
def get_file_thumbnail(
    path: str = Query(...),
    size: int = Query(default=256, ge=32, le=2048),
    v: Optional[str] = Query(default=None),
    m: Optional[int] = Query(default=None),
    username: Optional[str] = Query(default=None),
    allowed_disks: Optional[str] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user),
    request: Request = None,
):
    """
    Menghasilkan dan mengembalikan thumbnail gambar atau berkas dengan disk cache LRU 2 GB & ETag 304.
    """
    storage_root = _storage_dir()
    canonical_rel, target_file = _resolve_storage_or_400(storage_root, path)
    if not canonical_rel:
        raise HTTPException(status_code=400, detail="Path tidak boleh kosong")

    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(
        current_user,
        username,
        allowed_disks,
        allow_stream_scope=True,
        target_path=canonical_rel,
    )
    if not _resolve_thumb_permission_cached(canonical_rel, eff_user, allowed_list, is_admin, current_user):
        raise HTTPException(status_code=403, detail="Tidak diizinkan mengakses berkas.")

    ext = os.path.splitext(canonical_rel)[1].lower()
    if (
        ext not in _VALID_THUMB_IMG_EXTS
        and ext not in _VALID_THUMB_VIDEO_EXTS
        and ext not in _VALID_THUMB_AUDIO_EXTS
        and ext not in _VALID_THUMB_APK_EXTS
    ):
        raise HTTPException(status_code=415, detail=f"Pembuatan thumbnail tidak didukung untuk tipe berkas {ext}")

    thumb_dir = _thumb_cache_dir()
    if isinstance(m, (int, str)) and not isinstance(m, bool) and int(m) > 0:
        fast_key = _thumb_cache_key(canonical_rel, int(m), size)
        fast_etag = f'"{fast_key}"'
        fast_headers = {
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, max-age=604800, immutable",
            "ETag": fast_etag,
        }
        if (ext in _VALID_THUMB_AUDIO_EXTS or ext in _VALID_THUMB_APK_EXTS) and _has_cached_noart(thumb_dir, fast_key):
            return Response(status_code=404, headers={"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"})
        fast_hit = _find_cached_thumb(thumb_dir, fast_key)
        if fast_hit is not None:
            hit_path, hit_mime = fast_hit
            _touch_thumb_atime_if_stale(hit_path)
            if_none_match = request.headers.get("if-none-match") if hasattr(request, "headers") else None
            if if_none_match and fast_etag in if_none_match:
                return Response(status_code=304, headers=fast_headers)
            return FileResponse(hit_path, media_type=hit_mime, headers=fast_headers)

    if not os.path.exists(target_file):
        raise HTTPException(status_code=404, detail="Berkas tidak ditemukan")
    if os.path.isdir(target_file):
        raise HTTPException(status_code=400, detail="Target adalah direktori, bukan berkas.")

    file_mtime = int(os.path.getmtime(target_file))
    cache_key = _thumb_cache_key(canonical_rel, file_mtime, size)
    etag = f'"{cache_key}"'
    resp_headers = {
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, max-age=604800, immutable",
        "ETag": etag,
    }

    if (ext in _VALID_THUMB_AUDIO_EXTS or ext in _VALID_THUMB_APK_EXTS) and _has_cached_noart(thumb_dir, cache_key):
        return Response(status_code=404, headers={"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"})

    hit = _find_cached_thumb(thumb_dir, cache_key)
    if hit is not None:
        hit_path, hit_mime = hit
        _touch_thumb_atime_if_stale(hit_path)
        if_none_match = request.headers.get("if-none-match") if hasattr(request, "headers") else None
        if if_none_match and etag in if_none_match:
            return Response(status_code=304, headers=resp_headers)
        return FileResponse(hit_path, media_type=hit_mime, headers=resp_headers)

    try:
        out_path, out_mime, _ = _generate_thumbnail_to_disk(canonical_rel, target_file, size, thumb_dir, sem_timeout=10.0)
        return FileResponse(out_path, media_type=out_mime, headers=resp_headers)
    except HTTPException as http_exc:
        if (ext in _VALID_THUMB_AUDIO_EXTS or ext in _VALID_THUMB_APK_EXTS) and http_exc.status_code == 404:
            return Response(status_code=404, headers={"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"})
        raise
    except Exception as e:
        logger.error(f"Gagal generate thumbnail untuk {target_file}: {e}")
        raise HTTPException(status_code=500, detail=f"Gagal membuat thumbnail: {str(e)}")


class DeleteRequest(BaseModel):
    path: Optional[str] = None
    paths: Optional[List[str]] = None
    username: Optional[str] = None
    permanent: Optional[bool] = False
    job_id: Optional[str] = None


class TrashRestoreRequest(BaseModel):
    path: Optional[str] = None
    paths: Optional[List[str]] = None
    username: Optional[str] = None


class CheckConflictsRequest(BaseModel):
    src_paths: List[str]
    dest_dir: str
    op: Optional[str] = "copy"
    username: Optional[str] = None


class CopyMoveRequest(BaseModel):
    src_paths: List[str]
    dest_dir: str
    username: Optional[str] = None
    conflict_mode: Optional[str] = "rename"
    job_id: Optional[str] = None
    custom_names: Optional[Dict[str, str]] = None


_CLIPBOARD_JOBS: Dict[str, Dict[str, Any]] = {}
_CLIPBOARD_JOBS_LOCK = threading.Lock()
_CLIPBOARD_JOB_TTL_SEC = 300.0


class _ClipboardCancelledError(Exception):
    pass


def _clipboard_job_prune() -> None:
    now = time.monotonic()
    stale = [
        jid for jid, rec in _CLIPBOARD_JOBS.items()
        if rec.get("status") in ("done", "error", "cancelled") and (now - float(rec.get("updated_at") or now)) > _CLIPBOARD_JOB_TTL_SEC
    ]
    for jid in stale:
        _CLIPBOARD_JOBS.pop(jid, None)


def _clipboard_job_init(job_id: str, owner_key: str, op: str, total_bytes: int, total_items: int, is_admin: bool = False) -> None:
    clean_id = str(job_id or "").strip()
    if not clean_id:
        return
    now = time.monotonic()
    with _CLIPBOARD_JOBS_LOCK:
        _clipboard_job_prune()
        existing = _CLIPBOARD_JOBS.get(clean_id)
        if existing and existing.get("owner_key") and existing.get("owner_key") != str(owner_key or "") and not is_admin:
            raise HTTPException(status_code=403, detail="Not authorized to overwrite this transfer job")
        _CLIPBOARD_JOBS[clean_id] = {
            "job_id": clean_id,
            "owner_key": str(owner_key or ""),
            "op": str(op or "copy"),
            "status": "running",
            "cancel_requested": False,
            "total_bytes": max(0, int(total_bytes)),
            "copied_bytes": 0,
            "total_items": max(0, int(total_items)),
            "done_items": 0,
            "current_item": "",
            "error": None,
            "updated_at": now,
        }


def _clipboard_job_is_cancelled(job_id: Optional[str]) -> bool:
    clean_id = str(job_id or "").strip()
    if not clean_id:
        return False
    with _CLIPBOARD_JOBS_LOCK:
        rec = _CLIPBOARD_JOBS.get(clean_id)
        return bool(rec and rec.get("cancel_requested"))


def _sanitize_custom_base_name(raw_name: Any) -> str:
    clean = str(raw_name or "").strip()
    if (
        not clean
        or clean in (".", "..")
        or "/" in clean
        or "\\" in clean
        or "\x00" in clean
    ):
        raise HTTPException(status_code=400, detail="Nama baru tidak valid.")
    return clean


def _calc_dir_info_bounded(target_abs: str, max_entries: int = 20000, max_sec: float = 1.5) -> Tuple[int, int, int, bool]:
    total_size = 0
    file_count = 0
    folder_count = 0
    truncated = False
    deadline = time.monotonic() + max_sec
    stack = [target_abs]
    visited = 0
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    visited += 1
                    if visited > max_entries or time.monotonic() > deadline:
                        truncated = True
                        return total_size, file_count, folder_count, truncated
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            folder_count += 1
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            file_count += 1
                            total_size += max(0, int(entry.stat(follow_symlinks=False).st_size))
                    except OSError:
                        pass
        except OSError:
            pass
    return total_size, file_count, folder_count, truncated


def _count_delete_entries(resolved_targets: List[Tuple[str, str]], root_real: str, force_permanent: bool, max_entries: int = 50000, max_sec: float = 2.0) -> Tuple[int, int]:
    total_bytes = 0
    total_items = 0
    deadline = time.monotonic() + max_sec
    for canonical_rel, target_path in resolved_targets:
        if not canonical_rel or not os.path.exists(target_path) or target_path == root_real:
            continue
        in_trash = canonical_rel.startswith(".trash/")
        do_permanent = force_permanent or in_trash
        if not do_permanent or not os.path.isdir(target_path) or os.path.islink(target_path):
            total_items += 1
            try:
                if os.path.isfile(target_path) and not os.path.islink(target_path):
                    total_bytes += max(0, int(os.path.getsize(target_path)))
            except OSError:
                pass
            continue
        # Permanent directory delete: count nested entries for real progress
        dir_counted = False
        for root, dirs, files in os.walk(target_path, followlinks=False):
            if time.monotonic() > deadline or total_items > max_entries:
                total_items += 1
                dir_counted = True
                break
            for fname in files:
                total_items += 1
                fpath = os.path.join(root, fname)
                if not os.path.islink(fpath):
                    try:
                        total_bytes += max(0, int(os.path.getsize(fpath)))
                    except OSError:
                        pass
            total_items += len(dirs)
        if not dir_counted:
            total_items += 1
    return total_bytes, max(1, total_items)


def _rmtree_tracked(target_path: str, on_step=None, should_cancel=None) -> None:
    if should_cancel is not None and should_cancel():
        raise _ClipboardCancelledError("Cancelled")
    if os.path.islink(target_path):
        os.unlink(target_path)
        if on_step is not None:
            on_step(0, os.path.basename(target_path))
        return
    for root, dirs, files in os.walk(target_path, topdown=False, followlinks=False):
        for fname in files:
            if should_cancel is not None and should_cancel():
                raise _ClipboardCancelledError("Cancelled")
            fpath = os.path.join(root, fname)
            fsize = 0
            try:
                if not os.path.islink(fpath):
                    fsize = max(0, int(os.path.getsize(fpath)))
            except OSError:
                fsize = 0
            os.remove(fpath)
            if on_step is not None:
                on_step(fsize, fname)
        for dname in dirs:
            if should_cancel is not None and should_cancel():
                raise _ClipboardCancelledError("Cancelled")
            dpath = os.path.join(root, dname)
            if os.path.islink(dpath):
                os.unlink(dpath)
            else:
                os.rmdir(dpath)
            if on_step is not None:
                on_step(0, dname)
    if should_cancel is not None and should_cancel():
        raise _ClipboardCancelledError("Cancelled")
    os.rmdir(target_path)
    if on_step is not None:
        on_step(0, os.path.basename(target_path))


def _clipboard_job_add_bytes(job_id: Optional[str], delta_bytes: int, current_item: Optional[str] = None, done_items: Optional[int] = None) -> None:
    clean_id = str(job_id or "").strip()
    if not clean_id:
        return
    now = time.monotonic()
    with _CLIPBOARD_JOBS_LOCK:
        rec = _CLIPBOARD_JOBS.get(clean_id)
        if not rec:
            return
        if delta_bytes > 0:
            rec["copied_bytes"] = int(rec.get("copied_bytes") or 0) + int(delta_bytes)
        if current_item is not None:
            rec["current_item"] = str(current_item)
        if done_items is not None:
            rec["done_items"] = max(0, int(done_items))
        rec["updated_at"] = now


def _clipboard_job_finish(job_id: Optional[str], status: str = "done", error: Optional[str] = None) -> None:
    clean_id = str(job_id or "").strip()
    if not clean_id:
        return
    now = time.monotonic()
    with _CLIPBOARD_JOBS_LOCK:
        rec = _CLIPBOARD_JOBS.get(clean_id)
        if not rec:
            return
        rec["status"] = status
        if status == "done" and int(rec.get("total_bytes") or 0) > 0:
            rec["copied_bytes"] = max(int(rec.get("copied_bytes") or 0), int(rec.get("total_bytes") or 0))
        if status == "done":
            rec["done_items"] = int(rec.get("total_items") or rec.get("done_items") or 0)
        rec["error"] = error
        rec["updated_at"] = now


def _calc_path_bytes(path: str) -> int:
    try:
        if not os.path.exists(path):
            return 0
        if os.path.isfile(path) or os.path.islink(path):
            return max(0, int(os.path.getsize(path)))
        total = 0
        for root, _, files in os.walk(path):
            for fname in files:
                fpath = os.path.join(root, fname)
                if os.path.islink(fpath):
                    continue
                try:
                    total += max(0, int(os.path.getsize(fpath)))
                except OSError:
                    pass
        return total
    except OSError:
        return 0


def _copy_file_chunked(src: str, dst: str, on_bytes=None, chunk_size: int = 1024 * 1024, should_cancel=None) -> None:
    os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
    completed = False
    try:
        with open(src, "rb") as fsrc, open(dst, "wb") as fdst:
            while True:
                if should_cancel is not None and should_cancel():
                    raise _ClipboardCancelledError("Cancelled")
                buf = fsrc.read(chunk_size)
                if not buf:
                    break
                fdst.write(buf)
                if on_bytes is not None:
                    on_bytes(len(buf))
        completed = True
    finally:
        if not completed:
            try:
                if os.path.exists(dst):
                    os.remove(dst)
            except OSError:
                pass
    try:
        shutil.copystat(src, dst)
    except OSError:
        pass


def _copy_tree_chunked(src_dir: str, dst_dir: str, on_bytes=None, should_cancel=None) -> None:
    os.makedirs(dst_dir, exist_ok=True)
    for entry in os.scandir(src_dir):
        if should_cancel is not None and should_cancel():
            raise _ClipboardCancelledError("Cancelled")
        src_entry = entry.path
        dst_entry = os.path.join(dst_dir, entry.name)
        if entry.is_dir(follow_symlinks=False):
            _copy_tree_chunked(src_entry, dst_entry, on_bytes=on_bytes, should_cancel=should_cancel)
        elif entry.is_file(follow_symlinks=False):
            _copy_file_chunked(src_entry, dst_entry, on_bytes=on_bytes, should_cancel=should_cancel)
    try:
        shutil.copystat(src_dir, dst_dir)
    except OSError:
        pass


@router.post("/clipboard-cancel/{job_id}")
def cancel_clipboard_job(
    job_id: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    clean_id = str(job_id or "").strip()
    if not clean_id:
        return {"ok": False, "found": False}
    caller_key, is_admin = _resolve_clipboard_owner(current_user)
    with _CLIPBOARD_JOBS_LOCK:
        rec = _CLIPBOARD_JOBS.get(clean_id)
        if not rec:
            return {"ok": False, "found": False}
        if rec.get("owner_key") and rec.get("owner_key") != caller_key and not is_admin:
            raise HTTPException(status_code=403, detail="Not authorized to cancel this transfer")
        rec["cancel_requested"] = True
        if rec.get("status") == "running":
            rec["status"] = "cancelled"
        rec["updated_at"] = time.monotonic()
    return {"ok": True, "found": True, "job_id": clean_id}


@router.get("/clipboard-progress/{job_id}")
def get_clipboard_progress(
    job_id: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    clean_id = str(job_id or "").strip()
    if not clean_id:
        return {"found": False}
    caller_key, is_admin = _resolve_clipboard_owner(current_user)
    with _CLIPBOARD_JOBS_LOCK:
        _clipboard_job_prune()
        rec = _CLIPBOARD_JOBS.get(clean_id)
        if not rec:
            return {"found": False}
        if rec.get("owner_key") and rec.get("owner_key") != caller_key and not is_admin:
            return {"found": False}
        total_b = int(rec.get("total_bytes") or 0)
        copied_b = int(rec.get("copied_bytes") or 0)
        status = str(rec.get("status") or "running")
        if total_b > 0:
            pct = 100 if status == "done" else min(99, int((copied_b * 100) / total_b))
        else:
            total_i = int(rec.get("total_items") or 0)
            done_i = int(rec.get("done_items") or 0)
            pct = 100 if status == "done" else (min(99, int((done_i * 100) / total_i)) if total_i > 0 else 0)
        return {
            "found": True,
            "job_id": clean_id,
            "op": rec.get("op"),
            "status": status,
            "total_bytes": total_b,
            "copied_bytes": min(total_b, copied_b) if total_b > 0 else copied_b,
            "percent": pct,
            "total_items": int(rec.get("total_items") or 0),
            "done_items": int(rec.get("done_items") or 0),
            "current_item": rec.get("current_item") or "",
            "error": rec.get("error"),
        }


class DesktopClipboardCopyRequest(BaseModel):
    paths: List[str]
    username: Optional[str] = None


class TouchRequest(BaseModel):
    path: str
    username: Optional[str] = None


@router.post("/touch")
def create_empty_file(
    req: TouchRequest,
    username: Optional[str] = Query(default=None),
    allowed_disks: Optional[str] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Membuat berkas baru kosong di dalam direktori target storage."""
    storage_root = _storage_dir()
    canonical_rel, target_path = _resolve_storage_or_400(storage_root, req.path)
    if not canonical_rel:
        raise HTTPException(status_code=400, detail="Path berkas tidak boleh kosong")

    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(
        current_user, username or req.username, allowed_disks
    )
    if _is_protected_trash_meta_rel(canonical_rel) or (not is_admin and _is_trash_rel(canonical_rel)):
        raise HTTPException(status_code=403, detail="Tidak diizinkan membuat berkas di dalam Trash.")
    user_rec = _resolve_caller_user_record(current_user, eff_user)
    db_path = _db_path()
    perm = resolve_effective_path_permission(canonical_rel, user_rec, allowed_list, is_admin, db_path=db_path)
    if (not is_admin and not canonical_rel) or perm["level"] not in ("system_admin", "owner", "administrator", "editor"):
        raise HTTPException(status_code=403, detail="Tidak diizinkan membuat berkas di luar otorisasi pengguna.")

    parent_dir = os.path.dirname(target_path)
    os.makedirs(parent_dir, exist_ok=True)

    base_dir = os.path.dirname(canonical_rel)
    orig_name = os.path.basename(canonical_rel)
    name_no_ext, ext = os.path.splitext(orig_name)
    counter = 1
    actual_rel = canonical_rel
    actual_path = target_path
    while os.path.exists(actual_path):
        new_name = f"{name_no_ext} ({counter}){ext}"
        cand_rel = f"{base_dir}/{new_name}" if base_dir else new_name
        actual_rel, actual_path = _resolve_storage_or_400(storage_root, cand_rel)
        cand_perm = resolve_effective_path_permission(actual_rel, user_rec, allowed_list, is_admin, db_path=db_path)
        if (not is_admin and not actual_rel) or cand_perm["level"] not in ("system_admin", "owner", "administrator", "editor"):
            raise HTTPException(status_code=403, detail="Tidak diizinkan membuat berkas di luar otorisasi pengguna.")
        counter += 1

    actual_rel, actual_path = _resolve_storage_or_400(storage_root, actual_rel)
    final_perm = resolve_effective_path_permission(actual_rel, user_rec, allowed_list, is_admin, db_path=db_path)
    if (not is_admin and not actual_rel) or final_perm["level"] not in ("system_admin", "owner", "administrator", "editor"):
        raise HTTPException(status_code=403, detail="Tidak diizinkan membuat berkas di luar otorisasi pengguna.")

    with open(actual_path, "w", encoding="utf-8") as f:
        pass
    if final_perm["level"] == "editor":
        caller_uid = user_rec.get("id") if user_rec else None
        if caller_uid is not None:
            record_internal_share_upload(actual_rel, int(caller_uid), eff_user, is_dir=False, db_path=db_path)
    invalidate_disk_usage_cache()

    try:
        log_activity(None, None, "STORAGE_TOUCH", f"User '{eff_user or 'anonymous'}' membuat berkas baru '{actual_rel}'", {"path": actual_rel})
    except Exception:
        pass

    return {"success": True, "created_path": actual_rel, "filename": os.path.basename(actual_rel)}


@router.post("/check-conflicts")
def check_copy_move_conflicts(
    req: CheckConflictsRequest,
    username: Optional[str] = Query(default=None),
    allowed_disks: Optional[str] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Mendeteksi konflik nama atau folder-dalam-dirinya-sendiri sebelum Copy/Move."""
    if not req.src_paths:
        raise HTTPException(status_code=400, detail="Daftar berkas sumber tidak boleh kosong")

    op = str(req.op or "copy").strip().lower()
    if op not in ("copy", "move"):
        op = "copy"

    storage_root = _storage_dir()
    eff_req_user = (username if isinstance(username, str) else None) or req.username
    eff_allowed = allowed_disks if isinstance(allowed_disks, str) else None
    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(
        current_user, eff_req_user, eff_allowed
    )
    user_rec = _resolve_caller_user_record(current_user, eff_user)
    db_path = _db_path()

    dest_rel, dest_full = _resolve_storage_or_400(storage_root, req.dest_dir)
    if _is_protected_trash_meta_rel(dest_rel) or (not is_admin and _is_trash_rel(dest_rel)):
        raise HTTPException(status_code=403, detail="Tidak diizinkan menyalin atau memindahkan ke dalam Trash.")
    dest_perm = resolve_effective_path_permission(dest_rel, user_rec, allowed_list, is_admin, db_path=db_path)
    allowed_dest_levels = ("system_admin", "owner", "administrator") if op == "move" else ("system_admin", "owner", "administrator", "editor")
    if (not is_admin and not dest_rel) or dest_perm["level"] not in allowed_dest_levels:
        raise HTTPException(status_code=403, detail="Tidak diizinkan ke direktori tujuan.")

    conflicts = []
    blocked_into_self = []
    same_dir_move = []
    dest_abs = os.path.abspath(dest_full)

    for s in req.src_paths:
        src_rel, src_full = _resolve_storage_or_400(storage_root, s)
        if not src_rel or not os.path.exists(src_full):
            continue
        if src_rel.startswith(".trash/") and not _can_access_trash_entry(storage_root, src_rel, eff_user, is_admin):
            raise HTTPException(status_code=403, detail="Tidak diizinkan mengakses item Trash milik pengguna lain.")
        src_perm = resolve_effective_path_permission(src_rel, user_rec, allowed_list, is_admin, db_path=db_path)
        if (not is_admin and not src_rel) or src_perm["level"] == "none":
            raise HTTPException(status_code=403, detail="Tidak diizinkan mengakses berkas sumber terlarang.")

        src_abs = os.path.abspath(src_full)
        base_name = os.path.basename(src_abs)
        is_src_dir = os.path.isdir(src_abs)

        if is_src_dir and (dest_abs == src_abs or dest_abs.startswith(src_abs + os.sep)):
            blocked_into_self.append(src_rel)
            continue

        if op == "move" and os.path.dirname(src_abs) == dest_abs:
            same_dir_move.append(src_rel)
            continue

        target_rel = f"{dest_rel}/{base_name}" if dest_rel else base_name
        _, target_item = _resolve_storage_or_400(storage_root, target_rel)
        if os.path.exists(target_item):
            tgt_abs = os.path.abspath(target_item)
            is_dst_dir = os.path.isdir(tgt_abs)
            try:
                src_st = os.stat(src_abs)
                src_size = 0 if is_src_dir else int(src_st.st_size)
                src_mtime = int(src_st.st_mtime)
            except OSError:
                src_size = 0
                src_mtime = 0
            try:
                dst_st = os.stat(tgt_abs)
                dst_size = 0 if is_dst_dir else int(dst_st.st_size)
                dst_mtime = int(dst_st.st_mtime)
            except OSError:
                dst_size = 0
                dst_mtime = 0
            conflicts.append({
                "name": base_name,
                "src_path": src_rel,
                "target_path": target_rel,
                "src_is_dir": is_src_dir,
                "dst_is_dir": is_dst_dir,
                "src_size": src_size,
                "dst_size": dst_size,
                "src_mtime": src_mtime,
                "dst_mtime": dst_mtime,
                "same_path": src_abs == tgt_abs,
            })

    return {
        "has_conflicts": len(conflicts) > 0,
        "conflicts": conflicts,
        "blocked_into_self": blocked_into_self,
        "same_dir_move": same_dir_move,
    }


@router.post("/copy")
def copy_files_or_folders(
    req: CopyMoveRequest,
    username: Optional[str] = Query(default=None),
    allowed_disks: Optional[str] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Menyalin berkas atau direktori (Ctrl+C & Ctrl+V) ke direktori tujuan."""
    if not req.src_paths:
        raise HTTPException(status_code=400, detail="Daftar berkas sumber tidak boleh kosong")

    raw_mode = str(req.conflict_mode or "rename").strip().lower()
    if raw_mode not in ("rename", "overwrite", "skip"):
        raise HTTPException(status_code=400, detail="conflict_mode tidak valid (gunakan rename, overwrite, atau skip).")

    storage_root = _storage_dir()
    eff_req_user = (username if isinstance(username, str) else None) or req.username
    eff_allowed = allowed_disks if isinstance(allowed_disks, str) else None
    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(
        current_user, eff_req_user, eff_allowed
    )
    user_rec = _resolve_caller_user_record(current_user, eff_user)
    db_path = _db_path()

    dest_rel, dest_full = _resolve_storage_or_400(storage_root, req.dest_dir)
    if _is_protected_trash_meta_rel(dest_rel) or (not is_admin and _is_trash_rel(dest_rel)):
        raise HTTPException(status_code=403, detail="Tidak diizinkan menyalin ke dalam Trash.")
    dest_perm = resolve_effective_path_permission(dest_rel, user_rec, allowed_list, is_admin, db_path=db_path)
    if (not is_admin and not dest_rel) or dest_perm["level"] not in ("system_admin", "owner", "administrator", "editor"):
        raise HTTPException(status_code=403, detail="Tidak diizinkan menyalin ke direktori tujuan.")

    eff_mode = "rename" if dest_perm["level"] == "editor" else raw_mode

    validated_srcs = []
    for s in req.src_paths:
        src_rel, src_full = _resolve_storage_or_400(storage_root, s)
        if src_rel.startswith(".trash/") and not _can_access_trash_entry(storage_root, src_rel, eff_user, is_admin):
            raise HTTPException(status_code=403, detail="Tidak diizinkan menyalin item Trash milik pengguna lain.")
        src_perm = resolve_effective_path_permission(src_rel, user_rec, allowed_list, is_admin, db_path=db_path)
        if (not is_admin and not src_rel) or src_perm["level"] == "none":
            raise HTTPException(status_code=403, detail="Tidak diizinkan menyalin berkas dari direktori sumber terlarang.")
        if src_rel:
            validated_srcs.append((src_rel, src_full))

    os.makedirs(dest_full, exist_ok=True)

    job_id = str(req.job_id or "").strip() or None
    owner_key, owner_is_admin = _resolve_clipboard_owner(current_user)
    if job_id:
        existing_srcs = [sf for _, sf in validated_srcs if os.path.exists(sf)]
        total_bytes = sum(_calc_path_bytes(sf) for sf in existing_srcs)
        _clipboard_job_init(job_id, owner_key, "copy", total_bytes, len(existing_srcs), is_admin=owner_is_admin)

    raw_custom_names = req.custom_names if isinstance(req.custom_names, dict) else {}
    custom_names: Dict[str, str] = {}
    for k, v in raw_custom_names.items():
        if v is not None and str(v).strip():
            norm_k = str(k or "").replace("\\", "/").strip("/")
            custom_names[norm_k] = _sanitize_custom_base_name(v)

    caller_uid = user_rec.get("id") if user_rec else None
    copied_items = []
    skipped_items = []
    failed_err = None
    cancelled = False
    _should_cancel = (lambda: _clipboard_job_is_cancelled(job_id)) if job_id else None
    dest_abs_root = os.path.abspath(dest_full)
    try:
        for src_rel, src_full in validated_srcs:
            if _should_cancel is not None and _should_cancel():
                cancelled = True
                break
            if not os.path.exists(src_full):
                continue

            src_abs_check = os.path.abspath(src_full)
            if os.path.isdir(src_abs_check) and (dest_abs_root == src_abs_check or dest_abs_root.startswith(src_abs_check + os.sep)):
                skipped_items.append(os.path.basename(src_full))
                continue

            base_name = custom_names.get(src_rel) or os.path.basename(src_full)
            target_rel = f"{dest_rel}/{base_name}" if dest_rel else base_name
            target_rel_checked, target_item = _resolve_storage_or_400(storage_root, target_rel)
            if _is_protected_trash_meta_rel(target_rel_checked) or (not is_admin and _is_trash_rel(target_rel_checked)):
                raise HTTPException(status_code=403, detail="Tidak diizinkan menyalin ke dalam Trash.")
            target_perm = resolve_effective_path_permission(target_rel_checked, user_rec, allowed_list, is_admin, db_path=db_path)
            if target_perm["level"] not in ("system_admin", "owner", "administrator", "editor"):
                raise HTTPException(status_code=403, detail="Tidak diizinkan menyalin ke target terlarang.")

            if os.path.exists(target_item):
                if eff_mode == "skip":
                    skipped_items.append(base_name)
                    if job_id:
                        _clipboard_job_add_bytes(job_id, _calc_path_bytes(src_full), current_item=base_name, done_items=len(copied_items) + len(skipped_items))
                    continue
                elif eff_mode == "overwrite":
                    src_abs = os.path.abspath(src_full)
                    tgt_abs = os.path.abspath(target_item)
                    if src_abs == tgt_abs:
                        skipped_items.append(base_name)
                        if job_id:
                            _clipboard_job_add_bytes(job_id, _calc_path_bytes(src_full), current_item=base_name, done_items=len(copied_items) + len(skipped_items))
                        continue
                    if os.path.isdir(src_abs) and os.path.commonpath([src_abs, tgt_abs]) == src_abs:
                        skipped_items.append(base_name)
                        continue
                    if os.path.isdir(tgt_abs) and not os.path.isdir(src_abs):
                        skipped_items.append(base_name)
                        continue
                    if os.path.isdir(tgt_abs):
                        shutil.rmtree(tgt_abs)
                    else:
                        os.remove(tgt_abs)
                else:
                    name_no_ext, ext = os.path.splitext(base_name)
                    counter = 1
                    if os.path.dirname(src_full) == dest_full:
                        cand = f"{name_no_ext} - Copy{ext}"
                        target_rel_checked, target_item = _resolve_storage_or_400(storage_root, f"{dest_rel}/{cand}" if dest_rel else cand)
                    while os.path.exists(target_item):
                        cand = f"{name_no_ext} - Copy ({counter}){ext}"
                        target_rel_checked, target_item = _resolve_storage_or_400(storage_root, f"{dest_rel}/{cand}" if dest_rel else cand)
                        counter += 1

            try:
                is_dir_src = os.path.isdir(src_full)
                _on_b = (lambda n, _bn=base_name: _clipboard_job_add_bytes(job_id, n, current_item=_bn)) if job_id else None
                if is_dir_src:
                    _copy_tree_chunked(src_full, target_item, on_bytes=_on_b, should_cancel=_should_cancel)
                else:
                    _copy_file_chunked(src_full, target_item, on_bytes=_on_b, should_cancel=_should_cancel)
                copied_items.append(os.path.basename(target_item))
                if job_id:
                    _clipboard_job_add_bytes(job_id, 0, current_item=base_name, done_items=len(copied_items) + len(skipped_items))
                if dest_perm["level"] == "editor" and caller_uid is not None:
                    record_internal_share_upload(target_rel_checked, int(caller_uid), eff_user, is_dir=is_dir_src, db_path=db_path)
            except _ClipboardCancelledError:
                cancelled = True
                if os.path.isdir(src_full) and os.path.exists(target_item):
                    shutil.rmtree(target_item, ignore_errors=True)
                break
            except Exception as e:
                failed_err = str(e)
                logger.error(f"Gagal menyalin {src_full} -> {target_item}: {e}")
    except HTTPException as he:
        failed_err = str(he.detail)
        raise
    finally:
        if job_id:
            final_st = "cancelled" if cancelled else ("error" if (failed_err and not copied_items and not skipped_items) else "done")
            _clipboard_job_finish(job_id, status=final_st, error=failed_err)

    if cancelled:
        invalidate_disk_usage_cache()
        return {
            "success": False,
            "cancelled": True,
            "copied_count": len(copied_items),
            "skipped_count": len(skipped_items),
            "items": copied_items,
            "detail": "Transfer cancelled.",
        }

    try:
        log_activity(None, None, "STORAGE_COPY", f"User '{eff_user or 'anonymous'}' menyalin {len(copied_items)} item ke '{dest_rel}'", {"count": len(copied_items), "dest": dest_rel, "conflict_mode": eff_mode})
    except Exception:
        pass

    invalidate_disk_usage_cache()
    return {
        "success": True,
        "copied_count": len(copied_items),
        "items": copied_items,
        "skipped_items": skipped_items,
        "conflict_mode": eff_mode,
    }


@router.post("/desktop-clipboard")
def copy_to_desktop_clipboard(
    req: DesktopClipboardCopyRequest,
    username: Optional[str] = Query(default=None),
    allowed_disks: Optional[str] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Menyiarkan item pilihan Web Explorer ke clipboard Desktop melalui SSE terautentikasi JWT."""
    raw_paths = [str(p or "").strip() for p in (req.paths or []) if str(p or "").strip()]
    if not raw_paths:
        raise HTTPException(status_code=400, detail="Daftar paths tidak boleh kosong.")

    storage_root = _storage_dir()
    eff_req_user = (username if isinstance(username, str) else None) or req.username
    eff_allowed = allowed_disks if isinstance(allowed_disks, str) else None
    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(
        current_user, eff_req_user, eff_allowed
    )
    user_rec = _resolve_caller_user_record(current_user, eff_user)
    db_path = _db_path()

    validated_items: List[Dict[str, Any]] = []
    for raw_p in raw_paths:
        rel_p, abs_p = _resolve_storage_or_400(storage_root, raw_p)
        if not rel_p:
            raise HTTPException(status_code=400, detail="Path tidak boleh kosong.")
        perm = resolve_effective_path_permission(rel_p, user_rec, allowed_list, is_admin, db_path=db_path)
        if perm["level"] == "none":
            raise HTTPException(status_code=403, detail="Tidak diizinkan menyalin item dari direktori terlarang.")
        if not os.path.exists(abs_p):
            raise HTTPException(status_code=404, detail="Berkas atau direktori tidak ditemukan.")
        is_dir = os.path.isdir(abs_p)
        validated_items.append({
            "relative_path": rel_p,
            "name": os.path.basename(abs_p),
            "is_dir": is_dir,
            "size": 0 if is_dir else os.path.getsize(abs_p),
        })

    delivered = publish_realtime_event(
        "desktop_clipboard_copy",
        {"username": eff_user, "items": validated_items},
        target_username=eff_user,
    )
    return {
        "success": True,
        "count": len(validated_items),
        "items": validated_items,
        "delivered": delivered,
    }


class OpenOnDesktopRequest(BaseModel):
    path: Optional[str] = ""
    relay_id: Optional[str] = None
    device_id: Optional[str] = ""
    username: Optional[str] = None
    target_username: Optional[str] = None
    start_seconds: Optional[float] = 0.0


class CrossOpenRespondRequest(BaseModel):
    decision: str


class CrossOpenPrefRequest(BaseModel):
    device_id: str
    allow_cross_open: bool = False


class ShareToDesktopRequest(BaseModel):
    path: Optional[str] = None
    relay_id: Optional[str] = None
    device_id: Optional[str] = ""
    target_username: Optional[str] = None
    is_folder_archive: Optional[bool] = False


_CROSS_OPEN_LOCK = threading.Lock()
_CROSS_OPEN_TTL_SEC = 60
_CROSS_OPEN_TOKEN_TTL_SEC = 300
_CROSS_OPEN_MAX_PENDING = 200
_CROSS_OPEN_REQUESTS: Dict[str, Dict[str, Any]] = {}
_CROSS_OPEN_TOKENS: Dict[str, Dict[str, Any]] = {}

_SHARE_RELAY_LOCK = threading.Lock()
_SHARE_RELAY_TTL_SEC = 900
_SHARE_RELAY_MAX_ITEMS = 120
_SHARE_RELAY_FILES: Dict[str, Dict[str, Any]] = {}
_SHARE_RELAY_TOKENS: Dict[str, Dict[str, Any]] = {}


def _share_relay_dir() -> str:
    base = os.path.dirname(os.path.abspath(_db_path()))
    out = os.path.join(base, "share_relay_staging")
    os.makedirs(out, exist_ok=True)
    return out


def _delete_relay_staging_file(file_path: Optional[str]) -> None:
    if not file_path:
        return
    try:
        real_root = os.path.realpath(_share_relay_dir())
        real_target = os.path.realpath(file_path)
        if (real_target == real_root or real_target.startswith(real_root + os.sep)) and os.path.isfile(real_target):
            os.remove(real_target)
    except OSError:
        pass


def _prune_share_relay_state(now: Optional[float] = None) -> None:
    ts = float(now if now is not None else time.time())
    to_unlink: List[str] = []
    with _SHARE_RELAY_LOCK:
        for rid, meta in list(_SHARE_RELAY_FILES.items()):
            if ts > float(meta.get("expires_at") or 0.0) or not os.path.isfile(str(meta.get("file_path") or "")):
                to_unlink.append(str(meta.get("file_path") or ""))
                _SHARE_RELAY_FILES.pop(rid, None)
        if len(_SHARE_RELAY_FILES) > _SHARE_RELAY_MAX_ITEMS:
            oldest = sorted(_SHARE_RELAY_FILES.items(), key=lambda kv: float(kv[1].get("created_at") or 0.0))
            for rid, meta in oldest[: len(_SHARE_RELAY_FILES) - _SHARE_RELAY_MAX_ITEMS]:
                to_unlink.append(str(meta.get("file_path") or ""))
                _SHARE_RELAY_FILES.pop(rid, None)
        for tok, trec in list(_SHARE_RELAY_TOKENS.items()):
            if trec.get("consumed") or ts > float(trec.get("expires_at") or 0.0):
                _SHARE_RELAY_TOKENS.pop(tok, None)
    for fp in to_unlink:
        _delete_relay_staging_file(fp)


def _prune_cross_open_state(now: Optional[float] = None) -> None:
    """Membersihkan permintaan dan token unduh sekali pakai cross-account yang sudah kedaluwarsa."""
    ts = float(now if now is not None else time.time())
    expired_relays: List[str] = []
    with _CROSS_OPEN_LOCK:
        for req_id, rec in list(_CROSS_OPEN_REQUESTS.items()):
            if rec.get("status") == "pending" and ts > float(rec.get("expires_at") or 0.0):
                rec["status"] = "expired"
                if rec.get("relay_path"):
                    expired_relays.append(str(rec.get("relay_path")))
            # Simpan status selesai/expired maksimal 5 menit untuk polling UI pengirim
            if rec.get("status") != "pending" and (ts - float(rec.get("expires_at") or ts)) > 300.0:
                _CROSS_OPEN_REQUESTS.pop(req_id, None)
        if len(_CROSS_OPEN_REQUESTS) > _CROSS_OPEN_MAX_PENDING:
            oldest = sorted(_CROSS_OPEN_REQUESTS.items(), key=lambda kv: float(kv[1].get("created_at") or 0.0))
            for req_id, _ in oldest[: len(_CROSS_OPEN_REQUESTS) - _CROSS_OPEN_MAX_PENDING]:
                _CROSS_OPEN_REQUESTS.pop(req_id, None)
        for tok, trec in list(_CROSS_OPEN_TOKENS.items()):
            if trec.get("consumed") or ts > float(trec.get("expires_at") or 0.0):
                _CROSS_OPEN_TOKENS.pop(tok, None)
    for fp in expired_relays:
        _delete_relay_staging_file(fp)
    _prune_share_relay_state(ts)


@router.get("/desktop-targets")
def get_desktop_targets(
    include_cross_account: bool = Query(default=False),
    include_mobile: bool = Query(default=False),
    exclude_device_id: str = Query(default=""),
    response: Response = None,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Mengembalikan daftar PC Desktop (dan opsional HP Android) online milik akun pemilik sesi atau akun lain yang opt-in."""
    if response is not None:
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    caller_user = str(user_rec.get("username") or "").strip().lower()
    inc_cross = bool(include_cross_account) if isinstance(include_cross_account, bool) else False
    inc_mob = bool(include_mobile) if isinstance(include_mobile, bool) else False
    excl_dev = str(exclude_device_id or "").strip()[:80]
    return list_grouped_sse_desktop_targets(
        caller_user,
        include_cross_account=inc_cross,
        include_mobile=inc_mob,
        exclude_device_id=excl_dev,
    )


@router.get("/device-targets")
def get_any_device_targets(
    include_cross_account: bool = Query(default=True),
    exclude_device_id: str = Query(default=""),
    response: Response = None,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Unified Any-to-Any Send to Device target registry (PC + Android phones)."""
    if response is not None:
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    caller_user = str(user_rec.get("username") or "").strip().lower()
    inc_cross = bool(include_cross_account) if isinstance(include_cross_account, bool) else False
    excl_dev = str(exclude_device_id or "").strip()[:80]
    return list_grouped_sse_desktop_targets(
        caller_user,
        include_cross_account=inc_cross,
        include_mobile=True,
        exclude_device_id=excl_dev,
    )


@router.post("/desktop-cross-open-pref")
def set_desktop_cross_open_pref(
    req: CrossOpenPrefRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Memperbarui status opt-in terima berkas lintas akun pada sesi SSE Desktop Agent yang sedang aktif."""
    eff_user, _, _ = _resolve_authenticated_acl(current_user, None, None)
    caller_user = str(eff_user or (current_user.get("username") or current_user.get("sub") if isinstance(current_user, dict) else "") or "").strip().lower()
    clean_dev_id = str(getattr(req, "device_id", "") or "").strip()[:80]
    if not clean_dev_id:
        raise HTTPException(status_code=400, detail="device_id is required.")
    updated = update_sse_desktop_cross_open(caller_user, clean_dev_id, bool(getattr(req, "allow_cross_open", False)))
    return {
        "success": True,
        "device_id": clean_dev_id,
        "allow_cross_open": bool(getattr(req, "allow_cross_open", False)),
        "updated": updated,
    }


@router.post("/open-on-desktop")
def open_item_on_desktop(
    req: OpenOnDesktopRequest,
    username: Optional[str] = Query(default=None),
    allowed_disks: Optional[str] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Menyiarkan perintah buka berkas/folder di Desktop milik pengguna atau mengirim permintaan approval lintas akun."""
    storage_root = _storage_dir()
    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(
        current_user, None, None
    )
    caller_user = str(eff_user or current_user.get("username") or current_user.get("sub") or "").strip().lower()
    user_rec = _resolve_caller_user_record(current_user, eff_user)
    db_path = _db_path()

    raw_relay_id = str(getattr(req, "relay_id", None) or "").strip()
    if raw_relay_id:
        clean_dev_id = str(req.device_id or "").strip()[:80]
        now_r = time.time()
        _prune_share_relay_state(now_r)
        with _SHARE_RELAY_LOCK:
            rmeta = _SHARE_RELAY_FILES.get(raw_relay_id)
            if not rmeta:
                raise HTTPException(status_code=404, detail="Staged relay file expired or not found.")
            if str(rmeta.get("owner_username") or "") != caller_user:
                raise HTTPException(status_code=403, detail="Access denied to staged relay file.")
            relay_path = str(rmeta.get("file_path") or "")
            file_name = str(rmeta.get("file_name") or "shared_file")
            file_size = int(rmeta.get("file_size") or 0)
            _SHARE_RELAY_FILES.pop(raw_relay_id, None)
        if not os.path.isfile(relay_path):
            raise HTTPException(status_code=404, detail="Staged relay file is unavailable.")
        dl_tok = secrets.token_urlsafe(28)
        with _SHARE_RELAY_LOCK:
            _SHARE_RELAY_TOKENS[dl_tok] = {
                "file_path": relay_path,
                "file_name": file_name,
                "target_username": caller_user,
                "expires_at": now_r + 300.0,
                "consumed": False,
            }
        sse_relay_payload: Dict[str, Any] = {
            "username": caller_user,
            "device_id": clean_dev_id,
            "relative_path": "",
            "file_name": file_name,
            "file_size": file_size,
            "is_dir": False,
            "is_relay": True,
            "download_token": dl_tok,
        }
        delivered = publish_realtime_event(
            "desktop_open_explorer",
            sse_relay_payload,
            target_username=caller_user,
            target_device_id=(clean_dev_id or None),
            target_channel="desktop_agent",
        )
        if delivered <= 0:
            _delete_relay_staging_file(relay_path)
        return {
            "success": True,
            "is_relay": True,
            "file_name": file_name,
            "delivered": delivered,
        }

    raw_p = str(req.path or "").strip()
    if not raw_p:
        raise HTTPException(status_code=400, detail="Path tidak boleh kosong.")

    rel_p, abs_p = _resolve_storage_or_400(storage_root, raw_p)
    if not rel_p:
        raise HTTPException(status_code=400, detail="Path tidak boleh kosong.")
    perm = resolve_effective_path_permission(rel_p, user_rec, allowed_list, is_admin, db_path=db_path)
    if perm["level"] == "none":
        raise HTTPException(status_code=403, detail="Tidak diizinkan membuka item dari direktori terlarang.")
    if not os.path.exists(abs_p):
        raise HTTPException(status_code=404, detail="Berkas atau direktori tidak ditemukan.")

    is_dir = os.path.isdir(abs_p)
    clean_dev_id = str(req.device_id or "").strip()[:80]
    try:
        safe_start = max(0, min(86400, int(float(req.start_seconds or 0.0))))
    except Exception:
        safe_start = 0

    req_target_user = str(getattr(req, "target_username", None) or "").strip().lower()
    if req_target_user and req_target_user != caller_user:
        if is_dir:
            raise HTTPException(status_code=400, detail="Cross-account open only supports individual files.")
        if not clean_dev_id:
            raise HTTPException(status_code=400, detail="Target device_id is required for cross-account open.")
        enforce_rate_limit(f"cross_open:{caller_user}", max_attempts=10, window_seconds=60.0)
        tgt = find_active_sse_desktop_target(req_target_user, clean_dev_id)
        if not tgt:
            raise HTTPException(status_code=404, detail="Target Desktop is offline.")
        if not tgt.get("allow_cross_open"):
            raise HTTPException(status_code=403, detail="Target Desktop does not accept files from other accounts.")

        now = time.time()
        _prune_cross_open_state(now)
        request_id = uuid.uuid4().hex[:16]
        file_name = os.path.basename(abs_p)
        try:
            file_size = int(os.path.getsize(abs_p))
        except OSError:
            file_size = 0
        expires_at = int(now) + _CROSS_OPEN_TTL_SEC

        with _CROSS_OPEN_LOCK:
            _CROSS_OPEN_REQUESTS[request_id] = {
                "request_id": request_id,
                "sender_username": caller_user,
                "sender_uid": int((user_rec or {}).get("id") or (current_user.get("uid") if isinstance(current_user, dict) else 0) or 0),
                "target_username": req_target_user,
                "target_device_id": clean_dev_id,
                "target_device_name": str(tgt.get("device_name") or clean_dev_id),
                "relative_path": rel_p,
                "file_name": file_name,
                "file_size": file_size,
                "start_seconds": safe_start,
                "transfer_mode": "open",
                "created_at": now,
                "expires_at": expires_at,
                "status": "pending",
            }

        # Hanya kirim metadata aman di event SSE (tanpa relative_path sumber & tanpa download token)
        sse_cross_payload: Dict[str, Any] = {
            "request_id": request_id,
            "sender_username": caller_user,
            "target_username": req_target_user,
            "username": req_target_user,
            "device_id": clean_dev_id,
            "file_name": file_name,
            "file_size": file_size,
            "start_seconds": safe_start,
            "transfer_mode": "open",
            "expires_at": expires_at,
            "ttl_seconds": _CROSS_OPEN_TTL_SEC,
        }
        delivered = publish_realtime_event(
            "desktop_cross_open_request",
            sse_cross_payload,
            target_username=req_target_user,
            target_device_id=clean_dev_id,
            target_channel="desktop_agent",
        )
        return {
            "success": True,
            "pending_approval": True,
            "request_id": request_id,
            "target_username": req_target_user,
            "target_device_name": str(tgt.get("device_name") or clean_dev_id),
            "expires_in": _CROSS_OPEN_TTL_SEC,
            "delivered": delivered,
        }

    stream_token = ""
    if not is_dir:
        try:
            uid_val = int((user_rec or {}).get("id") or (current_user.get("uid") if isinstance(current_user, dict) else 0) or 0)
            tv_val = int((user_rec or {}).get("token_version") or (current_user.get("tv") if isinstance(current_user, dict) else 1) or 1)
            stream_token = create_stream_token(caller_user, uid_val, rel_p, ttl_seconds=7200, token_version=tv_val)
        except Exception:
            stream_token = ""
    sse_payload: Dict[str, Any] = {
        "username": caller_user,
        "device_id": clean_dev_id,
        "relative_path": rel_p,
        "is_dir": is_dir,
    }
    if safe_start > 0:
        sse_payload["start_seconds"] = safe_start
    if stream_token:
        sse_payload["stream_token"] = stream_token
    delivered = publish_realtime_event(
        "desktop_open_explorer",
        sse_payload,
        target_username=caller_user,
        target_device_id=(clean_dev_id or None),
        target_channel="desktop_agent",
    )
    return {
        "success": True,
        "relative_path": rel_p,
        "is_dir": is_dir,
        "start_seconds": safe_start,
        "delivered": delivered,
    }


@router.get("/cross-open/{request_id}/status")
def get_cross_open_request_status(
    request_id: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Memeriksa status persetujuan permintaan buka berkas lintas akun untuk pengirim atau penerima."""
    eff_user, _, _ = _resolve_authenticated_acl(current_user, None, None)
    caller_user = str(eff_user or (current_user.get("username") or current_user.get("sub") if isinstance(current_user, dict) else "") or "").strip().lower()
    now = time.time()
    _prune_cross_open_state(now)
    with _CROSS_OPEN_LOCK:
        rec = _CROSS_OPEN_REQUESTS.get(str(request_id or "").strip())
        if not rec:
            raise HTTPException(status_code=404, detail="Request not found or expired.")
        if caller_user not in (rec["sender_username"], rec["target_username"]):
            raise HTTPException(status_code=403, detail="Access denied to this request.")
        return {
            "request_id": rec["request_id"],
            "status": rec["status"],
            "target_username": rec["target_username"],
            "target_device_name": rec["target_device_name"],
            "transfer_mode": rec.get("transfer_mode") or "open",
            "expires_at": rec["expires_at"],
        }


@router.post("/cross-open/{request_id}/respond")
def respond_cross_open_request(
    request_id: str,
    req: CrossOpenRespondRequest,
    x_myserver_device_id: Optional[str] = Header(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Penerima menyetujui atau menolak permintaan buka berkas lintas akun dan menerbitkan token sekali pakai."""
    eff_user, _, _ = _resolve_authenticated_acl(current_user, None, None)
    caller_user = str(eff_user or (current_user.get("username") or current_user.get("sub") if isinstance(current_user, dict) else "") or "").strip().lower()
    decision = str(getattr(req, "decision", "") or "").strip().lower()
    if decision not in ("approve", "decline"):
        raise HTTPException(status_code=400, detail="Decision must be 'approve' or 'decline'.")

    hdr_dev_id = str(x_myserver_device_id or "").strip() if isinstance(x_myserver_device_id, str) else ""
    now = time.time()
    _prune_cross_open_state(now)

    clean_req_id = str(request_id or "").strip()
    with _CROSS_OPEN_LOCK:
        rec = _CROSS_OPEN_REQUESTS.get(clean_req_id)
        if not rec:
            raise HTTPException(status_code=404, detail="Request not found or expired.")
        if caller_user != rec["target_username"]:
            raise HTTPException(status_code=403, detail="Only the target recipient account can respond.")
        if hdr_dev_id and hdr_dev_id != rec["target_device_id"]:
            raise HTTPException(status_code=403, detail="Device ID mismatch for this request.")
        if rec["status"] == "expired" or now > float(rec["expires_at"]):
            rec["status"] = "expired"
            raise HTTPException(status_code=410, detail="Request has expired.")
        if rec["status"] != "pending":
            raise HTTPException(status_code=409, detail=f"Request already {rec['status']}.")

        transfer_mode = str(rec.get("transfer_mode") or "open")
        relay_path = str(rec.get("relay_path") or "").strip()

        if decision == "decline":
            rec["status"] = "declined"
            if relay_path:
                _delete_relay_staging_file(relay_path)
            return {
                "success": True,
                "status": "declined",
                "request_id": clean_req_id,
                "transfer_mode": transfer_mode,
            }

        rel_p = ""
        if relay_path:
            real_root = os.path.realpath(_share_relay_dir())
            real_rp = os.path.realpath(relay_path)
            if not (real_rp == real_root or real_rp.startswith(real_root + os.sep)) or not os.path.isfile(real_rp):
                rec["status"] = "expired"
                raise HTTPException(status_code=404, detail="Shared relay file is no longer available.")
        else:
            storage_root = _storage_dir()
            rel_p, abs_p = _resolve_storage_or_400(storage_root, rec["relative_path"])
            if not os.path.isfile(abs_p):
                rec["status"] = "expired"
                raise HTTPException(status_code=404, detail="Source file is no longer available.")

        dl_token = secrets.token_urlsafe(32)
        _CROSS_OPEN_TOKENS[dl_token] = {
            "relative_path": rel_p,
            "relay_path": relay_path,
            "file_name": rec["file_name"],
            "file_size": int(rec.get("file_size") or 0),
            "target_username": rec["target_username"],
            "target_device_id": rec["target_device_id"],
            "sender_username": rec["sender_username"],
            "transfer_mode": transfer_mode,
            "expires_at": now + _CROSS_OPEN_TOKEN_TTL_SEC,
            "consumed": False,
        }
        rec["status"] = "approved"
        return {
            "success": True,
            "status": "approved",
            "request_id": clean_req_id,
            "download_token": dl_token,
            "file_name": rec["file_name"],
            "file_size": int(rec.get("file_size") or 0),
            "start_seconds": rec["start_seconds"],
            "transfer_mode": transfer_mode,
        }


@router.get("/cross-open/download/{download_token}")
def download_cross_open_file(
    download_token: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Mengunduh berkas lintas akun dengan verifikasi ganda (JWT penerima + token kriptografis sekali pakai)."""
    eff_user, _, _ = _resolve_authenticated_acl(current_user, None, None)
    caller_user = str(eff_user or (current_user.get("username") or current_user.get("sub") if isinstance(current_user, dict) else "") or "").strip().lower()
    now = time.time()
    _prune_cross_open_state(now)

    clean_tok = str(download_token or "").strip()
    if not clean_tok:
        raise HTTPException(status_code=400, detail="Missing download token.")

    with _CROSS_OPEN_LOCK:
        tok_rec = _CROSS_OPEN_TOKENS.get(clean_tok)
        if not tok_rec or tok_rec.get("consumed") or now > float(tok_rec.get("expires_at") or 0.0):
            _CROSS_OPEN_TOKENS.pop(clean_tok, None)
            raise HTTPException(status_code=410, detail="Single-use download token is invalid, expired, or already used.")
        if caller_user != tok_rec["target_username"]:
            raise HTTPException(status_code=403, detail="Download token belongs to a different account.")
        tok_rec["consumed"] = True
        _CROSS_OPEN_TOKENS.pop(clean_tok, None)

    relay_path = str(tok_rec.get("relay_path") or "").strip()
    if relay_path:
        real_root = os.path.realpath(_share_relay_dir())
        abs_p = os.path.realpath(relay_path)
        if not (abs_p == real_root or abs_p.startswith(real_root + os.sep)) or not os.path.isfile(abs_p):
            raise HTTPException(status_code=404, detail="Shared relay file not found.")
        filename = str(tok_rec.get("file_name") or os.path.basename(abs_p))
    else:
        storage_root = _storage_dir()
        _, abs_p = _resolve_storage_or_400(storage_root, tok_rec["relative_path"])
        if not os.path.isfile(abs_p):
            raise HTTPException(status_code=404, detail="Source file not found.")
        filename = os.path.basename(abs_p)

    file_size = os.path.getsize(abs_p)
    mime_type, _ = mimetypes.guess_type(filename)
    mime_type = mime_type or "application/octet-stream"

    try:
        log_activity(
            None,
            None,
            "CROSS_OPEN_DOWNLOAD",
            f"User '{caller_user}' menerima berkas lintas akun '{filename}' dari '{tok_rec['sender_username']}'",
            {"path": tok_rec.get("relative_path") or "relay", "size": file_size},
        )
    except Exception:
        pass

    def _stream_once():
        try:
            with open(abs_p, "rb") as fp:
                while True:
                    chunk = fp.read(STREAM_CHUNK_SIZE)
                    if not chunk:
                        break
                    yield chunk
        finally:
            if relay_path:
                _delete_relay_staging_file(abs_p)

    headers = {
        "Content-Disposition": build_content_disposition("attachment", filename),
        "Content-Length": str(file_size),
        "Content-Type": mime_type,
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store",
    }
    return StreamingResponse(_stream_once(), media_type=mime_type, headers=headers)


@router.post("/share-relay/upload")
async def upload_share_relay_direct(
    file: UploadFile = File(...),
    filename: Optional[str] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Upload phone-local file to temporary encrypted relay staging for direct Quick Share to Desktop."""
    verify_active_jwt_user(current_user, allow_stream_scope=False)
    eff_user, _, _ = _resolve_authenticated_acl(current_user, None, None)
    caller_user = str(eff_user or current_user.get("username") or current_user.get("sub") or "").strip().lower()
    raw_name = filename or getattr(file, "filename", "") or "shared_file"
    clean_name = os.path.basename(str(raw_name).strip().replace("\\", "/"))
    if not clean_name or clean_name in (".", ".."):
        raise HTTPException(status_code=400, detail="Invalid file name.")

    _prune_share_relay_state()
    relay_id = "rly_" + uuid.uuid4().hex[:20]
    relay_dir = _share_relay_dir()
    dst_path = os.path.join(relay_dir, f"{relay_id}.bin")
    tmp_path = f"{dst_path}.tmp"
    max_upload = int(getattr(app.config, "MAX_UPLOAD_SIZE_BYTES", 2048 * 1024 * 1024))
    bytes_written = 0
    f_out = await asyncio.to_thread(open, tmp_path, "wb")
    try:
        while True:
            chunk = await file.read(256 * 1024)
            if not chunk:
                break
            bytes_written += len(chunk)
            if bytes_written > max_upload:
                raise HTTPException(status_code=413, detail="File exceeds relay upload size limit.")
            await asyncio.to_thread(f_out.write, chunk)
        await asyncio.to_thread(lambda: (f_out.flush(), f_out.close(), os.replace(tmp_path, dst_path)))
    except Exception:
        try:
            f_out.close()
        except Exception:
            pass
        if os.path.exists(tmp_path):
            try:
                await asyncio.to_thread(os.remove, tmp_path)
            except Exception:
                pass
        raise

    now = time.time()
    with _SHARE_RELAY_LOCK:
        _SHARE_RELAY_FILES[relay_id] = {
            "relay_id": relay_id,
            "owner_username": caller_user,
            "file_name": clean_name,
            "file_path": dst_path,
            "file_size": bytes_written,
            "created_at": now,
            "expires_at": now + _SHARE_RELAY_TTL_SEC,
        }
    return {"success": True, "relay_id": relay_id, "file_name": clean_name, "size": bytes_written}


@router.post("/share-relay/upload-chunk")
async def upload_share_relay_chunk(
    upload_id: str = Form(...),
    chunk_index: int = Form(...),
    total_chunks: int = Form(...),
    file: UploadFile = File(...),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Chunked relay upload endpoint for large Quick Share files over WAN."""
    return await upload_explorer_chunk(
        upload_id=upload_id,
        chunk_index=chunk_index,
        total_chunks=total_chunks,
        file=file,
        current_user=current_user,
    )


@router.post("/share-relay/upload-commit")
def commit_share_relay_chunked_upload(
    upload_id: str = Query(...),
    filename: str = Query(...),
    total_chunks: int = Query(...),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Combine staged relay chunks into a single temporary relay item ready for Desktop delivery."""
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    caller_uid = int((user_rec or {}).get("id") or 0)
    eff_user, _, _ = _resolve_authenticated_acl(current_user, None, None)
    caller_user = str(eff_user or current_user.get("username") or current_user.get("sub") or "").strip().lower()
    clean_uid = str(upload_id or "").strip()
    if not _STORAGE_CHUNK_UPLOAD_ID_RE.match(clean_uid):
        raise HTTPException(status_code=400, detail="Invalid upload_id.")
    if total_chunks <= 0 or total_chunks > 10000:
        raise HTTPException(status_code=400, detail="Invalid total_chunks.")
    clean_name = os.path.basename(str(filename).strip().replace("\\", "/"))
    if not clean_name or clean_name in (".", ".."):
        raise HTTPException(status_code=400, detail="Invalid file name.")

    max_upload = int(getattr(app.config, "MAX_UPLOAD_SIZE_BYTES", 2048 * 1024 * 1024))
    chunk_dir = os.path.join(_temp_dir(), f"web_u{caller_uid}_{clean_uid}")
    staged_total = 0
    for idx in range(total_chunks):
        cpath = os.path.join(chunk_dir, f"part_{idx:06d}.tmp")
        if not os.path.isfile(cpath):
            raise HTTPException(status_code=400, detail=f"Missing upload chunk {idx}.")
        staged_total += int(os.path.getsize(cpath))
    if staged_total > max_upload:
        raise HTTPException(status_code=413, detail="Relay upload exceeds maximum allowed size.")

    _prune_share_relay_state()
    relay_id = "rly_" + uuid.uuid4().hex[:20]
    relay_dir = _share_relay_dir()
    try:
        if shutil.disk_usage(relay_dir).free < staged_total:
            raise HTTPException(status_code=507, detail="Insufficient server disk space for relay upload.")
    except HTTPException:
        raise
    except OSError:
        pass
    dst_path = os.path.join(relay_dir, f"{relay_id}.bin")
    tmp_path = f"{dst_path}.tmp"
    bytes_written = 0
    try:
        with open(tmp_path, "wb") as f_out:
            for idx in range(total_chunks):
                with open(os.path.join(chunk_dir, f"part_{idx:06d}.tmp"), "rb") as f_in:
                    while buf := f_in.read(256 * 1024):
                        bytes_written += len(buf)
                        if bytes_written > max_upload:
                            raise HTTPException(status_code=413, detail="Relay upload exceeds maximum allowed size.")
                        f_out.write(buf)
            f_out.flush()
        os.replace(tmp_path, dst_path)
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass
        raise
    shutil.rmtree(chunk_dir, ignore_errors=True)

    now = time.time()
    with _SHARE_RELAY_LOCK:
        _SHARE_RELAY_FILES[relay_id] = {
            "relay_id": relay_id,
            "owner_username": caller_user,
            "file_name": clean_name,
            "file_path": dst_path,
            "file_size": bytes_written,
            "created_at": now,
            "expires_at": now + _SHARE_RELAY_TTL_SEC,
        }
    return {"success": True, "relay_id": relay_id, "file_name": clean_name, "size": bytes_written}


@router.get("/share-relay/download/{download_token}")
def download_share_relay_file(
    download_token: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Single-use authenticated download for own-account phone-to-Desktop Quick Share relay transfers."""
    eff_user, _, _ = _resolve_authenticated_acl(current_user, None, None)
    caller_user = str(eff_user or (current_user.get("username") or current_user.get("sub") if isinstance(current_user, dict) else "") or "").strip().lower()
    now = time.time()
    _prune_share_relay_state(now)
    clean_tok = str(download_token or "").strip()
    if not clean_tok:
        raise HTTPException(status_code=400, detail="Missing download token.")

    with _SHARE_RELAY_LOCK:
        trec = _SHARE_RELAY_TOKENS.get(clean_tok)
        if not trec or trec.get("consumed") or now > float(trec.get("expires_at") or 0.0):
            _SHARE_RELAY_TOKENS.pop(clean_tok, None)
            raise HTTPException(status_code=410, detail="Relay token is invalid, expired, or already used.")
        if caller_user != trec["target_username"]:
            raise HTTPException(status_code=403, detail="Relay token belongs to a different account.")
        trec["consumed"] = True
        _SHARE_RELAY_TOKENS.pop(clean_tok, None)

    relay_path = str(trec.get("file_path") or "").strip()
    real_root = os.path.realpath(_share_relay_dir())
    abs_p = os.path.realpath(relay_path)
    if not (abs_p == real_root or abs_p.startswith(real_root + os.sep)) or not os.path.isfile(abs_p):
        raise HTTPException(status_code=404, detail="Shared relay file not found.")

    filename = str(trec.get("file_name") or "shared_file")
    file_size = os.path.getsize(abs_p)
    mime_type, _ = mimetypes.guess_type(filename)
    mime_type = mime_type or "application/octet-stream"

    def _stream_once():
        try:
            with open(abs_p, "rb") as fp:
                while True:
                    chunk = fp.read(STREAM_CHUNK_SIZE)
                    if not chunk:
                        break
                    yield chunk
        finally:
            _delete_relay_staging_file(abs_p)

    headers = {
        "Content-Disposition": build_content_disposition("attachment", filename),
        "Content-Length": str(file_size),
        "Content-Type": mime_type,
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store",
    }
    return StreamingResponse(_stream_once(), media_type=mime_type, headers=headers)


@router.post("/share-to-desktop")
def share_file_to_desktop_folder(
    req: ShareToDesktopRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Send a NAS file or staged relay file directly to a Desktop PC's MyServer Share folder."""
    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(current_user, None, None)
    caller_user = str(eff_user or current_user.get("username") or current_user.get("sub") or "").strip().lower()
    user_rec = _resolve_caller_user_record(current_user, eff_user)
    db_path = _db_path()

    raw_p = str(getattr(req, "path", None) or "").strip()
    relay_id = str(getattr(req, "relay_id", None) or "").strip()
    if not raw_p and not relay_id:
        raise HTTPException(status_code=400, detail="Either path or relay_id is required.")

    rel_p = ""
    relay_path = ""
    file_name = ""
    file_size = 0

    if relay_id:
        now_r = time.time()
        _prune_share_relay_state(now_r)
        with _SHARE_RELAY_LOCK:
            rmeta = _SHARE_RELAY_FILES.get(relay_id)
            if not rmeta:
                raise HTTPException(status_code=404, detail="Staged share file expired or not found.")
            if str(rmeta.get("owner_username") or "") != caller_user:
                raise HTTPException(status_code=403, detail="Access denied to staged share file.")
            relay_path = str(rmeta.get("file_path") or "")
            file_name = str(rmeta.get("file_name") or "shared_file")
            file_size = int(rmeta.get("file_size") or 0)
            # Remove from raw lookup once claimed by dispatch
            _SHARE_RELAY_FILES.pop(relay_id, None)
        if not os.path.isfile(relay_path):
            raise HTTPException(status_code=404, detail="Staged share file is unavailable.")
    else:
        storage_root = _storage_dir()
        rel_p, abs_p = _resolve_storage_or_400(storage_root, raw_p)
        if not rel_p:
            raise HTTPException(status_code=400, detail="Path cannot be empty.")
        perm = resolve_effective_path_permission(rel_p, user_rec, allowed_list, is_admin, db_path=db_path)
        if perm["level"] == "none":
            raise HTTPException(status_code=403, detail="Access denied for this path.")
        if not os.path.exists(abs_p):
            raise HTTPException(status_code=404, detail="File not found.")
        if os.path.isdir(abs_p):
            raise HTTPException(status_code=400, detail="Quick Share to Desktop supports individual files only.")
        file_name = os.path.basename(abs_p)
        try:
            file_size = int(os.path.getsize(abs_p))
        except OSError:
            file_size = 0

    clean_dev_id = str(req.device_id or "").strip()[:80]
    req_target_user = str(getattr(req, "target_username", None) or "").strip().lower()

    if req_target_user and req_target_user != caller_user:
        if not clean_dev_id:
            if relay_path:
                _delete_relay_staging_file(relay_path)
            raise HTTPException(status_code=400, detail="Target device_id is required for cross-account transfer.")
        enforce_rate_limit(f"cross_open:{caller_user}", max_attempts=15, window_seconds=60.0)
        tgt = find_active_sse_desktop_target(req_target_user, clean_dev_id)
        if not tgt:
            if relay_path:
                _delete_relay_staging_file(relay_path)
            raise HTTPException(status_code=404, detail="Target Desktop is offline.")
        if not tgt.get("allow_cross_open"):
            if relay_path:
                _delete_relay_staging_file(relay_path)
            raise HTTPException(status_code=403, detail="Target Desktop does not accept transfers from other accounts.")

        now = time.time()
        _prune_cross_open_state(now)
        request_id = uuid.uuid4().hex[:16]
        expires_at = int(now) + _CROSS_OPEN_TTL_SEC

        with _CROSS_OPEN_LOCK:
            _CROSS_OPEN_REQUESTS[request_id] = {
                "request_id": request_id,
                "sender_username": caller_user,
                "sender_uid": int((user_rec or {}).get("id") or (current_user.get("uid") if isinstance(current_user, dict) else 0) or 0),
                "target_username": req_target_user,
                "target_device_id": clean_dev_id,
                "target_device_name": str(tgt.get("device_name") or clean_dev_id),
                "relative_path": rel_p,
                "relay_id": relay_id,
                "relay_path": relay_path,
                "file_name": file_name,
                "file_size": file_size,
                "start_seconds": 0,
                "transfer_mode": "share_save",
                "created_at": now,
                "expires_at": expires_at,
                "status": "pending",
            }

        sse_cross_payload: Dict[str, Any] = {
            "request_id": request_id,
            "sender_username": caller_user,
            "target_username": req_target_user,
            "username": req_target_user,
            "device_id": clean_dev_id,
            "file_name": file_name,
            "file_size": file_size,
            "start_seconds": 0,
            "transfer_mode": "share_save",
            "expires_at": expires_at,
            "ttl_seconds": _CROSS_OPEN_TTL_SEC,
        }
        delivered = publish_realtime_event(
            "desktop_cross_open_request",
            sse_cross_payload,
            target_username=req_target_user,
            target_device_id=clean_dev_id,
            target_channel="desktop_agent",
        )
        return {
            "success": True,
            "pending_approval": True,
            "request_id": request_id,
            "target_username": req_target_user,
            "target_device_name": str(tgt.get("device_name") or clean_dev_id),
            "file_name": file_name,
            "transfer_mode": "share_save",
            "expires_in": _CROSS_OPEN_TTL_SEC,
            "delivered": delivered,
        }

    # Same-account instant save to target Desktop MyServer Share folder
    sse_payload: Dict[str, Any] = {
        "username": caller_user,
        "sender_username": caller_user,
        "device_id": clean_dev_id,
        "file_name": file_name,
        "file_size": file_size,
        "is_relay": bool(relay_path),
        "is_folder_archive": bool(getattr(req, "is_folder_archive", False)),
    }
    if relay_path:
        dl_tok = secrets.token_urlsafe(28)
        now_t = time.time()
        with _SHARE_RELAY_LOCK:
            _SHARE_RELAY_TOKENS[dl_tok] = {
                "file_path": relay_path,
                "file_name": file_name,
                "target_username": caller_user,
                "expires_at": now_t + 300.0,
                "consumed": False,
            }
        sse_payload["download_token"] = dl_tok
    else:
        sse_payload["relative_path"] = rel_p
        try:
            uid_val = int((user_rec or {}).get("id") or (current_user.get("uid") if isinstance(current_user, dict) else 0) or 0)
            tv_val = int((user_rec or {}).get("token_version") or (current_user.get("tv") if isinstance(current_user, dict) else 1) or 1)
            sse_payload["stream_token"] = create_stream_token(caller_user, uid_val, rel_p, ttl_seconds=1800, token_version=tv_val)
        except Exception:
            pass

    delivered = publish_realtime_event(
        "desktop_share_save",
        sse_payload,
        target_username=caller_user,
        target_device_id=(clean_dev_id or None),
        target_channel="desktop_agent",
    )
    if delivered <= 0 and relay_path:
        _delete_relay_staging_file(relay_path)
    return {
        "success": True,
        "pending_approval": False,
        "file_name": file_name,
        "relative_path": rel_p,
        "transfer_mode": "share_save",
        "delivered": delivered,
    }


@router.post("/move")
def move_files_or_folders(
    req: CopyMoveRequest,
    username: Optional[str] = Query(default=None),
    allowed_disks: Optional[str] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Memindahkan berkas atau direktori (Ctrl+X & Ctrl+V) ke direktori tujuan."""
    if not req.src_paths:
        raise HTTPException(status_code=400, detail="Daftar berkas sumber tidak boleh kosong")

    storage_root = _storage_dir()
    eff_req_user = (username if isinstance(username, str) else None) or req.username
    eff_allowed = allowed_disks if isinstance(allowed_disks, str) else None
    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(
        current_user, eff_req_user, eff_allowed
    )
    user_rec = _resolve_caller_user_record(current_user, eff_user)
    db_path = _db_path()

    dest_rel, dest_full = _resolve_storage_or_400(storage_root, req.dest_dir)
    if _is_protected_trash_meta_rel(dest_rel) or (not is_admin and _is_trash_rel(dest_rel)):
        raise HTTPException(status_code=403, detail="Tidak diizinkan memindahkan ke dalam Trash.")
    dest_perm = resolve_effective_path_permission(dest_rel, user_rec, allowed_list, is_admin, db_path=db_path)
    if (not is_admin and not dest_rel) or dest_perm["level"] not in ("system_admin", "owner", "administrator"):
        raise HTTPException(status_code=403, detail="Tidak diizinkan memindahkan ke direktori tujuan.")

    validated_srcs = []
    for s in req.src_paths:
        src_rel, src_full = _resolve_storage_or_400(storage_root, s)
        if src_rel.startswith(".trash/") and not _can_access_trash_entry(storage_root, src_rel, eff_user, is_admin):
            raise HTTPException(status_code=403, detail="Tidak diizinkan memindahkan item Trash milik pengguna lain.")
        src_perm = resolve_effective_path_permission(src_rel, user_rec, allowed_list, is_admin, db_path=db_path)
        if (not is_admin and not src_rel) or src_perm["level"] not in ("system_admin", "owner", "administrator"):
            raise HTTPException(status_code=403, detail="Tidak diizinkan memindahkan berkas dari direktori sumber terlarang.")
        if src_perm["level"] == "administrator" and src_perm["is_share_root"]:
            raise HTTPException(status_code=403, detail="Tidak diizinkan memindahkan folder akar yang dibagikan.")
        if src_rel:
            validated_srcs.append((src_rel, src_full))

    os.makedirs(dest_full, exist_ok=True)

    job_id = str(req.job_id or "").strip() or None
    owner_key, owner_is_admin = _resolve_clipboard_owner(current_user)
    if job_id:
        existing_srcs = [sf for _, sf in validated_srcs if os.path.exists(sf)]
        total_bytes = sum(_calc_path_bytes(sf) for sf in existing_srcs)
        _clipboard_job_init(job_id, owner_key, "move", total_bytes, len(existing_srcs), is_admin=owner_is_admin)

    raw_mode = str(req.conflict_mode or "rename").strip().lower()
    if raw_mode not in ("rename", "overwrite", "skip"):
        raise HTTPException(status_code=400, detail="conflict_mode tidak valid (gunakan rename, overwrite, atau skip).")

    raw_custom_names = req.custom_names if isinstance(req.custom_names, dict) else {}
    custom_names: Dict[str, str] = {}
    for k, v in raw_custom_names.items():
        if v is not None and str(v).strip():
            norm_k = str(k or "").replace("\\", "/").strip("/")
            custom_names[norm_k] = _sanitize_custom_base_name(v)

    moved_items = []
    skipped_items = []
    failed_err = None
    cancelled = False
    _should_cancel = (lambda: _clipboard_job_is_cancelled(job_id)) if job_id else None
    try:
        for src_rel, src_full in validated_srcs:
            if _should_cancel is not None and _should_cancel():
                cancelled = True
                break
            if not os.path.exists(src_full):
                continue

            if os.path.isdir(src_full):
                if dest_full == src_full or dest_full.startswith(src_full + os.sep):
                    skipped_items.append(os.path.basename(src_full))
                    continue

            custom_base = custom_names.get(src_rel)
            base_name = custom_base or os.path.basename(src_full)
            if not custom_base and os.path.dirname(src_full) == dest_full:
                skipped_items.append(base_name)
                continue

            target_rel = f"{dest_rel}/{base_name}" if dest_rel else base_name
            target_rel_checked, target_item = _resolve_storage_or_400(storage_root, target_rel)
            if _is_protected_trash_meta_rel(target_rel_checked) or (not is_admin and _is_trash_rel(target_rel_checked)):
                raise HTTPException(status_code=403, detail="Tidak diizinkan memindahkan ke dalam Trash.")
            target_perm = resolve_effective_path_permission(target_rel_checked, user_rec, allowed_list, is_admin, db_path=db_path)
            if target_perm["level"] not in ("system_admin", "owner", "administrator"):
                raise HTTPException(status_code=403, detail="Tidak diizinkan memindahkan ke target terlarang.")

            if os.path.exists(target_item):
                src_abs = os.path.abspath(src_full)
                tgt_abs = os.path.abspath(target_item)
                if raw_mode == "skip":
                    skipped_items.append(base_name)
                    if job_id:
                        _clipboard_job_add_bytes(job_id, _calc_path_bytes(src_full), current_item=base_name, done_items=len(moved_items) + len(skipped_items))
                    continue
                elif raw_mode == "overwrite":
                    if src_abs == tgt_abs:
                        skipped_items.append(base_name)
                        continue
                    if os.path.isdir(src_abs) and os.path.commonpath([src_abs, tgt_abs]) == src_abs:
                        skipped_items.append(base_name)
                        continue
                    if os.path.isdir(tgt_abs) != os.path.isdir(src_abs):
                        skipped_items.append(base_name)
                        continue
                    if os.path.isdir(tgt_abs):
                        shutil.rmtree(tgt_abs)
                    else:
                        os.remove(tgt_abs)
                else:
                    name_no_ext, ext = os.path.splitext(base_name)
                    counter = 1
                    while os.path.exists(target_item):
                        cand = f"{name_no_ext} ({counter}){ext}"
                        target_rel_checked, target_item = _resolve_storage_or_400(storage_root, f"{dest_rel}/{cand}" if dest_rel else cand)
                        counter += 1

            try:
                was_dir = os.path.isdir(src_full)
                item_bytes = _calc_path_bytes(src_full) if job_id else 0
                try:
                    os.rename(src_full, target_item)
                    if job_id:
                        _clipboard_job_add_bytes(job_id, item_bytes, current_item=base_name, done_items=len(moved_items) + len(skipped_items) + 1)
                except OSError:
                    _on_b = (lambda n, _bn=base_name: _clipboard_job_add_bytes(job_id, n, current_item=_bn)) if job_id else None
                    if was_dir:
                        _copy_tree_chunked(src_full, target_item, on_bytes=_on_b, should_cancel=_should_cancel)
                        shutil.rmtree(src_full)
                    else:
                        _copy_file_chunked(src_full, target_item, on_bytes=_on_b, should_cancel=_should_cancel)
                        os.remove(src_full)
                    if job_id:
                        _clipboard_job_add_bytes(job_id, 0, current_item=base_name, done_items=len(moved_items) + len(skipped_items) + 1)
                moved_items.append(os.path.basename(target_item))
                move_internal_upload_records(src_rel, target_rel_checked, is_dir=was_dir, db_path=db_path)
                move_media_metadata_and_favorites(src_rel, target_rel_checked, is_dir=was_dir, db_path=db_path)
                move_music_library_paths(src_rel, target_rel_checked, is_dir=was_dir, db_path=db_path)
                move_share_target_paths(src_rel, target_rel_checked, is_dir=was_dir, db_path=db_path)
            except _ClipboardCancelledError:
                cancelled = True
                if was_dir and os.path.exists(target_item):
                    shutil.rmtree(target_item, ignore_errors=True)
                break
            except Exception as e:
                failed_err = str(e)
                logger.error(f"Gagal memindahkan {src_full} -> {target_item}: {e}")
    except HTTPException as he:
        failed_err = str(he.detail)
        raise
    finally:
        if job_id:
            final_st = "cancelled" if cancelled else ("error" if (failed_err and not moved_items and not skipped_items) else "done")
            _clipboard_job_finish(job_id, status=final_st, error=failed_err)

    if cancelled:
        invalidate_disk_usage_cache()
        return {"success": False, "cancelled": True, "moved_count": len(moved_items), "skipped_count": len(skipped_items), "items": moved_items, "detail": "Transfer cancelled."}

    try:
        log_activity(None, None, "STORAGE_MOVE", f"User '{eff_user or 'anonymous'}' memindahkan {len(moved_items)} item ke '{dest_rel}'", {"count": len(moved_items), "dest": dest_rel, "conflict_mode": raw_mode})
    except Exception:
        pass

    if moved_items:
        invalidate_gallery_scan_cache()
    invalidate_disk_usage_cache()
    return {
        "success": True,
        "moved_count": len(moved_items),
        "items": moved_items,
        "skipped_items": skipped_items,
        "conflict_mode": raw_mode,
    }


@router.post("/rename")
def rename_file_or_folder(
    req: RenameRequest,
    username: Optional[str] = Query(default=None),
    allowed_disks: Optional[str] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Mengganti nama berkas atau folder (dilarang untuk viewer/editor atau administrator pada share root)."""
    storage_root = _storage_dir()
    canonical_rel, target_abs = _resolve_storage_or_400(storage_root, req.path)
    if not canonical_rel:
        raise HTTPException(status_code=400, detail="Path target tidak boleh kosong.")

    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(
        current_user, username or req.username, allowed_disks
    )
    if _is_protected_trash_meta_rel(canonical_rel) or (not is_admin and _is_trash_rel(canonical_rel)):
        raise HTTPException(status_code=403, detail="Tidak diizinkan mengganti nama item di dalam Trash.")
    user_rec = _resolve_caller_user_record(current_user, eff_user)
    db_path = _db_path()

    perm = resolve_effective_path_permission(canonical_rel, user_rec, allowed_list, is_admin, db_path=db_path)
    if perm["level"] not in ("system_admin", "owner", "administrator"):
        raise HTTPException(status_code=403, detail="Tidak diizinkan mengganti nama berkas atau folder ini.")
    if perm["level"] == "administrator" and perm["is_share_root"]:
        raise HTTPException(status_code=403, detail="Tidak diizinkan mengganti nama folder akar yang dibagikan.")

    raw_new_name = str(req.new_name or "").strip()
    if (
        not raw_new_name
        or raw_new_name in (".", "..")
        or "/" in raw_new_name
        or "\\" in raw_new_name
        or "\x00" in raw_new_name
    ):
        raise HTTPException(status_code=400, detail="Nama baru tidak valid.")

    if not os.path.exists(target_abs):
        raise HTTPException(status_code=404, detail="Berkas atau folder tidak ditemukan.")

    parent_rel = os.path.dirname(canonical_rel).replace("\\", "/").strip("/")
    new_rel_raw = f"{parent_rel}/{raw_new_name}" if parent_rel else raw_new_name
    new_rel, new_abs = _resolve_storage_or_400(storage_root, new_rel_raw)
    if _is_protected_trash_meta_rel(new_rel) or (not is_admin and _is_trash_rel(new_rel)):
        raise HTTPException(status_code=403, detail="Tidak diizinkan mengganti nama ke dalam Trash.")
    new_perm = resolve_effective_path_permission(new_rel, user_rec, allowed_list, is_admin, db_path=db_path)
    if new_perm["level"] not in ("system_admin", "owner", "administrator"):
        raise HTTPException(status_code=403, detail="Tidak diizinkan mengganti nama ke lokasi terlarang.")

    if new_abs == target_abs:
        return {"success": True, "old_path": canonical_rel, "new_path": new_rel, "new_name": raw_new_name}

    if os.path.exists(new_abs):
        raise HTTPException(status_code=409, detail="Berkas atau folder dengan nama tersebut sudah ada.")

    was_dir = os.path.isdir(target_abs)
    os.replace(target_abs, new_abs)
    move_internal_upload_records(canonical_rel, new_rel, is_dir=was_dir, db_path=db_path)
    move_media_metadata_and_favorites(canonical_rel, new_rel, is_dir=was_dir, db_path=db_path)
    move_music_library_paths(canonical_rel, new_rel, is_dir=was_dir, db_path=db_path)
    move_share_target_paths(canonical_rel, new_rel, is_dir=was_dir, db_path=db_path)
    invalidate_gallery_scan_cache()
    invalidate_disk_usage_cache()
    try:
        log_activity(
            None,
            None,
            "STORAGE_RENAME",
            f"User '{eff_user or 'anonymous'}' mengganti nama '{canonical_rel}' menjadi '{new_rel}'",
            {"old_path": canonical_rel, "new_path": new_rel},
            db_path=db_path,
        )
    except Exception:
        pass
    return {"success": True, "old_path": canonical_rel, "new_path": new_rel, "new_name": raw_new_name}


_TRASH_META_LOCK = threading.Lock()


def _trash_dir_and_meta(storage_root: str) -> Tuple[str, str]:
    trash_dir = os.path.join(storage_root, ".trash")
    meta_path = os.path.join(trash_dir, ".trash_meta.json")
    return trash_dir, meta_path


def _load_trash_meta(storage_root: str) -> Dict[str, Dict[str, Any]]:
    _, meta_path = _trash_dir_and_meta(storage_root)
    try:
        if os.path.isfile(meta_path):
            with open(meta_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def _save_trash_meta(storage_root: str, meta: Dict[str, Dict[str, Any]]) -> None:
    trash_dir, meta_path = _trash_dir_and_meta(storage_root)
    os.makedirs(trash_dir, exist_ok=True)
    tmp_path = f"{meta_path}.tmp.{uuid.uuid4().hex[:6]}"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump(meta, fh, indent=2)
    os.replace(tmp_path, meta_path)


def _unique_dest_path(parent_dir: str, basename: str) -> str:
    candidate = os.path.join(parent_dir, basename)
    if not os.path.exists(candidate):
        return candidate
    stem, ext = os.path.splitext(basename)
    for idx in range(1, 1000):
        c = os.path.join(parent_dir, f"{stem} ({idx}){ext}")
        if not os.path.exists(c):
            return c
    return os.path.join(parent_dir, f"{stem}_{uuid.uuid4().hex[:6]}{ext}")


@router.post("/delete")
def delete_file_or_folder(
    req: DeleteRequest,
    username: Optional[str] = Query(default=None),
    allowed_disks: Optional[str] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Memindahkan berkas/direktori ke Trash (.trash) atau menghapus permanen jika permanent=True / sudah di dalam .trash."""
    raw_paths = []
    if req.paths:
        raw_paths = [p for p in req.paths if p and str(p).strip()]
    elif req.path and str(req.path).strip():
        raw_paths = [req.path]

    if not raw_paths:
        raise HTTPException(status_code=400, detail="Path tidak boleh kosong")

    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(
        current_user, username or req.username, allowed_disks
    )
    user_rec = _resolve_caller_user_record(current_user, eff_user)
    caller_uid = user_rec.get("id") if user_rec else None
    db_path = _db_path()

    storage_root = _storage_dir()
    root_real = os.path.realpath(storage_root)
    trash_dir, _ = _trash_dir_and_meta(storage_root)
    force_permanent = bool(getattr(req, "permanent", False))

    resolved_targets = []
    for raw_p in raw_paths:
        canonical_rel, target_path = _resolve_storage_or_400(storage_root, raw_p)
        if canonical_rel == ".trash":
            raise HTTPException(status_code=400, detail="Gunakan Empty Trash untuk mengosongkan Trash Bin.")
        if _is_protected_trash_meta_rel(canonical_rel):
            raise HTTPException(status_code=403, detail="Tidak diizinkan menghapus metadata Trash.")
        if canonical_rel.startswith(".trash/") and not _can_access_trash_entry(storage_root, canonical_rel, eff_user, is_admin):
            raise HTTPException(status_code=403, detail="Tidak diizinkan menghapus item Trash milik pengguna lain.")
        perm = resolve_effective_path_permission(canonical_rel, user_rec, allowed_list, is_admin, db_path=db_path)
        if (not is_admin and not canonical_rel) or perm["level"] in ("none", "viewer"):
            raise HTTPException(status_code=403, detail="Tidak diizinkan menghapus berkas atau direktori terlarang.")
        if perm["level"] == "administrator" and perm["is_share_root"]:
            raise HTTPException(status_code=403, detail="Tidak diizinkan menghapus folder akar yang dibagikan.")
        if perm["level"] == "editor":
            if perm["is_share_root"] or caller_uid is None:
                raise HTTPException(status_code=403, detail="Editor hanya diizinkan menghapus item yang diunggah sendiri.")
            if os.path.exists(target_path):
                if os.path.isdir(target_path):
                    if not is_internal_dir_fully_owned_by_user(storage_root, canonical_rel, target_path, int(caller_uid), db_path=db_path):
                        raise HTTPException(status_code=403, detail="Folder berisi item milik pengguna lain dan tidak dapat dihapus oleh Editor.")
                else:
                    up_owner = get_internal_upload_owner(canonical_rel, db_path=db_path)
                    if not up_owner or int(up_owner["uploaded_by_user_id"]) != int(caller_uid):
                        raise HTTPException(status_code=403, detail="Editor hanya diizinkan menghapus berkas yang diunggah sendiri.")
        resolved_targets.append((canonical_rel, target_path))

    deleted_paths = []
    trashed_paths = []
    job_id = str(getattr(req, "job_id", None) or "").strip() or None
    owner_key, owner_is_admin = _resolve_clipboard_owner(current_user)
    _should_cancel = (lambda: _clipboard_job_is_cancelled(job_id)) if job_id else None
    done_entries = 0
    cancelled = False
    failed_err = None

    if job_id:
        total_bytes, total_items = _count_delete_entries(resolved_targets, root_real, force_permanent)
        _clipboard_job_init(job_id, owner_key, "delete", total_bytes, total_items, is_admin=owner_is_admin)

    def _on_del_step(delta_b: int, item_name: str) -> None:
        nonlocal done_entries
        done_entries += 1
        if job_id:
            _clipboard_job_add_bytes(job_id, delta_b, current_item=item_name, done_items=done_entries)

    os.makedirs(trash_dir, exist_ok=True)
    try:
        with _TRASH_META_LOCK:
            meta = _load_trash_meta(storage_root)
            meta_dirty = False
            for canonical_rel, target_path in resolved_targets:
                if _should_cancel is not None and _should_cancel():
                    cancelled = True
                    break
                if not canonical_rel or not os.path.exists(target_path) or target_path == root_real:
                    continue

                is_dir = os.path.isdir(target_path)
                in_trash = canonical_rel.startswith(".trash/")
                do_permanent = force_permanent or in_trash
                orig_name = os.path.basename(target_path)
                try:
                    if do_permanent:
                        if is_dir:
                            if job_id:
                                _rmtree_tracked(target_path, on_step=_on_del_step, should_cancel=_should_cancel)
                            else:
                                shutil.rmtree(target_path)
                        else:
                            fsize = 0
                            if job_id and not os.path.islink(target_path):
                                try:
                                    fsize = max(0, int(os.path.getsize(target_path)))
                                except OSError:
                                    fsize = 0
                            os.remove(target_path)
                            if job_id:
                                _on_del_step(fsize, orig_name)
                        if in_trash:
                            t_key = os.path.basename(target_path)
                            if t_key in meta:
                                meta.pop(t_key, None)
                                meta_dirty = True
                        deleted_paths.append(canonical_rel)
                    else:
                        trash_key = f"{uuid.uuid4().hex[:8]}__{orig_name}"
                        dest_path = _unique_dest_path(trash_dir, trash_key)
                        final_key = os.path.basename(dest_path)
                        try:
                            size_val = 0 if is_dir else int(os.path.getsize(target_path))
                        except OSError:
                            size_val = 0
                        shutil.move(target_path, dest_path)
                        meta[final_key] = {
                            "original_path": canonical_rel,
                            "original_name": orig_name,
                            "deleted_at": int(time.time()),
                            "deleted_by": eff_user or "",
                            "is_dir": is_dir,
                            "size": size_val,
                        }
                        meta_dirty = True
                        trashed_paths.append(canonical_rel)
                        deleted_paths.append(canonical_rel)
                        if job_id:
                            _on_del_step(size_val, orig_name)

                    remove_internal_upload_records(canonical_rel, is_dir=is_dir, db_path=db_path)
                    delete_internal_shares_under_path(canonical_rel, is_dir=is_dir, db_path=db_path)
                    remove_media_metadata_and_favorites(canonical_rel, is_dir=is_dir, db_path=db_path)
                    remove_music_library_paths(canonical_rel, is_dir=is_dir, db_path=db_path)
                except _ClipboardCancelledError:
                    cancelled = True
                    break
                except Exception as e:
                    failed_err = str(e)
                    logger.error(f"Gagal menghapus target: {str(e)}")
            if meta_dirty:
                _save_trash_meta(storage_root, meta)
    finally:
        if job_id:
            final_st = "cancelled" if cancelled else ("error" if (failed_err and not deleted_paths) else "done")
            _clipboard_job_finish(job_id, status=final_st, error=failed_err)

    if cancelled:
        if deleted_paths:
            invalidate_gallery_scan_cache()
        invalidate_disk_usage_cache()
        return {
            "success": False,
            "cancelled": True,
            "deleted_count": len(deleted_paths),
            "deleted_paths": deleted_paths,
            "trashed_count": len(trashed_paths),
            "permanent": force_permanent,
            "detail": "Delete cancelled.",
        }

    try:
        action_label = "STORAGE_DELETE_PERMANENT" if force_permanent else "STORAGE_DELETE"
        log_activity(None, None, action_label, f"User '{eff_user or 'anonymous'}' menghapus {len(deleted_paths)} target", {"deleted_paths": deleted_paths, "trashed": len(trashed_paths), "permanent": force_permanent})
    except Exception:
        pass

    if deleted_paths:
        invalidate_gallery_scan_cache()
    invalidate_disk_usage_cache()
    return {
        "success": True,
        "deleted_count": len(deleted_paths),
        "deleted_paths": deleted_paths,
        "trashed_count": len(trashed_paths),
        "permanent": force_permanent,
    }


@router.post("/trash/restore")
def restore_from_trash(
    req: TrashRestoreRequest,
    username: Optional[str] = Query(default=None),
    allowed_disks: Optional[str] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Mengembalikan berkas/folder dari Trash Bin ke lokasi aslinya."""
    raw_paths = []
    if req.paths:
        raw_paths = [p for p in req.paths if p and str(p).strip()]
    elif req.path and str(req.path).strip():
        raw_paths = [req.path]
    if not raw_paths:
        raise HTTPException(status_code=400, detail="Path tidak boleh kosong.")

    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(
        current_user, username or req.username, allowed_disks
    )
    user_rec = _resolve_caller_user_record(current_user, eff_user)
    db_path = _db_path()
    storage_root = _storage_dir()

    restored = []
    with _TRASH_META_LOCK:
        meta = _load_trash_meta(storage_root)
        meta_dirty = False
        for raw_p in raw_paths:
            canonical_rel, target_path = _resolve_storage_or_400(storage_root, raw_p)
            if not canonical_rel.startswith(".trash/"):
                continue
            tkey = _trash_top_entry_name(canonical_rel)
            if not tkey or tkey == ".trash_meta.json":
                raise HTTPException(status_code=403, detail="Tidak diizinkan memulihkan metadata Trash.")
            rec = meta.get(tkey) or {}
            deleted_by = str(rec.get("deleted_by") or "").strip().lower()
            if not is_admin and (not deleted_by or deleted_by != str(eff_user or "").strip().lower()):
                raise HTTPException(status_code=403, detail="Tidak diizinkan memulihkan item Trash milik pengguna lain.")
            perm = resolve_effective_path_permission(canonical_rel, user_rec, allowed_list, is_admin, db_path=db_path)
            if perm["level"] in ("none", "viewer"):
                raise HTTPException(status_code=403, detail="Tidak diizinkan memulihkan item dari Trash.")
            if not os.path.exists(target_path):
                continue
            orig_rel = str(rec.get("original_path") or "").strip().strip("/")
            orig_name = str(rec.get("original_name") or tkey.split("__", 1)[-1]).strip() or tkey
            if orig_rel:
                try:
                    dest_rel, dest_abs = resolve_safe_storage_target(storage_root, orig_rel)
                except ValueError:
                    dest_rel, dest_abs = resolve_safe_storage_target(storage_root, orig_name)
            else:
                dest_rel, dest_abs = resolve_safe_storage_target(storage_root, orig_name)
            if _is_trash_rel(dest_rel) or _is_protected_trash_meta_rel(dest_rel):
                raise HTTPException(status_code=403, detail="Tidak diizinkan memulihkan item ke dalam Trash.")
            dest_perm = resolve_effective_path_permission(dest_rel, user_rec, allowed_list, is_admin, db_path=db_path)
            if (not is_admin and not dest_rel) or dest_perm["level"] not in ("system_admin", "owner", "administrator", "editor"):
                raise HTTPException(status_code=403, detail="Tidak diizinkan memulihkan item ke direktori tujuan.")
            dest_parent = os.path.dirname(dest_abs)
            os.makedirs(dest_parent, exist_ok=True)
            final_dest = _unique_dest_path(dest_parent, os.path.basename(dest_abs))
            shutil.move(target_path, final_dest)
            final_rel = os.path.relpath(final_dest, storage_root).replace("\\", "/")
            restored.append({"from": canonical_rel, "to": final_rel})
            if tkey in meta:
                meta.pop(tkey, None)
                meta_dirty = True
        if meta_dirty:
            _save_trash_meta(storage_root, meta)

    if restored:
        invalidate_gallery_scan_cache()
        invalidate_disk_usage_cache()
    return {"success": True, "restored_count": len(restored), "restored": restored}


@router.post("/trash/empty")
def empty_trash_bin(
    username: Optional[str] = Query(default=None),
    allowed_disks: Optional[str] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Mengosongkan seluruh isi Trash Bin secara permanen."""
    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(current_user, username, allowed_disks)
    user_rec = _resolve_caller_user_record(current_user, eff_user)
    db_path = _db_path()
    perm = resolve_effective_path_permission(".trash", user_rec, allowed_list, is_admin, db_path=db_path)
    if perm["level"] in ("none", "viewer"):
        raise HTTPException(status_code=403, detail="Tidak diizinkan mengosongkan Trash Bin.")

    storage_root = _storage_dir()
    trash_dir, _ = _trash_dir_and_meta(storage_root)
    removed = 0
    clean_u = str(eff_user or "").strip().lower()
    with _TRASH_META_LOCK:
        meta = _load_trash_meta(storage_root)
        if is_admin:
            if os.path.isdir(trash_dir):
                for entry in os.listdir(trash_dir):
                    if entry == ".trash_meta.json":
                        continue
                    fp = os.path.join(trash_dir, entry)
                    try:
                        if os.path.isdir(fp) and not os.path.islink(fp):
                            shutil.rmtree(fp)
                        else:
                            os.remove(fp)
                        removed += 1
                    except Exception as exc:
                        logger.warning(f"Gagal menghapus item trash {entry}: {exc}")
            _save_trash_meta(storage_root, {})
        else:
            meta_dirty = False
            if os.path.isdir(trash_dir) and clean_u:
                for entry in os.listdir(trash_dir):
                    if entry == ".trash_meta.json":
                        continue
                    owner = str((meta.get(entry) or {}).get("deleted_by") or "").strip().lower()
                    if owner != clean_u:
                        continue
                    fp = os.path.join(trash_dir, entry)
                    try:
                        if os.path.isdir(fp) and not os.path.islink(fp):
                            shutil.rmtree(fp)
                        else:
                            os.remove(fp)
                        removed += 1
                        if entry in meta:
                            meta.pop(entry, None)
                            meta_dirty = True
                    except Exception as exc:
                        logger.warning(f"Gagal menghapus item trash {entry}: {exc}")
            if meta_dirty:
                _save_trash_meta(storage_root, meta)

    invalidate_disk_usage_cache()
    return {"success": True, "removed_count": removed}


def _launch_storage_job(op_name: str, worker_fn, owner_uid: Optional[int] = None) -> Dict[str, Any]:
    """Menjalankan operasi storage besar (copy/move/delete) sebagai background job terpantau."""
    job_id = uuid.uuid4().hex[:16]
    rec = {
        "job_id": job_id,
        "owner_uid": int(owner_uid) if owner_uid is not None else None,
        "operation": op_name,
        "status": "running",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "result": None,
        "error": None,
    }
    with _STORAGE_JOBS_LOCK:
        if len(_STORAGE_JOBS) > 200:
            done_keys = [k for k, v in _STORAGE_JOBS.items() if v.get("status") != "running"]
            for k in done_keys[: max(0, len(done_keys) - 50)]:
                _STORAGE_JOBS.pop(k, None)
        _STORAGE_JOBS[job_id] = rec

    def _runner():
        try:
            res = worker_fn()
            with _STORAGE_JOBS_LOCK:
                rec["status"] = "completed"
                rec["result"] = res
        except Exception as exc:
            with _STORAGE_JOBS_LOCK:
                rec["status"] = "failed"
                rec["error"] = str(exc)

    threading.Thread(target=_runner, daemon=True, name=f"storage-job-{job_id}").start()
    return dict(rec)


@router.get("/jobs/{job_id}")
def get_storage_job_status(job_id: str, current_user: Dict[str, Any] = Depends(get_current_user)):
    """Memeriksa status dan progres background job copy/move/delete."""
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    caller_uid = int(user_rec.get("id") or 0)
    caller_uname = str(user_rec.get("username") or "").strip().lower()
    caller_role = normalize_user_role(user_rec.get("role"))
    caller_is_admin = bool(caller_role in ("admin", "root") or is_admin_username(caller_uname))
    with _STORAGE_JOBS_LOCK:
        job = _STORAGE_JOBS.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job storage tidak ditemukan.")
        owner_uid = job.get("owner_uid")
        if owner_uid is not None and int(owner_uid) != caller_uid and not caller_is_admin:
            raise HTTPException(status_code=403, detail="Tidak diizinkan mengakses status job milik pengguna lain.")
        return dict(job)


@router.post("/jobs/copy")
def enqueue_copy_job(
    req: CopyMoveRequest,
    username: Optional[str] = Query(default=None),
    allowed_disks: Optional[str] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    return _launch_storage_job(
        "copy",
        lambda: copy_files_or_folders(req, username=username, allowed_disks=allowed_disks, current_user=current_user),
        owner_uid=int(user_rec.get("id") or 0),
    )


@router.post("/jobs/move")
def enqueue_move_job(
    req: CopyMoveRequest,
    username: Optional[str] = Query(default=None),
    allowed_disks: Optional[str] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    return _launch_storage_job(
        "move",
        lambda: move_files_or_folders(req, username=username, allowed_disks=allowed_disks, current_user=current_user),
        owner_uid=int(user_rec.get("id") or 0),
    )


@router.post("/jobs/delete")
def enqueue_delete_job(
    req: DeleteRequest,
    username: Optional[str] = Query(default=None),
    allowed_disks: Optional[str] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    return _launch_storage_job(
        "delete",
        lambda: delete_file_or_folder(req, username=username, allowed_disks=allowed_disks, current_user=current_user),
        owner_uid=int(user_rec.get("id") or 0),
    )


@router.get("/explorer", response_class=HTMLResponse)
def get_storage_explorer_page(
    path: Optional[str] = Query(default=""),
):
    """
    Menyajikan Modern Storage Explorer Web Single-Page Application.
    Mendukung tampilan Kartu Grid & List, dynamic thumbnails, video streaming player,
    drag-and-drop upload, dan aksi cepat 'Salin untuk WhatsApp'.
    """
    template_paths = [
        os.path.join(os.path.dirname(__file__), "..", "templates", "explorer.html"),
        os.path.join(os.path.dirname(__file__), "templates", "explorer.html"),
        os.path.join(_data_dir(), "templates", "explorer.html"),
    ]
    html_content = None
    for p in template_paths:
        if os.path.exists(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    html_content = f.read()
                break
            except Exception:
                pass

    if not html_content:
        html_content = "<html><body><h3>MyServer Explorer: template not found</h3></body></html>"

    return HTMLResponse(content=html_content, status_code=200)


# ==============================================================================
# PUBLIC SHARE LINK MANAGEMENT ENDPOINTS (JWT-AUTHENTICATED - SHL-01)
# ==============================================================================

MAX_PUBLIC_SHARE_UPLOAD_MB = 102400


def validate_public_share_role_and_limit(
    raw_role: Optional[str],
    raw_max_upload_mb: Any,
    is_dir: bool,
) -> Tuple[str, Optional[int]]:
    """Validasi role ('viewer'|'editor') dan max_upload_mb (None atau int 1..102400) untuk tautan publik."""
    if raw_role is None or not str(raw_role).strip():
        norm_role = "viewer"
    else:
        norm_role = str(raw_role).strip().lower()
    if norm_role not in ("viewer", "editor"):
        raise HTTPException(
            status_code=400,
            detail="Peran tautan publik tidak valid. Hanya 'viewer' atau 'editor' yang diizinkan.",
        )
    eff_role = "editor" if (norm_role == "editor" and bool(is_dir)) else "viewer"

    if raw_max_upload_mb is None:
        return eff_role, None
    if isinstance(raw_max_upload_mb, bool) or not isinstance(raw_max_upload_mb, int):
        raise HTTPException(
            status_code=400,
            detail=f"Nilai max_upload_mb harus berupa bilangan bulat antara 1 hingga {MAX_PUBLIC_SHARE_UPLOAD_MB} MB.",
        )
    if raw_max_upload_mb < 1 or raw_max_upload_mb > MAX_PUBLIC_SHARE_UPLOAD_MB:
        raise HTTPException(
            status_code=400,
            detail=f"Nilai max_upload_mb harus antara 1 hingga {MAX_PUBLIC_SHARE_UPLOAD_MB} MB.",
        )
    return eff_role, int(raw_max_upload_mb) * 1024 * 1024


@router.post("/shares")
def create_storage_public_share(
    req: PublicShareCreateRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Membuat tautan berbagi publik baru untuk berkas atau folder di dalam allowed_disks pengguna."""
    storage_root = _storage_dir()
    canonical_rel, target_abs = _resolve_storage_or_400(storage_root, req.path)
    if not canonical_rel:
        raise HTTPException(status_code=400, detail="Path berkas atau folder tidak boleh kosong.")

    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(current_user, None, None)
    if _is_protected_trash_meta_rel(canonical_rel) or (not is_admin and _is_trash_rel(canonical_rel)):
        raise HTTPException(status_code=403, detail="Tidak diizinkan membagikan item di dalam Trash.")
    user_rec = _resolve_caller_user_record(current_user, eff_user)
    db_path = _db_path()
    perm = resolve_effective_path_permission(canonical_rel, user_rec, allowed_list, is_admin, db_path=db_path)
    if perm["level"] not in ("system_admin", "owner", "administrator"):
        raise HTTPException(
            status_code=403,
            detail="Tidak diizinkan membagikan berkas atau direktori di luar otorisasi akun.",
        )

    if not os.path.exists(target_abs):
        raise HTTPException(status_code=404, detail="Berkas atau direktori tidak ditemukan.")

    target_is_dir = os.path.isdir(target_abs)
    eff_role, max_upload_bytes = validate_public_share_role_and_limit(
        getattr(req, "role", "viewer"),
        getattr(req, "max_upload_mb", None),
        target_is_dir,
    )

    db_path = _db_path()
    if req.public_base_url is not None:
        raw_base = str(req.public_base_url or "").strip().rstrip("/")
        if not is_admin:
            current_base = get_public_base_url(db_path=db_path).strip().rstrip("/")
            if raw_base and raw_base != current_base:
                raise HTTPException(
                    status_code=403,
                    detail="Hanya administrator yang diizinkan mengubah Public Base URL.",
                )
        else:
            try:
                set_public_base_url(req.public_base_url, db_path=db_path)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc))

    expires_at = None
    if req.expires_in_hours is not None:
        try:
            hrs = float(req.expires_in_hours)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="Nilai expires_in_hours tidak valid.")
        if hrs > 0:
            now_utc = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
            expires_at = (now_utc + timedelta(hours=hrs)).isoformat() + "Z"
    elif req.expires_at and str(req.expires_at).strip():
        expires_at = str(req.expires_at).strip()

    owner_uid = None
    if isinstance(current_user, dict):
        owner_uid = current_user.get("user_id") or current_user.get("uid")
    if owner_uid is None:
        u_rec = get_user_by_username(eff_user, db_path=db_path)
        owner_uid = u_rec["id"] if u_rec else None

    clean_pwd = str(req.password).strip() if (req.password and str(req.password).strip()) else None
    share_rec = create_public_share(
        owner_username=eff_user,
        owner_user_id=owner_uid,
        target_path=canonical_rel,
        is_dir=target_is_dir,
        label=(req.label or os.path.basename(canonical_rel)),
        expires_at=expires_at,
        password=clean_pwd,
        role=eff_role,
        max_upload_bytes=max_upload_bytes,
        db_path=db_path,
    )
    try:
        log_activity(
            None,
            None,
            "PUBLIC_SHARE_CREATED",
            f"User '{eff_user}' membuat tautan berbagi publik '{canonical_rel}'",
            {
                "token": share_rec["token"],
                "path": canonical_rel,
                "is_dir": share_rec["is_dir"],
                "role": share_rec["role"],
                "max_upload_bytes": share_rec["max_upload_bytes"],
            },
            db_path=db_path,
        )
    except Exception:
        pass
    return {"success": True, "share": share_rec}


@router.get("/shares")
def list_storage_public_shares(
    include_revoked: bool = Query(default=False),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Menampilkan daftar tautan berbagi publik milik pengguna atau yang dikelola Scoped Folder Admin."""
    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(current_user, None, None)
    db_path = _db_path()
    if is_admin:
        shares = list_public_shares(
            owner_username=eff_user,
            is_admin=True,
            include_revoked=bool(include_revoked),
            db_path=db_path,
        )
    else:
        user_rec = _resolve_caller_user_record(current_user, eff_user, db_path=db_path)
        all_shares = list_public_shares(
            owner_username=None,
            is_admin=True,
            include_revoked=bool(include_revoked),
            db_path=db_path,
        )
        shares = []
        for s in all_shares:
            if str(s.get("owner_username") or "").strip().lower() == eff_user.lower():
                shares.append(s)
                continue
            s_perm = resolve_effective_path_permission(
                str(s.get("target_path") or ""),
                user_rec,
                allowed_list,
                is_admin=False,
                db_path=db_path,
            )
            if s_perm["level"] == "administrator":
                shares.append(s)
    return {
        "shares": shares,
        "total": len(shares),
        "public_base_url": get_public_base_url(db_path=db_path),
        "username": eff_user,
        "is_admin": is_admin,
    }


@router.put("/shares/settings")
def update_storage_public_share_settings(
    req: PublicShareSettingsRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Menyimpan pengaturan Public Base URL untuk tautan berbagi publik (Hanya Administrator)."""
    _, _, is_admin = _resolve_authenticated_acl(current_user, None, None)
    if not is_admin:
        raise HTTPException(
            status_code=403,
            detail="Hanya administrator yang diizinkan mengubah Public Base URL.",
        )
    db_path = _db_path()
    try:
        clean_url = set_public_base_url(req.public_base_url or "", db_path=db_path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"success": True, "public_base_url": clean_url}


@router.delete("/shares/{share_token}")
def delete_storage_public_share(
    share_token: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Mencabut (revoke) tautan berbagi publik berdasarkan token (pemilik, system admin, atau Scoped Folder Admin)."""
    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(current_user, None, None)
    db_path = _db_path()
    can_revoke_as_admin = bool(is_admin)
    if not can_revoke_as_admin:
        existing_share = get_public_share(share_token, db_path=db_path, include_secret=False)
        if not existing_share:
            raise HTTPException(status_code=404, detail="Tautan berbagi tidak ditemukan.")
        if str(existing_share.get("owner_username") or "").strip().lower() != eff_user.lower():
            user_rec = _resolve_caller_user_record(current_user, eff_user, db_path=db_path)
            s_perm = resolve_effective_path_permission(
                str(existing_share.get("target_path") or ""),
                user_rec,
                allowed_list,
                is_admin=False,
                db_path=db_path,
            )
            if s_perm["level"] == "administrator":
                can_revoke_as_admin = True
    ok, reason = revoke_public_share(
        token=share_token,
        requester_username=eff_user,
        is_admin=can_revoke_as_admin,
        db_path=db_path,
    )
    if not ok and reason == "not_found":
        raise HTTPException(status_code=404, detail="Tautan berbagi tidak ditemukan.")
    if not ok and reason == "forbidden":
        raise HTTPException(status_code=403, detail="Tidak diizinkan mencabut tautan milik pengguna lain.")
    try:
        log_activity(
            None,
            None,
            "PUBLIC_SHARE_REVOKED",
            f"User '{eff_user}' mencabut tautan berbagi publik '{share_token}'",
            {"token": share_token},
            db_path=db_path,
        )
    except Exception:
        pass
    return {"success": True, "token": share_token, "status": "revoked"}


# ==============================================================================
# INTERNAL ACCOUNT SHARING ENDPOINTS (SHRL-02)
# ==============================================================================

_INTERNAL_GRANT_ALLOWED_ROLES = ("viewer", "editor", "administrator")


def _caller_grant_ceiling_rank(perm_level: str) -> int:
    if perm_level in ("system_admin", "owner", "administrator"):
        return 3
    return 0


@router.get("/share-accounts")
def get_share_account_candidates(
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Mengembalikan daftar akun non-sensitif [{id, username}] selain pemanggil untuk picker berbagi internal."""
    eff_user, _, _ = _resolve_authenticated_acl(current_user, None, None)
    db_path = _db_path()
    user_rec = _resolve_caller_user_record(current_user, eff_user, db_path=db_path)
    caller_uid = user_rec.get("id") if user_rec else None
    accounts = list_share_account_candidates(exclude_user_id=caller_uid, db_path=db_path)
    return {"accounts": accounts}


@router.get("/shared-with-me")
def get_shared_with_me(
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Menampilkan daftar berkas/folder yang dibagikan ke akun pemanggil via internal_shares."""
    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(current_user, None, None)
    db_path = _db_path()
    storage_root = _storage_dir()
    user_rec = _resolve_caller_user_record(current_user, eff_user, db_path=db_path)
    caller_uid = user_rec.get("id") if user_rec else None
    if caller_uid is None:
        return {"items": [], "total": 0}

    grants = list_internal_shares_for_grantee(int(caller_uid), db_path=db_path)
    items: List[Dict[str, Any]] = []
    for g in grants:
        if int(g.get("owner_user_id") or -1) == int(caller_uid):
            continue
        tp = str(g.get("target_path") or "").strip().replace("\\", "/").strip("/")
        if not tp:
            continue
        try:
            canonical_rel, target_abs = resolve_safe_storage_target(storage_root, tp)
        except ValueError:
            continue
        if not os.path.exists(target_abs):
            continue
        perm = resolve_effective_path_permission(
            canonical_rel,
            user_rec,
            allowed_list,
            is_admin=False,
            db_path=db_path,
        )
        if perm["level"] == "none":
            continue
        items.append({
            "id": int(g["id"]),
            "target_path": canonical_rel,
            "name": os.path.basename(canonical_rel) or canonical_rel,
            "is_dir": bool(os.path.isdir(target_abs)),
            "role": str(perm["level"] if perm["via"] == "internal_share" else g["role"]),
            "owner_username": str(g.get("owner_username") or ""),
            "exists": True,
            "created_at": str(g.get("created_at") or ""),
            "updated_at": str(g.get("updated_at") or ""),
        })
    return {"items": items, "total": len(items)}


@router.get("/account-shares")
def list_account_shares(
    target_path: str = Query(...),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Menampilkan daftar izin berbagi internal pada target_path tertentu."""
    storage_root = _storage_dir()
    canonical_rel, _ = _resolve_storage_or_400(storage_root, target_path)
    if not canonical_rel:
        raise HTTPException(status_code=400, detail="target_path tidak boleh kosong.")
    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(current_user, None, None)
    if _is_protected_trash_meta_rel(canonical_rel) or (not is_admin and _is_trash_rel(canonical_rel)):
        raise HTTPException(status_code=403, detail="Tidak diizinkan membagikan item di dalam Trash.")
    db_path = _db_path()
    user_rec = _resolve_caller_user_record(current_user, eff_user, db_path=db_path)
    perm = resolve_effective_path_permission(canonical_rel, user_rec, allowed_list, is_admin, db_path=db_path)
    if perm["level"] not in ("system_admin", "owner", "administrator"):
        raise HTTPException(status_code=403, detail="Tidak diizinkan mengelola berbagi internal untuk jalur ini.")
    shares = list_internal_shares_for_path(canonical_rel, db_path=db_path)
    return {"shares": shares, "total": len(shares), "caller_role": perm["level"]}


@router.post("/account-shares")
def create_or_update_account_share(
    req: InternalShareCreateRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Memberikan atau memperbarui izin berbagi internal ke akun Backend lain."""
    storage_root = _storage_dir()
    canonical_rel, target_abs = _resolve_storage_or_400(storage_root, req.target_path)
    if not canonical_rel:
        raise HTTPException(status_code=400, detail="target_path tidak boleh kosong.")

    req_role = str(req.role or "viewer").strip().lower()
    if req_role not in _INTERNAL_GRANT_ALLOWED_ROLES:
        raise HTTPException(status_code=400, detail="Peran berbagi internal harus viewer, editor, atau administrator.")

    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(current_user, None, None)
    if _is_protected_trash_meta_rel(canonical_rel) or (not is_admin and _is_trash_rel(canonical_rel)):
        raise HTTPException(status_code=403, detail="Tidak diizinkan membagikan item di dalam Trash.")
    db_path = _db_path()
    user_rec = _resolve_caller_user_record(current_user, eff_user, db_path=db_path)
    perm = resolve_effective_path_permission(canonical_rel, user_rec, allowed_list, is_admin, db_path=db_path)
    ceiling = _caller_grant_ceiling_rank(perm["level"])
    if ceiling <= 0:
        raise HTTPException(status_code=403, detail="Tidak diizinkan membagikan jalur ini secara internal.")
    if _INTERNAL_ROLE_RANKS.get(req_role, 99) > ceiling:
        raise HTTPException(status_code=403, detail="Tidak dapat memberikan peran lebih tinggi dari otoritas Anda.")

    if not os.path.exists(target_abs):
        raise HTTPException(status_code=404, detail="Berkas atau folder target tidak ditemukan.")

    grantee_uname = str(req.grantee_username or "").strip().lower()
    if not grantee_uname:
        raise HTTPException(status_code=400, detail="grantee_username wajib diisi.")
    if grantee_uname == eff_user.lower():
        raise HTTPException(status_code=400, detail="Tidak dapat membagikan ke akun sendiri.")

    grantee_rec = get_user_by_username(grantee_uname, db_path=db_path)
    if not grantee_rec:
        raise HTTPException(status_code=404, detail="Akun penerima tidak ditemukan.")

    target_is_dir = os.path.isdir(target_abs)
    eff_role = req_role if target_is_dir else "viewer"
    owner_uid = user_rec.get("id") if user_rec else None

    share_rec = upsert_internal_share(
        owner_user_id=owner_uid,
        owner_username=eff_user,
        target_path=canonical_rel,
        is_dir=target_is_dir,
        grantee_user_id=int(grantee_rec["id"]),
        grantee_username=str(grantee_rec["username"]),
        role=eff_role,
        db_path=db_path,
    )
    try:
        log_activity(
            None,
            None,
            "INTERNAL_SHARE_GRANTED",
            f"User '{eff_user}' membagikan '{canonical_rel}' ke '{grantee_rec['username']}' ({eff_role})",
            {"path": canonical_rel, "grantee": grantee_rec["username"], "role": eff_role, "grant_id": share_rec["id"]},
            db_path=db_path,
        )
    except Exception:
        pass
    return {"success": True, "share": share_rec}


def _handle_update_account_share_role(
    grant_id: int,
    req: InternalShareUpdateRequest,
    current_user: Dict[str, Any],
) -> Dict[str, Any]:
    req_role = str(req.role or "").strip().lower()
    if req_role not in _INTERNAL_GRANT_ALLOWED_ROLES:
        raise HTTPException(status_code=400, detail="Peran berbagi internal harus viewer, editor, atau administrator.")
    db_path = _db_path()
    grant = get_internal_share_by_id(grant_id, db_path=db_path)
    if not grant:
        raise HTTPException(status_code=404, detail="Izin berbagi internal tidak ditemukan.")

    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(current_user, None, None)
    user_rec = _resolve_caller_user_record(current_user, eff_user, db_path=db_path)
    perm = resolve_effective_path_permission(grant["target_path"], user_rec, allowed_list, is_admin, db_path=db_path)
    ceiling = _caller_grant_ceiling_rank(perm["level"])
    if ceiling <= 0:
        raise HTTPException(status_code=403, detail="Tidak diizinkan mengubah izin berbagi internal untuk jalur ini.")
    if _INTERNAL_ROLE_RANKS.get(req_role, 99) > ceiling:
        raise HTTPException(status_code=403, detail="Tidak dapat memberikan peran lebih tinggi dari otoritas Anda.")

    eff_role = req_role if bool(grant["is_dir"]) else "viewer"
    updated = update_internal_share_role(grant_id, eff_role, db_path=db_path)
    if not updated:
        raise HTTPException(status_code=404, detail="Izin berbagi internal tidak ditemukan.")
    try:
        log_activity(
            None,
            None,
            "INTERNAL_SHARE_UPDATED",
            f"User '{eff_user}' memperbarui izin '{grant['target_path']}' untuk '{grant['grantee_username']}' menjadi '{eff_role}'",
            {"grant_id": grant_id, "path": grant["target_path"], "role": eff_role},
            db_path=db_path,
        )
    except Exception:
        pass
    return {"success": True, "share": updated}


@router.patch("/account-shares/{grant_id}")
def patch_account_share_role(
    grant_id: int,
    req: InternalShareUpdateRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Memperbarui peran izin berbagi internal (PATCH)."""
    return _handle_update_account_share_role(grant_id, req, current_user)


@router.put("/account-shares/{grant_id}")
def put_account_share_role(
    grant_id: int,
    req: InternalShareUpdateRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Memperbarui peran izin berbagi internal (PUT)."""
    return _handle_update_account_share_role(grant_id, req, current_user)


@router.delete("/account-shares/{grant_id}")
def revoke_account_share(
    grant_id: int,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Mencabut izin berbagi internal (oleh admin/owner/scoped-admin atau penerima untuk keluar)."""
    db_path = _db_path()
    grant = get_internal_share_by_id(grant_id, db_path=db_path)
    if not grant:
        raise HTTPException(status_code=404, detail="Izin berbagi internal tidak ditemukan.")

    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(current_user, None, None)
    user_rec = _resolve_caller_user_record(current_user, eff_user, db_path=db_path)
    caller_uid = user_rec.get("id") if user_rec else None
    is_grantee = bool(
        (caller_uid is not None and int(caller_uid) == int(grant["grantee_user_id"]))
        or str(grant.get("grantee_username") or "").strip().lower() == eff_user.lower()
    )
    if not is_grantee:
        perm = resolve_effective_path_permission(grant["target_path"], user_rec, allowed_list, is_admin, db_path=db_path)
        if perm["level"] not in ("system_admin", "owner", "administrator"):
            raise HTTPException(status_code=403, detail="Tidak diizinkan mencabut izin berbagi internal ini.")

    delete_internal_share(grant_id, db_path=db_path)
    try:
        log_activity(
            None,
            None,
            "INTERNAL_SHARE_REVOKED",
            f"User '{eff_user}' mencabut izin berbagi '{grant['target_path']}' dari '{grant['grantee_username']}'",
            {"grant_id": grant_id, "path": grant["target_path"], "grantee": grant["grantee_username"]},
            db_path=db_path,
        )
    except Exception:
        pass
    return {"success": True, "id": grant_id, "status": "revoked"}


# ==============================================================================
# STORAGE SEARCH & GALLERY ENDPOINTS (v2.1.0)
# ==============================================================================

_GALLERY_IMAGE_EXTS = {
    ".jpg", ".jpeg", ".jpe", ".jfif", ".png", ".webp", ".bmp", ".gif", ".svg", ".ico",
    ".tiff", ".tif", ".avif", ".heic", ".heif", ".hif", ".jxl", ".jp2", ".j2k",
    ".psd", ".tga", ".dds", ".dng", ".raw", ".cr2", ".cr3", ".nef", ".arw",
    ".orf", ".rw2", ".raf", ".pef", ".srw",
}
_GALLERY_VIDEO_EXTS = {
    ".mp4", ".m4v", ".mkv", ".webm", ".mov", ".avi", ".ts", ".m2ts", ".mts",
    ".3gp", ".3g2", ".flv", ".f4v", ".wmv", ".asf", ".mpg", ".mpeg", ".mpe",
    ".mpv", ".ogv", ".vob", ".rm", ".rmvb", ".divx", ".xvid", ".mxf",
}


def _parse_exif_datetime_str(raw: Any) -> Optional[int]:
    """Parse EXIF 'YYYY:MM:DD HH:MM:SS' or ISO datetime string into epoch seconds."""
    if raw is None:
        return None
    text = str(raw).strip().strip("\x00")
    if not text or text.startswith("0000:00:00"):
        return None
    for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            dt = datetime.strptime(text[:19], fmt)
            ts = int(dt.timestamp())
            if 631152000 <= ts <= int(time.time()) + 86400:
                return ts
        except Exception:
            continue
    return None


def _extract_jpeg_exif_raw(abs_path: str) -> Optional[int]:
    """Pure-Python lightweight JPEG APP1 EXIF DateTimeOriginal parser."""
    try:
        with open(abs_path, "rb") as fp:
            head = fp.read(65536)
        if not head.startswith(b"\xff\xd8"):
            return None
        pos = 2
        n = len(head)
        while pos + 4 <= n:
            if head[pos] != 0xFF:
                break
            marker = head[pos + 1]
            if marker in (0xD8, 0xD9, 0xDA):
                break
            seg_len = struct.unpack(">H", head[pos + 2: pos + 4])[0]
            seg_start = pos + 4
            seg_end = seg_start + max(0, seg_len - 2)
            if marker == 0xE1 and head[seg_start: seg_start + 6] == b"Exif\x00\x00":
                tiff = head[seg_start + 6: seg_end]
                if len(tiff) < 8:
                    return None
                endian = "<" if tiff[:2] == b"II" else (">" if tiff[:2] == b"MM" else "")
                if not endian:
                    return None
                ifd0_off = struct.unpack(endian + "I", tiff[4:8])[0]

                def _read_ifd(off: int) -> Dict[int, Any]:
                    tags: Dict[int, Any] = {}
                    if off + 2 > len(tiff):
                        return tags
                    cnt = struct.unpack(endian + "H", tiff[off: off + 2])[0]
                    for i in range(cnt):
                        ent_off = off + 2 + i * 12
                        if ent_off + 12 > len(tiff):
                            break
                        tag_id, typ, count = struct.unpack(endian + "HHI", tiff[ent_off: ent_off + 8])
                        val_bytes = tiff[ent_off + 8: ent_off + 12]
                        if typ == 2 and count >= 19:  # ASCII datetime string
                            str_off = struct.unpack(endian + "I", val_bytes)[0]
                            if str_off + count <= len(tiff):
                                tags[tag_id] = tiff[str_off: str_off + count].decode("ascii", errors="ignore")
                        elif typ == 4 and count == 1:
                            tags[tag_id] = struct.unpack(endian + "I", val_bytes)[0]
                    return tags

                ifd0 = _read_ifd(ifd0_off)
                if 0x8769 in ifd0:
                    exif_ifd = _read_ifd(int(ifd0[0x8769]))
                    for tag in (0x9003, 0x9004):
                        ts = _parse_exif_datetime_str(exif_ifd.get(tag))
                        if ts:
                            return ts
                ts = _parse_exif_datetime_str(ifd0.get(0x0132))
                if ts:
                    return ts
                return None
            pos = seg_start + max(0, seg_len - 2)
    except Exception:
        return None
    return None


def _extract_image_taken_at(abs_path: str) -> Optional[int]:
    """Extract original capture timestamp from image EXIF metadata (with PIL + pure-Python fallback)."""
    try:
        from PIL import Image
        try:
            import pillow_heif  # type: ignore
            pillow_heif.register_heif_opener()
        except Exception:
            pass
        with Image.open(abs_path) as im:
            exif = im.getexif()
            if exif:
                try:
                    exif_ifd = exif.get_ifd(0x8769)
                    if exif_ifd:
                        for tag_id in (36867, 36868):  # DateTimeOriginal, DateTimeDigitized
                            ts = _parse_exif_datetime_str(exif_ifd.get(tag_id))
                            if ts:
                                return ts
                except Exception:
                    pass
                for tag_id in (36867, 36868, 306):  # DateTimeOriginal, DateTimeDigitized, DateTime
                    ts = _parse_exif_datetime_str(exif.get(tag_id))
                    if ts:
                        return ts
    except Exception:
        pass
    return _extract_jpeg_exif_raw(abs_path)


def _extract_mp4_mvhd_creation_time(abs_path: str) -> Optional[int]:
    """Fast pure-Python parser for MP4/MOV moov->mvhd creation_time atom."""
    try:
        file_size = os.path.getsize(abs_path)
        if file_size < 16:
            return None
        with open(abs_path, "rb") as fp:
            def _scan_boxes(start: int, end: int, target: bytes) -> Optional[Tuple[int, int]]:
                pos = start
                while pos + 8 <= end:
                    fp.seek(pos)
                    hdr = fp.read(8)
                    if len(hdr) < 8:
                        break
                    box_size, box_type = struct.unpack(">I4s", hdr)
                    hdr_len = 8
                    if box_size == 1:
                        ext_hdr = fp.read(8)
                        if len(ext_hdr) < 8:
                            break
                        box_size = struct.unpack(">Q", ext_hdr)[0]
                        hdr_len = 16
                    elif box_size == 0:
                        box_size = end - pos
                    if box_size < hdr_len:
                        break
                    if box_type == target:
                        return (pos + hdr_len, min(end, pos + box_size))
                    pos += box_size
                return None

            moov_span = _scan_boxes(0, file_size, b"moov")
            if not moov_span:
                return None
            mvhd_span = _scan_boxes(moov_span[0], moov_span[1], b"mvhd")
            if not mvhd_span:
                return None
            fp.seek(mvhd_span[0])
            ver_flags = fp.read(4)
            if len(ver_flags) < 4:
                return None
            version = ver_flags[0]
            if version == 0:
                raw_ts = struct.unpack(">I", fp.read(4))[0]
            elif version == 1:
                raw_ts = struct.unpack(">Q", fp.read(8))[0]
            else:
                return None
            # QuickTime epoch offset between 1904-01-01 and 1970-01-01 = 2082844800 seconds
            unix_ts = int(raw_ts) - 2082844800
            if 631152000 <= unix_ts <= int(time.time()) + 86400:
                return unix_ts
    except Exception:
        pass
    return None


def _extract_video_taken_at(abs_path: str) -> Optional[int]:
    """Extract original video creation timestamp from MP4 atom or ffprobe fallback."""
    ext = os.path.splitext(abs_path)[1].lower()
    if ext in (".mp4", ".m4v", ".mov", ".3gp", ".3g2"):
        ts = _extract_mp4_mvhd_creation_time(abs_path)
        if ts:
            return ts

    ffprobe_bin = shutil.which("ffprobe")
    if not ffprobe_bin:
        return None
    try:
        proc = subprocess.run(
            [
                ffprobe_bin,
                "-v", "quiet",
                "-print_format", "json",
                "-show_entries", "format_tags=creation_time:stream_tags=creation_time",
                abs_path,
            ],
            capture_output=True,
            text=True,
            timeout=2.0,
        )
        if proc.returncode == 0 and proc.stdout:
            meta = json.loads(proc.stdout)
            candidates: List[str] = []
            fmt_tags = (meta.get("format") or {}).get("tags") or {}
            if fmt_tags.get("creation_time"):
                candidates.append(str(fmt_tags["creation_time"]))
            for st in (meta.get("streams") or []):
                st_tags = (st or {}).get("tags") or {}
                if st_tags.get("creation_time"):
                    candidates.append(str(st_tags["creation_time"]))
            for raw_ct in candidates:
                clean_ct = raw_ct.strip().replace("Z", "+00:00")
                try:
                    dt = datetime.fromisoformat(clean_ct)
                    ts = int(dt.timestamp())
                    if 631152000 <= ts <= int(time.time()) + 86400:
                        return ts
                except Exception:
                    ts = _parse_exif_datetime_str(raw_ct)
                    if ts:
                        return ts
    except Exception:
        pass
    return None


def _extract_xmp_or_png_taken_at(abs_path: str) -> Optional[int]:
    """Scan bounded 64KB header for embedded XMP DateTimeOriginal/CreateDate/DateCreated."""
    try:
        with open(abs_path, "rb") as fp:
            head = fp.read(65536)
        for pat in (
            rb'exif:DateTimeOriginal=["\']([^"\']+)["\']',
            rb'xmp:CreateDate=["\']([^"\']+)["\']',
            rb'photoshop:DateCreated=["\']([^"\']+)["\']',
            rb'<exif:DateTimeOriginal>([^<]+)</exif:DateTimeOriginal>',
            rb'<xmp:CreateDate>([^<]+)</xmp:CreateDate>',
            rb'<photoshop:DateCreated>([^<]+)</photoshop:DateCreated>',
        ):
            m = re.search(pat, head)
            if m:
                raw_val = m.group(1).decode("utf-8", errors="ignore").strip()
                ts = _parse_exif_datetime_str(raw_val)
                if ts:
                    return ts
    except Exception:
        pass
    return None


def _extract_filename_timestamp(filename: str) -> Optional[int]:
    """Extract capture timestamp from common camera/WhatsApp/Pixel/Screenshot/epoch filenames."""
    base = os.path.splitext(os.path.basename(str(filename or "")))[0]
    if not base:
        return None
    now_upper = int(time.time()) + 86400
    min_ts = 946684800  # 2000-01-01 00:00:00 UTC

    # 1. Full datetime in filename: YYYYMMDD_HHMMSS or YYYY-MM-DD_HH-MM-SS (IMG_20240510_143022, PXL_, VID_, Screenshot_)
    m_dt = re.search(r"(?:^|[^0-9])(20\d{2}|199\d)[_-]?(0[1-9]|1[0-2])[_-]?(0[1-9]|[12]\d|3[01])[_T\-\s]+([01]\d|2[0-3])[:_\-]?([0-5]\d)[:_\-]?([0-5]\d)(?:[^0-9]|$)", base)
    if m_dt:
        try:
            dt = datetime(
                int(m_dt.group(1)), int(m_dt.group(2)), int(m_dt.group(3)),
                int(m_dt.group(4)), int(m_dt.group(5)), int(m_dt.group(6)),
            )
            ts = int(dt.timestamp())
            if min_ts <= ts <= now_upper:
                return ts
        except Exception:
            pass

    # 2. Date-only in filename: WhatsApp IMG-20240510-WA0001, VID-20240510-WA0002, or YYYY-MM-DD
    m_d = re.search(r"(?:^|[^0-9])(20\d{2}|199\d)[_-]?(0[1-9]|1[0-2])[_-]?(0[1-9]|[12]\d|3[01])(?:[^0-9]|$)", base)
    if m_d:
        try:
            dt = datetime(int(m_d.group(1)), int(m_d.group(2)), int(m_d.group(3)), 12, 0, 0)
            ts = int(dt.timestamp())
            if min_ts <= ts <= now_upper:
                return ts
        except Exception:
            pass

    # 3. Pure 10-digit or 13-digit Unix epoch filename
    m_ep = re.fullmatch(r"(?:IMG_|VID_|Screenshot_)?(\d{10}|\d{13})", base)
    if m_ep:
        raw_num = m_ep.group(1)
        ts = int(raw_num[:10])
        if min_ts <= ts <= now_upper:
            return ts

    return None


def _resolve_media_taken_at(abs_path: str, is_video: bool) -> Optional[int]:
    """Resolve original capture timestamp (EXIF/Video atom -> XMP -> Filename -> OS birthtime)."""
    ts = _extract_video_taken_at(abs_path) if is_video else _extract_image_taken_at(abs_path)
    if ts:
        return ts
    ts = _extract_xmp_or_png_taken_at(abs_path)
    if ts:
        return ts
    ts = _extract_filename_timestamp(abs_path)
    if ts:
        return ts
    try:
        st = os.stat(abs_path)
        birth = getattr(st, "st_birthtime", None)
        if birth is not None and 946684800 <= int(birth) < int(st.st_mtime):
            return int(birth)
    except Exception:
        pass
    return None


_OFFLINE_GEO_CITIES: Tuple[Tuple[str, float, float], ...] = (
    # South Sulawesi & West Sulawesi (comprehensive kabupaten, kota & key kecamatan)
    ("Makassar", -5.1477, 119.4327),
    ("Gowa", -5.2060, 119.4610),
    ("Malino", -5.2469, 119.8586),
    ("Pattallassang", -5.1885, 119.5665),
    ("Maros", -5.0067, 119.5742),
    ("Camba", -4.9620, 119.8390),
    ("Bantimurung", -5.0167, 119.6789),
    ("Takalar", -5.4244, 119.4422),
    ("Jeneponto", -5.6833, 119.7333),
    ("Bantaeng", -5.5467, 119.9478),
    ("Bulukumba", -5.5542, 120.1939),
    ("Tanjung Bira", -5.6131, 120.4494),
    ("Selayar", -6.1189, 120.4606),
    ("Sinjai", -5.1244, 120.2533),
    ("Watampone", -4.5389, 120.3292),
    ("Kajuara", -4.9380, 120.2890),
    ("Soppeng", -4.3514, 119.8878),
    ("Sengkang", -4.1292, 120.0297),
    ("Gilireng", -3.8280, 120.1250),
    ("Keera", -3.7320, 120.2450),
    ("Siwa", -3.6880, 120.4080),
    ("Tanru Tedong", -3.8600, 119.9680),
    ("Pangkep", -4.8364, 119.5508),
    ("Barru", -4.4075, 119.6194),
    ("Parepare", -4.0135, 119.6255),
    ("Pinrang", -3.7889, 119.6500),
    ("Sidrap", -3.9278, 119.7964),
    ("Rappang", -3.8390, 119.8210),
    ("Enrekang", -3.5625, 119.7764),
    ("Tana Toraja", -3.0956, 119.8536),
    ("Toraja Utara", -2.9711, 119.9039),
    ("Belopa", -3.3850, 120.3670),
    ("Larompong", -3.6210, 120.3690),
    ("Suli", -3.5190, 120.3760),
    ("Palopo", -2.9945, 120.1969),
    ("Masamba", -2.5536, 120.3211),
    ("Malili", -2.6331, 121.0956),
    ("Soroako", -2.5236, 121.3514),
    ("Mamuju", -2.6778, 118.8872),
    ("Majene", -3.5419, 118.9708),
    ("Polewali Mandar", -3.4314, 119.3436),
    ("Mamasa", -2.9367, 119.3636),
    ("Pasangkayu", -1.1680, 119.3670),
    # Sulawesi (other provinces)
    ("Manado", 1.4748, 124.8421),
    ("Tomohon", 1.3256, 124.8400),
    ("Bitung", 1.4404, 125.1217),
    ("Tondano", 1.3040, 124.9110),
    ("Kotamobagu", 0.7333, 124.3167),
    ("Gorontalo", 0.5435, 123.0568),
    ("Marisa", 0.4530, 121.9500),
    ("Palu", -0.9003, 119.8779),
    ("Parigi", -0.8180, 120.1740),
    ("Poso", -1.3958, 120.7525),
    ("Morowali", -2.4180, 121.8420),
    ("Luwuk", -0.9467, 122.7875),
    ("Tolitoli", 1.0380, 120.8180),
    ("Buol", 1.1580, 121.4460),
    ("Kendari", -3.9985, 122.5129),
    ("Kolaka", -4.0606, 121.5944),
    ("Raha", -4.8350, 122.7190),
    ("Baubau", -5.4633, 122.6050),
    ("Wakatobi", -5.3133, 123.5917),
    # Java, Madura & Banten
    ("Jakarta", -6.2088, 106.8456),
    ("Bogor", -6.5971, 106.8060),
    ("Puncak", -6.7022, 106.9939),
    ("Depok", -6.4025, 106.7942),
    ("Tangerang", -6.1783, 106.6319),
    ("Tangerang Selatan", -6.2886, 106.7179),
    ("Bekasi", -6.2383, 106.9756),
    ("Cikarang", -6.2610, 107.1520),
    ("Serang", -6.1104, 106.1640),
    ("Cilegon", -6.0023, 106.0111),
    ("Pandeglang", -6.3080, 106.1070),
    ("Karawang", -6.3227, 107.3376),
    ("Subang", -6.5710, 107.7580),
    ("Purwakarta", -6.5569, 107.4439),
    ("Sukabumi", -6.9277, 106.9300),
    ("Cianjur", -6.8200, 107.1420),
    ("Bandung", -6.9175, 107.6191),
    ("Lembang", -6.8117, 107.6178),
    ("Garut", -7.2279, 107.9087),
    ("Tasikmalaya", -7.3274, 108.2207),
    ("Pangandaran", -7.6860, 108.6500),
    ("Cirebon", -6.7320, 108.5523),
    ("Indramayu", -6.3270, 108.3200),
    ("Tegal", -6.8797, 109.1256),
    ("Purwokerto", -7.4243, 109.2302),
    ("Cilacap", -7.7270, 109.0080),
    ("Pekalongan", -6.8898, 109.6746),
    ("Dieng", -7.2060, 109.9080),
    ("Semarang", -6.9667, 110.4167),
    ("Salatiga", -7.3310, 110.5080),
    ("Kudus", -6.8048, 110.8405),
    ("Jepara", -6.5940, 110.6680),
    ("Magelang", -7.4797, 110.2177),
    ("Yogyakarta", -7.7956, 110.3695),
    ("Sleman", -7.7160, 110.3550),
    ("Bantul", -7.8890, 110.3280),
    ("Solo", -7.5755, 110.8243),
    ("Karanganyar", -7.5960, 110.9500),
    ("Pacitan", -8.1940, 111.1060),
    ("Madiun", -7.6298, 111.5239),
    ("Bojonegoro", -7.1500, 111.8810),
    ("Tuban", -6.8970, 112.0640),
    ("Kediri", -7.8480, 112.0178),
    ("Blitar", -8.0950, 112.1600),
    ("Gresik", -7.1560, 112.6550),
    ("Surabaya", -7.2575, 112.7521),
    ("Sidoarjo", -7.4470, 112.7180),
    ("Mojokerto", -7.4720, 112.4340),
    ("Pasuruan", -7.6450, 112.9070),
    ("Malang", -7.9666, 112.6326),
    ("Batu", -7.8712, 112.5284),
    ("Bromo", -7.9425, 112.9530),
    ("Probolinggo", -7.7540, 113.2150),
    ("Lumajang", -8.1330, 113.2240),
    ("Jember", -8.1724, 113.6995),
    ("Banyuwangi", -8.2192, 114.3691),
    ("Pamekasan", -7.1560, 113.4740),
    ("Sumenep", -7.0150, 113.8600),
    # Bali & Nusa Tenggara
    ("Denpasar", -8.6705, 115.2126),
    ("Kuta", -8.7180, 115.1686),
    ("Canggu", -8.6478, 115.1385),
    ("Ubud", -8.5069, 115.2625),
    ("Kintamani", -8.2430, 115.3520),
    ("Karangasem", -8.4480, 115.6120),
    ("Nusa Penida", -8.7278, 115.5444),
    ("Singaraja", -8.1120, 115.0882),
    ("Negara", -8.3560, 114.6300),
    ("Mataram", -8.5833, 116.1167),
    ("Senggigi", -8.4930, 116.0460),
    ("Gili Trawangan", -8.3490, 116.0380),
    ("Lombok", -8.6500, 116.3249),
    ("Kuta Mandalika", -8.8936, 116.2836),
    ("Sumbawa Besar", -8.4931, 117.4203),
    ("Dompu", -8.5360, 118.4630),
    ("Bima", -8.4606, 118.7267),
    ("Labuan Bajo", -8.4964, 119.8877),
    ("Ruteng", -8.6130, 120.4640),
    ("Bajawa", -8.7860, 120.9710),
    ("Ende", -8.8432, 121.6623),
    ("Maumere", -8.6200, 122.2120),
    ("Larantuka", -8.3420, 122.9820),
    ("Waingapu", -9.6560, 120.2640),
    ("Soe", -9.8630, 124.2810),
    ("Atambua", -9.1060, 124.8920),
    ("Kupang", -10.1772, 123.6070),
    # Sumatra
    ("Banda Aceh", 5.5483, 95.3238),
    ("Sabang", 5.8942, 95.3214),
    ("Lhokseumawe", 5.1800, 97.1500),
    ("Langsa", 4.4680, 97.9680),
    ("Medan", 3.5952, 98.6722),
    ("Binjai", 3.6000, 98.4850),
    ("Berastagi", 3.1940, 98.5090),
    ("Pematangsiantar", 2.9595, 99.0687),
    ("Danau Toba", 2.6845, 98.8594),
    ("Sibolga", 1.7427, 98.7792),
    ("Padangsidimpuan", 1.3760, 99.2710),
    ("Dumai", 1.6670, 101.4450),
    ("Pekanbaru", 0.5071, 101.4478),
    ("Tanjung Balai Karimun", 1.0000, 103.4330),
    ("Batam", 1.0456, 104.0305),
    ("Bintan", 1.1350, 104.4550),
    ("Tanjungpinang", 0.9167, 104.4500),
    ("Payakumbuh", -0.2200, 100.6310),
    ("Bukittinggi", -0.3056, 100.3692),
    ("Padang", -0.9471, 100.4172),
    ("Solok", -0.7990, 100.6540),
    ("Sungai Penuh", -2.0630, 101.3910),
    ("Jambi", -1.6101, 103.6131),
    ("Muara Bungo", -1.4910, 102.1170),
    ("Lubuklinggau", -3.2960, 102.8610),
    ("Pagar Alam", -4.0200, 103.2490),
    ("Lahat", -3.7970, 103.5410),
    ("Palembang", -2.9761, 104.7754),
    ("Prabumulih", -3.4330, 104.2300),
    ("Belitung", -2.7420, 107.6370),
    ("Pangkalpinang", -2.1316, 106.1169),
    ("Bengkulu", -3.7928, 102.2608),
    ("Metro", -5.1130, 105.3060),
    ("Bandar Lampung", -5.4292, 105.2610),
    # Kalimantan
    ("Pontianak", -0.0263, 109.3425),
    ("Singkawang", 0.9061, 108.9858),
    ("Sambas", 1.3620, 109.3050),
    ("Sintang", 0.0680, 111.4980),
    ("Ketapang", -1.8520, 109.9740),
    ("Pangkalan Bun", -2.6830, 111.6250),
    ("Sampit", -2.5360, 112.9500),
    ("Palangkaraya", -2.2136, 113.9108),
    ("Banjarmasin", -3.3194, 114.5908),
    ("Banjarbaru", -3.4408, 114.8325),
    ("Martapura", -3.4100, 114.8470),
    ("Kotabaru", -3.2400, 116.2240),
    ("IKN Nusantara", -0.9619, 116.7094),
    ("Balikpapan", -1.2379, 116.8529),
    ("Samarinda", -0.5022, 117.1536),
    ("Tenggarong", -0.4150, 116.9890),
    ("Bontang", 0.1320, 117.4850),
    ("Sangatta", 0.5030, 117.5320),
    ("Berau", 2.1500, 117.4833),
    ("Tanjung Selor", 2.8380, 117.3650),
    ("Tarakan", 3.3000, 117.6333),
    ("Nunukan", 4.1360, 117.6510),
    # Maluku & Papua
    ("Ternate", 0.7893, 127.3878),
    ("Tidore", 0.6840, 127.4320),
    ("Tobelo", 1.7280, 128.0080),
    ("Ambon", -3.6954, 128.1814),
    ("Tual", -5.6300, 132.7500),
    ("Sorong", -0.8762, 131.2558),
    ("Raja Ampat", -0.4533, 130.8206),
    ("Manokwari", -0.8615, 134.0620),
    ("Fakfak", -2.9260, 132.2960),
    ("Biak", -1.1760, 136.0820),
    ("Nabire", -3.3640, 135.4970),
    ("Timika", -4.5467, 136.8878),
    ("Wamena", -4.0980, 138.9480),
    ("Jayapura", -2.5916, 140.6690),
    ("Merauke", -8.4932, 140.4018),
    # Regional & International
    ("Singapore", 1.3521, 103.8198),
    ("Kuala Lumpur", 3.1390, 101.6869),
    ("Johor Bahru", 1.4927, 103.7414),
    ("Malacca", 2.1896, 102.2501),
    ("Penang", 5.4141, 100.3288),
    ("Kota Kinabalu", 5.9804, 116.0735),
    ("Kuching", 1.5533, 110.3592),
    ("Bandar Seri Begawan", 4.9031, 114.9398),
    ("Bangkok", 13.7563, 100.5018),
    ("Chiang Mai", 18.7883, 98.9853),
    ("Phuket", 7.8804, 98.3923),
    ("Ho Chi Minh City", 10.8231, 106.6297),
    ("Hanoi", 21.0278, 105.8342),
    ("Manila", 14.5995, 120.9842),
    ("Dili", -8.5569, 125.5603),
    ("Hong Kong", 22.3193, 114.1694),
    ("Macau", 22.1987, 113.5439),
    ("Taipei", 25.0330, 121.5654),
    ("Tokyo", 35.6762, 139.6503),
    ("Osaka", 34.6937, 135.5023),
    ("Kyoto", 35.0116, 135.7681),
    ("Sapporo", 43.0618, 141.3545),
    ("Seoul", 37.5665, 126.9780),
    ("Busan", 35.1796, 129.0756),
    ("Beijing", 39.9042, 116.4074),
    ("Shanghai", 31.2304, 121.4737),
    ("Guangzhou", 23.1291, 113.2644),
    ("Dubai", 25.2048, 55.2708),
    ("Abu Dhabi", 24.4539, 54.3773),
    ("Doha", 25.2854, 51.5310),
    ("Riyadh", 24.7136, 46.6753),
    ("Jeddah", 21.4858, 39.1925),
    ("Makkah", 21.3891, 39.8579),
    ("Madinah", 24.5247, 39.5692),
    ("Istanbul", 41.0082, 28.9784),
    ("Cairo", 30.0444, 31.2357),
    ("London", 51.5074, -0.1278),
    ("Paris", 48.8566, 2.3522),
    ("Amsterdam", 52.3676, 4.9041),
    ("Berlin", 52.5200, 13.4050),
    ("Munich", 48.1351, 11.5820),
    ("Zurich", 47.3769, 8.5417),
    ("Rome", 41.9028, 12.4964),
    ("Madrid", 40.4168, -3.7038),
    ("Barcelona", 41.3874, 2.1686),
    ("Perth", -31.9505, 115.8605),
    ("Sydney", -33.8688, 151.2093),
    ("Melbourne", -37.8136, 144.9631),
    ("New York", 40.7128, -74.0060),
    ("San Francisco", 37.7749, -122.4194),
    ("Los Angeles", 34.0522, -118.2437),
)


_GEO_CACHE_LOCK = threading.Lock()
_GEO_REVERSE_CACHE: Optional[Dict[str, str]] = None


def _load_geo_reverse_cache() -> Dict[str, str]:
    global _GEO_REVERSE_CACHE
    if _GEO_REVERSE_CACHE is not None:
        return _GEO_REVERSE_CACHE
    cache_path = os.path.join(DATA_DIR, "geo_reverse_cache.json") if DATA_DIR else ""
    loaded: Dict[str, str] = {}
    if cache_path and os.path.isfile(cache_path):
        try:
            with open(cache_path, "r", encoding="utf-8") as fp:
                raw = json.load(fp)
            if isinstance(raw, dict):
                for k, v in raw.items():
                    if isinstance(k, str) and isinstance(v, str) and v and not v.startswith("Area "):
                        loaded[k] = v
        except Exception:
            loaded = {}
    _GEO_REVERSE_CACHE = loaded
    return _GEO_REVERSE_CACHE


def _save_geo_reverse_entry(grid_key: str, city_name: str) -> None:
    if not city_name or city_name.startswith("Area ") or not DATA_DIR:
        return
    with _GEO_CACHE_LOCK:
        cache = _load_geo_reverse_cache()
        if cache.get(grid_key) == city_name:
            return
        if len(cache) > 50000:
            cache.clear()
        cache[grid_key] = city_name
        cache_path = os.path.join(DATA_DIR, "geo_reverse_cache.json")
        tmp_path = f"{cache_path}.tmp"
        try:
            os.makedirs(DATA_DIR, exist_ok=True)
            with open(tmp_path, "w", encoding="utf-8") as fp:
                json.dump(cache, fp, ensure_ascii=False)
            os.replace(tmp_path, cache_path)
        except Exception:
            pass


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    import math
    r = 6371.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * (math.sin(dl / 2.0) ** 2)
    return 2.0 * r * math.asin(min(1.0, math.sqrt(a)))


def _reverse_geocode_offline(lat: Optional[float], lon: Optional[float]) -> Optional[str]:
    """Resolve GPS lat/lon to an accurate city/regency name offline (never returning raw coordinates)."""
    if lat is None or lon is None:
        return None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None
    if abs(lat) < 0.0001 and abs(lon) < 0.0001:
        return None

    grid_key = f"{lat:.2f},{lon:.2f}"
    with _GEO_CACHE_LOCK:
        cached = _load_geo_reverse_cache().get(grid_key)
    if cached and not cached.startswith("Area "):
        return cached

    best_name: Optional[str] = None
    best_dist = 999999.0
    for name, c_lat, c_lon in _OFFLINE_GEO_CITIES:
        dist = _haversine_km(lat, lon, c_lat, c_lon)
        if dist < best_dist:
            best_dist = dist
            best_name = name
    if best_name and best_dist <= 85.0:
        _save_geo_reverse_entry(grid_key, best_name)
        return best_name
    return None


def _dms_to_decimal(dms: Any, ref: Any) -> Optional[float]:
    try:
        vals = []
        for item in dms:
            if hasattr(item, "numerator") and hasattr(item, "denominator"):
                vals.append(float(item.numerator) / float(item.denominator or 1))
            elif isinstance(item, (tuple, list)) and len(item) == 2:
                vals.append(float(item[0]) / float(item[1] or 1))
            else:
                vals.append(float(item))
        if len(vals) < 3:
            return None
        dec = vals[0] + vals[1] / 60.0 + vals[2] / 3600.0
        ref_str = str(ref or "").strip().upper()
        if ref_str in ("S", "W"):
            dec = -abs(dec)
        elif ref_str in ("N", "E"):
            dec = abs(dec)
        return round(dec, 6)
    except Exception:
        return None


def _extract_jpeg_gps_pure(abs_path: str) -> Tuple[Optional[float], Optional[float]]:
    """Pure-Python JPEG APP1 EXIF GPS IFD (0x8825) extractor."""
    try:
        with open(abs_path, "rb") as fp:
            head = fp.read(65536)
        if not head.startswith(b"\xff\xd8"):
            return (None, None)
        pos = 2
        n = len(head)
        while pos + 4 <= n:
            if head[pos] != 0xFF:
                break
            marker = head[pos + 1]
            if marker in (0xD8, 0xD9, 0xDA):
                break
            seg_len = struct.unpack(">H", head[pos + 2: pos + 4])[0]
            seg_start = pos + 4
            seg_end = seg_start + max(0, seg_len - 2)
            if marker == 0xE1 and head[seg_start: seg_start + 6] == b"Exif\x00\x00":
                tiff = head[seg_start + 6: seg_end]
                if len(tiff) < 8:
                    return (None, None)
                endian = "<" if tiff[:2] == b"II" else (">" if tiff[:2] == b"MM" else "")
                if not endian:
                    return (None, None)
                ifd0_off = struct.unpack(endian + "I", tiff[4:8])[0]

                def _read_gps_ifd(off: int) -> Dict[int, Any]:
                    tags: Dict[int, Any] = {}
                    if off + 2 > len(tiff):
                        return tags
                    cnt = struct.unpack(endian + "H", tiff[off: off + 2])[0]
                    for i in range(cnt):
                        ent_off = off + 2 + i * 12
                        if ent_off + 12 > len(tiff):
                            break
                        tag_id, typ, count = struct.unpack(endian + "HHI", tiff[ent_off: ent_off + 8])
                        val_bytes = tiff[ent_off + 8: ent_off + 12]
                        if typ == 2 and count <= 4:
                            tags[tag_id] = val_bytes[:count].decode("ascii", errors="ignore").strip("\x00")
                        elif typ == 4 and count == 1:
                            tags[tag_id] = struct.unpack(endian + "I", val_bytes)[0]
                        elif typ == 5 and count == 3:
                            rat_off = struct.unpack(endian + "I", val_bytes)[0]
                            if rat_off + 24 <= len(tiff):
                                rats = []
                                for j in range(3):
                                    num, den = struct.unpack(endian + "II", tiff[rat_off + j * 8: rat_off + j * 8 + 8])
                                    rats.append((num, den))
                                tags[tag_id] = rats
                    return tags

                ifd0 = _read_gps_ifd(ifd0_off)
                if 0x8825 not in ifd0:
                    return (None, None)
                gps_ifd = _read_gps_ifd(int(ifd0[0x8825]))
                lat = _dms_to_decimal(gps_ifd.get(2), gps_ifd.get(1))
                lon = _dms_to_decimal(gps_ifd.get(4), gps_ifd.get(3))
                if lat is not None and lon is not None and (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0) and not (abs(lat) < 0.0001 and abs(lon) < 0.0001):
                    return (lat, lon)
                return (None, None)
            pos = seg_start + max(0, seg_len - 2)
    except Exception:
        pass
    return (None, None)


def _extract_image_gps(abs_path: str) -> Tuple[Optional[float], Optional[float]]:
    """Extract GPS latitude/longitude from image EXIF metadata."""
    try:
        from PIL import Image
        try:
            import pillow_heif  # type: ignore
            pillow_heif.register_heif_opener()
        except Exception:
            pass
        with Image.open(abs_path) as im:
            exif = im.getexif()
            if exif:
                try:
                    gps_ifd = exif.get_ifd(0x8825)
                    if gps_ifd:
                        lat = _dms_to_decimal(gps_ifd.get(2), gps_ifd.get(1))
                        lon = _dms_to_decimal(gps_ifd.get(4), gps_ifd.get(3))
                        if lat is not None and lon is not None and (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0) and not (abs(lat) < 0.0001 and abs(lon) < 0.0001):
                            return (lat, lon)
                except Exception:
                    pass
    except Exception:
        pass
    return _extract_jpeg_gps_pure(abs_path)


def _parse_iso6709_coords(raw: Any) -> Tuple[Optional[float], Optional[float]]:
    """Parse ISO 6709 coordinate string such as '+37.7749-122.4194/' into (lat, lon)."""
    text = str(raw or "").strip()
    m = re.search(r"([+-]\d{1,3}(?:\.\d+)?)([+-]\d{1,3}(?:\.\d+)?)", text)
    if not m:
        return (None, None)
    try:
        lat = round(float(m.group(1)), 6)
        lon = round(float(m.group(2)), 6)
        if (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0) and not (abs(lat) < 0.0001 and abs(lon) < 0.0001):
            return (lat, lon)
    except Exception:
        pass
    return (None, None)


def _extract_video_gps(abs_path: str) -> Tuple[Optional[float], Optional[float]]:
    """Extract ISO 6709 GPS coordinates from MP4/MOV moov atom or ffprobe fallback."""
    ext = os.path.splitext(abs_path)[1].lower()
    if ext in (".mp4", ".m4v", ".mov", ".3gp", ".3g2"):
        try:
            file_size = os.path.getsize(abs_path)
            with open(abs_path, "rb") as fp:
                pos = 0
                while pos + 8 <= file_size:
                    fp.seek(pos)
                    hdr = fp.read(8)
                    if len(hdr) < 8:
                        break
                    box_size, box_type = struct.unpack(">I4s", hdr)
                    hdr_len = 8
                    if box_size == 1:
                        ext_hdr = fp.read(8)
                        if len(ext_hdr) < 8:
                            break
                        box_size = struct.unpack(">Q", ext_hdr)[0]
                        hdr_len = 16
                    elif box_size == 0:
                        box_size = file_size - pos
                    if box_size < hdr_len:
                        break
                    if box_type == b"moov":
                        moov_data = fp.read(min(262144, max(0, box_size - hdr_len)))
                        m = re.search(rb"([+-]\d{1,2}\.\d{3,}[+-]\d{1,3}\.\d{3,})", moov_data)
                        if m:
                            coords = _parse_iso6709_coords(m.group(1).decode("ascii", errors="ignore"))
                            if coords[0] is not None:
                                return coords
                        break
                    pos += box_size
        except Exception:
            pass

    ffprobe_bin = shutil.which("ffprobe")
    if ffprobe_bin:
        try:
            proc = subprocess.run(
                [
                    ffprobe_bin, "-v", "quiet", "-print_format", "json",
                    "-show_entries", "format_tags=location,com.apple.quicktime.location.ISO6709",
                    abs_path,
                ],
                capture_output=True, text=True, timeout=2.0,
            )
            if proc.returncode == 0 and proc.stdout:
                tags = ((json.loads(proc.stdout) or {}).get("format") or {}).get("tags") or {}
                for k in ("com.apple.quicktime.location.ISO6709", "location"):
                    if tags.get(k):
                        coords = _parse_iso6709_coords(tags[k])
                        if coords[0] is not None:
                            return coords
        except Exception:
            pass
    return (None, None)


def _resolve_media_location(abs_path: str, is_video: bool) -> Tuple[Optional[float], Optional[float], Optional[str]]:
    """Resolve (lat, lon, offline_location_name) for photo/video files."""
    lat, lon = _extract_video_gps(abs_path) if is_video else _extract_image_gps(abs_path)
    if lat is not None and lon is not None:
        return (lat, lon, _reverse_geocode_offline(lat, lon))
    return (None, None, None)


def _is_search_target_forbidden(
    rel_path: str,
    eff_user: Optional[str],
    allowed_list: Optional[List[str]],
    is_admin: bool,
) -> bool:
    """Strictly enforce partition/user isolation and exclude internal hidden folders from search."""
    clean_rel = str(rel_path or "").strip().replace("\\", "/").strip("/")
    parts = [p for p in clean_rel.split("/") if p and p != "."]
    if any(p.startswith(".") for p in parts):
        return True
    if is_forbidden_for_user(clean_rel, eff_user, allowed_list, is_admin=is_admin):
        return True
    if is_admin and allowed_list and parts:
        root_norm = parts[0].lower().replace(" ", "_")
        allowed_norms = {
            str(a).lower().replace("/media/", "").replace("/data/", "").strip("/").replace(" ", "_").split("/")[0]
            for a in allowed_list
            if str(a).strip()
        }
        if root_norm == "pc_backups" and "pc_backups" not in allowed_norms:
            return True
    return False


def _authorized_search_roots(
    storage_root: str,
    eff_user: str,
    allowed_list: Optional[List[str]],
    is_admin: bool,
    user_rec: Optional[Dict[str, Any]],
    db_path: str,
    scope_path: Optional[str] = None,
) -> List[Tuple[str, str]]:
    """Return authorized (canonical_rel, abs_path) roots for search/gallery traversal."""
    clean_scope = str(scope_path or "").strip().replace("\\", "/").strip("/")
    if clean_scope:
        canon, abs_p = _resolve_storage_or_400(storage_root, clean_scope)
        perm = resolve_effective_path_permission(canon, user_rec, allowed_list, is_admin, db_path=db_path)
        if perm["level"] == "none":
            raise HTTPException(status_code=403, detail="Tidak diizinkan mengakses jalur tersebut.")
        if not os.path.isdir(abs_p):
            return []
        return [(canon, abs_p)]

    roots: List[Tuple[str, str]] = []
    storage_real = os.path.realpath(storage_root)
    if os.path.isdir(storage_real):
        try:
            for entry in os.scandir(storage_real):
                if not entry.is_dir() or entry.name.startswith("."):
                    continue
                try:
                    cand_rel, cand_abs = resolve_safe_storage_target(storage_real, entry.name)
                except ValueError:
                    continue
                if not cand_rel:
                    continue
                if not _is_search_target_forbidden(cand_rel, eff_user, allowed_list, is_admin=is_admin):
                    roots.append((cand_rel, cand_abs))
        except OSError:
            pass
    return roots


@router.get("/search")
def search_storage_items(
    q: str = Query(default=""),
    path: Optional[str] = Query(default=""),
    limit: int = Query(default=60, ge=1, le=200),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Mencari berkas dan folder secara rekursif di ruang penyimpanan yang diotorisasi."""
    needle = str(q or "").strip().lower()
    if not needle:
        return {"query": "", "items": [], "total": 0, "truncated": False}

    storage_root = _storage_dir()
    storage_real = os.path.realpath(storage_root)
    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(current_user, None, None)
    user_rec = _resolve_caller_user_record(current_user, eff_user)
    db_path = _db_path()

    clean_scope = str(path or "").strip().replace("\\", "/").strip("/")
    scope_is_share = False
    if clean_scope:
        canon_scope, _ = _resolve_storage_or_400(storage_root, clean_scope)
        scope_perm = resolve_effective_path_permission(canon_scope, user_rec, allowed_list, is_admin, db_path=db_path)
        scope_is_share = scope_perm.get("via") == "internal_share"

    roots = _authorized_search_roots(
        storage_root, eff_user, allowed_list, is_admin, user_rec, db_path, scope_path=path
    )

    matches: List[Dict[str, Any]] = []
    seen_rels = set()
    deadline = time.monotonic() + 3.0
    truncated = False
    scanned = 0
    max_scanned = 6000

    for root_rel, root_abs in roots:
        if time.monotonic() > deadline or len(matches) >= limit or scanned >= max_scanned:
            truncated = True
            break
        queue_dirs: List[Tuple[str, str, int]] = [(root_rel, root_abs, 0)]
        while queue_dirs:
            if time.monotonic() > deadline or len(matches) >= limit or scanned >= max_scanned:
                truncated = True
                break
            cur_rel, cur_abs, depth = queue_dirs.pop(0)
            if depth > 6:
                continue
            try:
                entries = _scandir_bounded(cur_abs, include_stat=True, timeout_sec=2.0)
            except Exception:
                continue
            for entry in entries:
                scanned += 1
                name = entry["name"]
                if name.startswith(".") or name.endswith(".part"):
                    continue
                sub_rel = f"{cur_rel}/{name}" if cur_rel else name
                if sub_rel in seen_rels:
                    continue
                try:
                    safe_rel, safe_abs = resolve_safe_storage_target(storage_real, sub_rel)
                except ValueError:
                    continue
                if any(seg.startswith(".") for seg in safe_rel.split("/")):
                    continue
                if _is_search_target_forbidden(safe_rel, eff_user, allowed_list, is_admin=is_admin):
                    if not (scope_is_share and (safe_rel == root_rel or safe_rel.startswith(root_rel + "/"))):
                        continue
                is_dir = bool(entry["is_dir"])
                if is_dir and depth < 6:
                    queue_dirs.append((safe_rel, safe_abs, depth + 1))
                if needle in name.lower():
                    seen_rels.add(safe_rel)
                    ext = "" if is_dir else os.path.splitext(name)[1].lower()
                    mime_type = "inode/directory" if is_dir else _guess_media_mime(name)
                    parent_rel = os.path.dirname(safe_rel).replace("\\", "/")
                    matches.append({
                        "name": name,
                        "relative_path": safe_rel,
                        "parent_path": parent_rel,
                        "is_dir": is_dir,
                        "size": 0 if is_dir else int(entry["size"]),
                        "mtime": int(entry["mtime"]),
                        "extension": ext,
                        "mime_type": mime_type,
                    })
                    if len(matches) >= limit:
                        truncated = True
                        break

    matches.sort(key=lambda x: (not x["is_dir"], x["name"].lower()))
    return {
        "query": q,
        "items": matches,
        "total": len(matches),
        "truncated": truncated,
    }


def _load_gallery_folders_pref(user_id: Optional[int], db_path: str) -> List[str]:
    if user_id is None:
        return []
    raw = get_user_preference(int(user_id), "gallery_folders", default="[]", db_path=db_path)
    try:
        parsed = json.loads(raw) if raw else []
        if isinstance(parsed, list):
            return [str(p).strip().replace("\\", "/").strip("/") for p in parsed if str(p).strip()]
    except Exception:
        pass
    return []


@router.get("/gallery/config")
def get_gallery_config(current_user: Dict[str, Any] = Depends(get_current_user)):
    """Mengambil daftar folder sumber Gallery yang dipilih oleh akun pengguna."""
    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(current_user, None, None)
    db_path = _db_path()
    user_rec = _resolve_caller_user_record(current_user, eff_user, db_path=db_path)
    uid = user_rec.get("id") if user_rec else None
    storage_root = _storage_dir()

    raw_folders = _load_gallery_folders_pref(uid, db_path)
    valid_folders: List[str] = []
    for f in raw_folders:
        try:
            canon_rel, target_abs = resolve_safe_storage_target(storage_root, f)
        except ValueError:
            continue
        if not canon_rel or not os.path.isdir(target_abs):
            continue
        perm = resolve_effective_path_permission(canon_rel, user_rec, allowed_list, is_admin, db_path=db_path)
        if perm["level"] != "none" and canon_rel not in valid_folders:
            valid_folders.append(canon_rel)

    return {
        "configured": len(valid_folders) > 0,
        "folders": valid_folders,
    }


@router.put("/gallery/config")
def save_gallery_config(
    req: GalleryConfigRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Menyimpan daftar folder sumber Gallery milik pengguna setelah validasi ACL."""
    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(current_user, None, None)
    db_path = _db_path()
    user_rec = _resolve_caller_user_record(current_user, eff_user, db_path=db_path)
    uid = user_rec.get("id") if user_rec else None
    if uid is None:
        raise HTTPException(status_code=401, detail="Akun pengguna tidak ditemukan.")

    storage_root = _storage_dir()
    cleaned: List[str] = []
    for raw_p in (getattr(req, "folders", None) or []):
        try:
            canon_rel, target_abs = resolve_safe_storage_target(storage_root, str(raw_p))
        except ValueError:
            continue
        if not canon_rel or not os.path.isdir(target_abs):
            continue
        perm = resolve_effective_path_permission(canon_rel, user_rec, allowed_list, is_admin, db_path=db_path)
        if perm["level"] == "none":
            raise HTTPException(status_code=403, detail=f"Tidak memiliki izin akses ke folder '{canon_rel}'.")
        if canon_rel not in cleaned:
            cleaned.append(canon_rel)

    set_user_preference(int(uid), "gallery_folders", json.dumps(cleaned), db_path=db_path)
    invalidate_gallery_scan_cache()
    if cleaned and not ("unittest" in sys.modules or "pytest" in sys.modules):
        threading.Thread(
            target=_queue_folders_prewarm,
            args=(storage_root, list(cleaned)),
            kwargs={"max_files": 4000, "sizes": (256, 1920)},
            name="gallery-prewarm-scan",
            daemon=True,
        ).start()
    return {
        "configured": len(cleaned) > 0,
        "folders": cleaned,
    }


def _get_valid_gallery_folders(
    storage_root: str,
    user_rec: Optional[Dict[str, Any]],
    allowed_list: List[str],
    is_admin: bool,
    db_path: str,
) -> List[str]:
    uid = user_rec.get("id") if user_rec else None
    configured_folders = _load_gallery_folders_pref(uid, db_path)
    valid_folders: List[str] = []
    for f in configured_folders:
        try:
            canon_rel, target_abs = resolve_safe_storage_target(storage_root, f)
        except ValueError:
            continue
        if not canon_rel or not os.path.isdir(target_abs):
            continue
        perm = resolve_effective_path_permission(canon_rel, user_rec, allowed_list, is_admin, db_path=db_path)
        if perm["level"] != "none" and canon_rel not in valid_folders:
            valid_folders.append(canon_rel)
    return valid_folders


def _collect_sorted_gallery_items(
    storage_root: str,
    db_path: str,
    user_rec: Optional[Dict[str, Any]],
    allowed_list: List[str],
    is_admin: bool,
    folder: Optional[str] = "",
    media_type: str = "all",
    date_from: Optional[str] = "",
    date_to: Optional[str] = "",
    q: Optional[str] = "",
    sort: str = "newest",
    favorite_only: bool = False,
    location: Optional[str] = "",
    exact_folder: bool = False,
    bypass_cache: bool = False,
) -> Tuple[List[str], List[Dict[str, Any]]]:
    """Mengumpulkan seluruh item media Gallery terfilter dan terurut sesuai ACL pengguna."""
    valid_folders = _get_valid_gallery_folders(storage_root, user_rec, allowed_list, is_admin, db_path)
    if not valid_folders:
        return [], []

    uid = user_rec.get("id") if user_rec else None
    fav_paths = get_user_favorite_paths(uid, db_path=db_path)

    filter_folder = str(folder or "").strip().replace("\\", "/").strip("/")
    if filter_folder:
        if filter_folder in valid_folders:
            scan_folders = [filter_folder]
        elif any(filter_folder.startswith(vf + "/") for vf in valid_folders):
            scan_folders = [filter_folder]
        else:
            scan_folders = []
    else:
        scan_folders = list(valid_folders)
    norm_type = str(media_type or "all").strip().lower()
    needle = str(q or "").strip().lower()

    ts_from: Optional[int] = None
    ts_to: Optional[int] = None
    if date_from and str(date_from).strip():
        try:
            dt_from = datetime.strptime(str(date_from).strip()[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
            ts_from = int(dt_from.timestamp())
        except ValueError:
            pass
    if date_to and str(date_to).strip():
        try:
            dt_to = datetime.strptime(str(date_to).strip()[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
            ts_to = int(dt_to.timestamp()) + 86399
        except ValueError:
            pass

    if bypass_cache:
        invalidate_scandir_cache()
        invalidate_gallery_scan_cache()

    scan_key = (os.path.realpath(storage_root), *scan_folders)
    is_test_env = "unittest" in sys.modules or "pytest" in sys.modules
    raw_candidates: Optional[List[Dict[str, Any]]] = None
    if not is_test_env and not bypass_cache:
        now_mono = time.monotonic()
        with _GALLERY_SCAN_CACHE_LOCK:
            cached_scan = _GALLERY_SCAN_CACHE.get(scan_key)
            if cached_scan and (now_mono - cached_scan[1]) < 15.0:
                raw_candidates = [dict(row) for row in cached_scan[0]]

    if raw_candidates is None:
        raw_candidates = []
        seen_paths = set()
        deadline = time.monotonic() + 4.0
        max_scan = 8000
        scanned = 0

        for root_folder in scan_folders:
            try:
                root_rel, root_abs = resolve_safe_storage_target(storage_root, root_folder)
            except ValueError:
                continue
            if not os.path.isdir(root_abs):
                continue
            queue_dirs: List[Tuple[str, str, int]] = [(root_rel, root_abs, 0)]
            while queue_dirs and time.monotonic() < deadline and scanned < max_scan:
                cur_rel, cur_abs, depth = queue_dirs.pop(0)
                if depth > 5:
                    continue
                try:
                    entries = _scandir_bounded(cur_abs, include_stat=True, timeout_sec=2.0)
                except Exception:
                    continue
                for entry in entries:
                    scanned += 1
                    name = entry["name"]
                    if name.startswith(".") or name.endswith(".part"):
                        continue
                    sub_rel = f"{cur_rel}/{name}" if cur_rel else name
                    try:
                        safe_rel, safe_abs = resolve_safe_storage_target(storage_root, sub_rel)
                    except ValueError:
                        continue
                    if entry["is_dir"]:
                        if depth < 5:
                            queue_dirs.append((safe_rel, safe_abs, depth + 1))
                        continue
                    ext = os.path.splitext(name)[1].lower()
                    is_img = ext in _GALLERY_IMAGE_EXTS
                    is_vid = ext in _GALLERY_VIDEO_EXTS
                    if not is_img and not is_vid:
                        continue
                    if safe_rel in seen_paths:
                        continue
                    seen_paths.add(safe_rel)
                    raw_candidates.append({
                        "name": name,
                        "relative_path": safe_rel,
                        "abs_path": safe_abs,
                        "source_folder": root_rel,
                        "size": int(entry["size"]),
                        "fs_mtime": int(entry["mtime"]),
                        "extension": ext,
                        "is_img": is_img,
                        "is_vid": is_vid,
                    })
        if not is_test_env:
            with _GALLERY_SCAN_CACHE_LOCK:
                if len(_GALLERY_SCAN_CACHE) >= 16:
                    _GALLERY_SCAN_CACHE.clear()
                _GALLERY_SCAN_CACHE[scan_key] = ([dict(row) for row in raw_candidates], time.monotonic())

    candidates: List[Dict[str, Any]] = [
        c for c in raw_candidates
        if (norm_type != "image" or c["is_img"])
        and (norm_type != "video" or c["is_vid"])
        and (not needle or needle in c["name"].lower())
        and (not favorite_only or c["relative_path"] in fav_paths)
        and (
            not (exact_folder and filter_folder)
            or os.path.dirname(c["relative_path"]).replace("\\", "/").strip("/") == filter_folder
        )
    ]

    cached_meta = get_media_metadata_extended_batch([c["relative_path"] for c in candidates], db_path=db_path)
    rich_meta = get_media_metadata_rich_batch([c["relative_path"] for c in candidates], db_path=db_path)
    meta_updates: List[Tuple[str, int, int, Optional[int], Optional[float], Optional[float], Optional[str]]] = []
    bg_meta_queue: List[Tuple[str, str, bool, int, int, Optional[int]]] = []
    extract_deadline = time.monotonic() + 0.25
    loc_needle = str(location or "").strip().lower()

    all_items: List[Dict[str, Any]] = []
    for c in candidates:
        safe_rel = c["relative_path"]
        fs_mtime = c["fs_mtime"]
        file_size = c["size"]
        hit = cached_meta.get(safe_rel)
        rhit = rich_meta.get(safe_rel) or {}
        lat: Optional[float] = None
        lon: Optional[float] = None
        location_name: Optional[str] = None
        if hit and hit[0] == fs_mtime and hit[1] == file_size:
            taken_at = hit[2]
            if hit[6] >= 4 and not str(hit[5] or "").startswith("Area "):
                lat, lon, location_name = hit[3], hit[4], hit[5]
            elif hit[6] >= 2:
                lat, lon = hit[3], hit[4]
                if lat is not None and lon is not None:
                    location_name = _reverse_geocode_offline(lat, lon)
                else:
                    raw_nm = str(hit[5] or "").strip()
                    location_name = None if raw_nm.startswith("Area ") else (raw_nm or None)
                meta_updates.append((safe_rel, fs_mtime, file_size, taken_at, lat, lon, location_name))
            else:
                bg_meta_queue.append((safe_rel, c["abs_path"], c["is_vid"], fs_mtime, file_size, taken_at))
        elif time.monotonic() < extract_deadline:
            taken_at = _resolve_media_taken_at(c["abs_path"], c["is_vid"])
            lat, lon, location_name = _resolve_media_location(c["abs_path"], c["is_vid"])
            meta_updates.append((safe_rel, fs_mtime, file_size, taken_at, lat, lon, location_name))
        else:
            taken_at = None
            bg_meta_queue.append((safe_rel, c["abs_path"], c["is_vid"], fs_mtime, file_size, None))

        eff_mtime = int(taken_at) if (taken_at is not None and int(taken_at) > 0) else fs_mtime
        if ts_from is not None and eff_mtime < ts_from:
            continue
        if ts_to is not None and eff_mtime > ts_to:
            continue
        if loc_needle and loc_needle not in str(location_name or "").lower():
            continue
        all_items.append({
            "name": c["name"],
            "relative_path": safe_rel,
            "source_folder": c["source_folder"],
            "is_dir": False,
            "size": file_size,
            "mtime": eff_mtime,
            "taken_at": taken_at,
            "fs_mtime": fs_mtime,
            "lat": lat,
            "lon": lon,
            "location_name": location_name,
            "width": rhit.get("width"),
            "height": rhit.get("height"),
            "duration_sec": rhit.get("duration_sec"),
            "camera_make": rhit.get("camera_make"),
            "camera_model": rhit.get("camera_model"),
            "extension": c["extension"],
            "mime_type": _guess_media_mime(c["name"]),
            "media_kind": "video" if c["is_vid"] else "image",
            "is_favorite": safe_rel in fav_paths,
        })

    if meta_updates:
        upsert_media_metadata_extended_batch(meta_updates, db_path=db_path)
    if bg_meta_queue:
        _enqueue_metadata_prewarm(bg_meta_queue, db_path=db_path)

    sort_key = str(sort or "newest").strip().lower()
    if sort_key == "oldest":
        all_items.sort(key=lambda x: (x["mtime"], x["name"].lower()))
    elif sort_key == "name":
        all_items.sort(key=lambda x: x["name"].lower())
    elif sort_key == "size":
        all_items.sort(key=lambda x: (-x["size"], -x["mtime"]))
    else:
        all_items.sort(key=lambda x: (-x["mtime"], x["name"].lower()))

    return valid_folders, all_items


@router.get("/gallery/media")
def list_gallery_media(
    folder: Optional[str] = Query(default=""),
    media_type: str = Query(default="all"),
    date_from: Optional[str] = Query(default=""),
    date_to: Optional[str] = Query(default=""),
    q: Optional[str] = Query(default=""),
    sort: str = Query(default="newest"),
    favorite_only: bool = Query(default=False),
    location: Optional[str] = Query(default=""),
    exact_folder: bool = Query(default=False),
    refresh: bool = Query(default=False),
    limit: int = Query(default=120, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Mengambil media foto & video dari folder Gallery terpilih dengan filter folder, tanggal, tipe, favorit, dan pengurutan."""
    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(current_user, None, None)
    db_path = _db_path()
    user_rec = _resolve_caller_user_record(current_user, eff_user, db_path=db_path)
    storage_root = _storage_dir()

    valid_folders, all_items = _collect_sorted_gallery_items(
        storage_root=storage_root,
        db_path=db_path,
        user_rec=user_rec,
        allowed_list=allowed_list,
        is_admin=is_admin,
        folder=folder,
        media_type=media_type,
        date_from=date_from,
        date_to=date_to,
        q=q,
        sort=sort,
        favorite_only=bool(favorite_only),
        location=location,
        exact_folder=bool(exact_folder),
        bypass_cache=bool(refresh),
    )

    if not valid_folders:
        return {
            "configured": False,
            "folders": [],
            "items": [],
            "total": 0,
            "has_more": False,
        }

    total = len(all_items)
    sliced = all_items[offset: offset + limit]
    if sliced and not ("unittest" in sys.modules or "pytest" in sys.modules):
        try:
            thumb_dir = _thumb_cache_dir()
            warm_256: List[Tuple[str, str]] = []
            for item in sliced[:45]:
                rel_p = item["relative_path"]
                abs_p = os.path.join(storage_root, rel_p.replace("/", os.sep))
                mt = int(item.get("fs_mtime") or 0)
                if _find_cached_thumb(thumb_dir, _thumb_cache_key(rel_p, mt, 256)) is None:
                    warm_256.append((rel_p, abs_p))
            if warm_256:
                _enqueue_thumbnail_prewarm(warm_256, size=256)
        except Exception:
            pass
    sub_albums: List[Dict[str, Any]] = []
    norm_folder = str(folder or "").strip().replace("\\", "/").strip("/")
    if norm_folder and not exact_folder and offset == 0:
        prefix = norm_folder + "/"
        sub_buckets: Dict[str, List[Dict[str, Any]]] = {}
        for item in all_items:
            rel_p = str(item.get("relative_path") or "").replace("\\", "/").strip("/")
            if not rel_p.startswith(prefix):
                continue
            rem = rel_p[len(prefix):]
            if "/" not in rem:
                continue
            child_name = rem.split("/", 1)[0]
            child_path = f"{norm_folder}/{child_name}"
            sub_buckets.setdefault(child_path, []).append(item)
        sub_albums = [
            {
                "path": c_path,
                "name": c_path.rsplit("/", 1)[-1] if "/" in c_path else c_path,
                "count": len(c_items),
                "cover_item": c_items[0],
                "latest_mtime": max((int(it.get("mtime") or 0) for it in c_items), default=0),
            }
            for c_path, c_items in sorted(
                sub_buckets.items(),
                key=lambda kv: (-max((int(it.get("mtime") or 0) for it in kv[1]), default=0), kv[0].lower()),
            )
        ]

    return {
        "configured": True,
        "folders": valid_folders,
        "items": sliced,
        "total": total,
        "has_more": (offset + len(sliced)) < total,
        "sub_albums": sub_albums,
    }


@router.post("/gallery/favorite")
def toggle_gallery_favorite_endpoint(
    req: GalleryFavoriteRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Menandai atau menghapus status favorit media per akun pengguna."""
    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(current_user, None, None)
    db_path = _db_path()
    user_rec = _resolve_caller_user_record(current_user, eff_user, db_path=db_path)
    uid = user_rec.get("id") if user_rec else None
    if uid is None:
        raise HTTPException(status_code=401, detail="Akun pengguna tidak ditemukan.")

    storage_root = _storage_dir()
    canonical_rel, target_abs = _resolve_storage_or_400(storage_root, req.path)
    if not canonical_rel:
        raise HTTPException(status_code=400, detail="Path tidak boleh kosong.")

    perm = resolve_effective_path_permission(canonical_rel, user_rec, allowed_list, is_admin, db_path=db_path)
    if perm["level"] == "none":
        raise HTTPException(status_code=403, detail="Tidak diizinkan mengakses berkas ini.")
    if not os.path.exists(target_abs) or os.path.isdir(target_abs):
        raise HTTPException(status_code=404, detail="Berkas media tidak ditemukan.")

    is_fav = toggle_media_favorite(
        int(uid),
        canonical_rel,
        favorite=getattr(req, "favorite", None),
        db_path=db_path,
    )
    return {
        "success": True,
        "path": canonical_rel,
        "is_favorite": is_fav,
    }


_MONTH_NAMES_EN = (
    "", "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)


def _build_gallery_timeline_payload(
    storage_root: str,
    db_path: str,
    user_rec: Optional[Dict[str, Any]],
    allowed_list: List[str],
    is_admin: bool,
    folder: Optional[str] = "",
    media_type: str = "all",
    date_from: Optional[str] = "",
    date_to: Optional[str] = "",
    q: Optional[str] = "",
    sort: str = "newest",
    favorite_only: bool = False,
    location: Optional[str] = "",
    exact_folder: bool = False,
    bypass_cache: bool = False,
) -> Dict[str, Any]:
    valid_folders, all_items = _collect_sorted_gallery_items(
        storage_root=storage_root,
        db_path=db_path,
        user_rec=user_rec,
        allowed_list=allowed_list,
        is_admin=is_admin,
        folder=folder,
        media_type=media_type,
        date_from=date_from,
        date_to=date_to,
        q=q,
        sort=sort,
        favorite_only=favorite_only,
        location=location,
        exact_folder=exact_folder,
        bypass_cache=bypass_cache,
    )
    if not valid_folders:
        return {"configured": False, "total": 0, "buckets": []}

    sort_key = str(sort or "newest").strip().lower()
    if sort_key in ("name", "size"):
        return {"configured": True, "total": len(all_items), "buckets": []}

    buckets: List[Dict[str, Any]] = []
    for idx, item in enumerate(all_items):
        eff_mtime = int(item.get("mtime") or 0)
        if eff_mtime <= 0:
            key = "unknown"
            yr = 0
            mo = 0
            label = "Unknown"
        else:
            try:
                dt = datetime.fromtimestamp(eff_mtime)
                yr = dt.year
                mo = dt.month
                key = f"{yr:04d}-{mo:02d}"
                label = f"{_MONTH_NAMES_EN[mo]} {yr}"
            except Exception:
                key = "unknown"
                yr = 0
                mo = 0
                label = "Unknown"

        if buckets and buckets[-1]["key"] == key:
            buckets[-1]["count"] += 1
        else:
            buckets.append({
                "key": key,
                "year": yr,
                "month": mo,
                "label": label,
                "start_offset": idx,
                "count": 1,
            })

    return {
        "configured": True,
        "total": len(all_items),
        "buckets": buckets,
    }


@router.get("/gallery/timeline")
def get_gallery_timeline(
    folder: Optional[str] = Query(default=""),
    media_type: str = Query(default="all"),
    date_from: Optional[str] = Query(default=""),
    date_to: Optional[str] = Query(default=""),
    q: Optional[str] = Query(default=""),
    sort: str = Query(default="newest"),
    favorite_only: bool = Query(default=False),
    location: Optional[str] = Query(default=""),
    exact_folder: bool = Query(default=False),
    refresh: bool = Query(default=False),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Mengambil indeks bucket bulan/tahun Gallery beserta start_offset untuk Timeline Scrubber."""
    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(current_user, None, None)
    db_path = _db_path()
    user_rec = _resolve_caller_user_record(current_user, eff_user, db_path=db_path)
    storage_root = _storage_dir()
    return _build_gallery_timeline_payload(
        storage_root=storage_root,
        db_path=db_path,
        user_rec=user_rec,
        allowed_list=allowed_list,
        is_admin=is_admin,
        folder=folder,
        media_type=media_type,
        date_from=date_from,
        date_to=date_to,
        q=q,
        sort=sort,
        favorite_only=bool(favorite_only),
        location=location,
        exact_folder=bool(exact_folder),
        bypass_cache=bool(refresh),
    )


_SCREENSHOT_NAME_RE = re.compile(
    r"(screenshot|screen_rec|screenrec|screencap|desktop_cap|sticker|favicon|^~\$|_thumb)",
    re.IGNORECASE,
)


def _resolve_client_calendar(
    local_date: Optional[str] = None,
    utc_offset_sec: Optional[int] = None,
) -> Tuple[datetime, int]:
    """Resolve user local calendar datetime and UTC offset seconds."""
    if utc_offset_sec is not None:
        try:
            offset_sec = max(-50400, min(50400, int(utc_offset_sec)))
        except Exception:
            offset_sec = 0
    else:
        try:
            sys_off = datetime.now().astimezone().utcoffset()
            offset_sec = int(sys_off.total_seconds()) if sys_off is not None else 0
        except Exception:
            offset_sec = 0
    now_local = datetime.fromtimestamp(time.time() + offset_sec, tz=timezone.utc)
    clean_ld = str(local_date or "").strip()[:10]
    if clean_ld:
        try:
            parsed = datetime.strptime(clean_ld, "%Y-%m-%d")
            now_local = parsed.replace(
                hour=now_local.hour,
                minute=now_local.minute,
                second=now_local.second,
                tzinfo=timezone.utc,
            )
        except ValueError:
            pass
    return now_local, offset_sec


def _is_screenshot_or_junk(item: Dict[str, Any]) -> bool:
    name = str(item.get("name") or "")
    rel_p = str(item.get("relative_path") or "").replace("\\", "/").lower()
    if _SCREENSHOT_NAME_RE.search(name):
        return True
    parts = [p for p in rel_p.split("/")[:-1] if p]
    for p in parts:
        if p in ("screenshots", "screen_recordings", "stickers", ".thumbnails", "thumbnails", "cache", "temp"):
            return True
    return False


def _score_gallery_item(
    item: Dict[str, Any],
    cur_month: int = 0,
    cur_day: int = 0,
    offset_sec: int = 0,
) -> float:
    """Compute relevance/quality score using capture EXIF, favorites, GPS, dimensions, and duration."""
    score = 50.0
    if item.get("is_favorite"):
        score += 45.0
    if item.get("taken_at"):
        score += 20.0
    if item.get("camera_make") or item.get("camera_model"):
        score += 15.0
    if item.get("location_name"):
        score += 18.0
    w = item.get("width")
    h = item.get("height")
    if isinstance(w, int) and isinstance(h, int) and w > 0 and h > 0:
        if min(w, h) >= 720:
            score += 12.0
        elif max(w, h) < 300:
            score -= 10.0
    size_b = int(item.get("size") or 0)
    if size_b >= 800_000:
        score += 8.0
    if item.get("media_kind") == "video":
        dur = item.get("duration_sec")
        if isinstance(dur, (int, float)) and 3.0 <= float(dur) <= 120.0:
            score += 12.0
        else:
            score += 4.0
    if _is_screenshot_or_junk(item) and not item.get("is_favorite"):
        score -= 48.0

    eff_ts = int(item.get("mtime") or 0)
    if eff_ts > 0 and cur_month > 0 and cur_day > 0:
        try:
            dt = datetime.fromtimestamp(eff_ts + offset_sec, tz=timezone.utc)
            if dt.month == cur_month and dt.day == cur_day:
                score += 24.0
        except Exception:
            pass
    return score


def _curate_moment_items(
    items: List[Dict[str, Any]],
    *,
    max_items: int = 36,
    cur_month: int = 0,
    cur_day: int = 0,
    offset_sec: int = 0,
    balance_by_year: bool = False,
) -> List[Dict[str, Any]]:
    """Collapse 90s bursts into best frame per scene and distribute highlights across hours/years."""
    if not items:
        return []
    burst_winners: Dict[Tuple[str, int], Tuple[float, Dict[str, Any]]] = {}
    favorites_extra: List[Dict[str, Any]] = []
    seen_rels: Set[str] = set()

    for it in items:
        rel_p = str(it.get("relative_path") or "")
        parent = os.path.dirname(rel_p).replace("\\", "/").strip("/")
        ts = int(it.get("mtime") or 0)
        sc = _score_gallery_item(it, cur_month=cur_month, cur_day=cur_day, offset_sec=offset_sec)
        bkey = (parent, ts // 90)
        prev = burst_winners.get(bkey)
        if prev is None or sc > prev[0]:
            burst_winners[bkey] = (sc, it)
        if it.get("is_favorite") and rel_p not in seen_rels:
            favorites_extra.append(it)
            seen_rels.add(rel_p)

    pool: List[Tuple[float, Dict[str, Any]]] = list(burst_winners.values())
    pool_rels = {str(it.get("relative_path") or "") for _, it in pool}
    for fav_it in favorites_extra:
        if str(fav_it.get("relative_path") or "") not in pool_rels:
            pool.append((_score_gallery_item(fav_it, cur_month, cur_day, offset_sec), fav_it))
            pool_rels.add(str(fav_it.get("relative_path") or ""))

    if balance_by_year:
        by_yr: Dict[int, List[Tuple[float, Dict[str, Any]]]] = {}
        for sc, it in pool:
            ts = int(it.get("mtime") or 0)
            try:
                yr = datetime.fromtimestamp(ts + offset_sec, tz=timezone.utc).year
            except Exception:
                yr = 0
            by_yr.setdefault(yr, []).append((sc, it))
        year_buckets = [
            sorted(v, key=lambda x: (-x[0], -int(x[1].get("mtime") or 0)))
            for _, v in sorted(by_yr.items(), key=lambda kv: -kv[0])
        ]
        picked: List[Dict[str, Any]] = []
        ptrs = [0] * len(year_buckets)
        while len(picked) < max_items:
            progressed = False
            for bi, bucket in enumerate(year_buckets):
                if len(picked) >= max_items:
                    break
                if ptrs[bi] < len(bucket):
                    picked.append(bucket[ptrs[bi]][1])
                    ptrs[bi] += 1
                    progressed = True
            if not progressed:
                break
        picked.sort(key=lambda x: (-int(x.get("mtime") or 0), str(x.get("name") or "").lower()))
        return picked

    pool.sort(key=lambda x: (-x[0], -int(x[1].get("mtime") or 0)))
    picked = [it for _, it in pool[:max_items]]
    picked.sort(key=lambda x: (-int(x.get("mtime") or 0), str(x.get("name") or "").lower()))
    return picked


_MONTH_NAMES_ID = (
    "", "Januari", "Februari", "Maret", "April", "Mei", "Juni",
    "Juli", "Agustus", "September", "Oktober", "November", "Desember",
)


def _is_quality_memory_media(item: Dict[str, Any]) -> bool:
    if _is_screenshot_or_junk(item) and not item.get("is_favorite"):
        return False
    w = item.get("width")
    h = item.get("height")
    if isinstance(w, int) and isinstance(h, int) and w > 0 and h > 0:
        if max(w, h) < 400 and not item.get("is_favorite"):
            return False
    return True


def _pick_distinct_cover(
    items_list: List[Dict[str, Any]],
    used_covers: Set[str],
) -> Dict[str, Any]:
    for idx, it in enumerate(items_list):
        rp = str(it.get("relative_path") or "")
        if rp and rp not in used_covers:
            used_covers.add(rp)
            if idx > 0:
                items_list.insert(0, items_list.pop(idx))
            return it
    rp0 = str(items_list[0].get("relative_path") or "")
    if rp0:
        used_covers.add(rp0)
    return items_list[0]


def _build_gallery_memories_payload(
    storage_root: str,
    db_path: str,
    user_rec: Optional[Dict[str, Any]],
    allowed_list: List[str],
    is_admin: bool,
    folder: Optional[str] = "",
    bypass_cache: bool = False,
    local_date: Optional[str] = None,
    utc_offset_sec: Optional[int] = None,
) -> Dict[str, Any]:
    """Build 3-tier Google-Photos-style daily Memories strip (4-6 curated cards) & Albums metadata."""
    valid_folders, all_items = _collect_sorted_gallery_items(
        storage_root=storage_root,
        db_path=db_path,
        user_rec=user_rec,
        allowed_list=allowed_list,
        is_admin=is_admin,
        folder=folder,
        sort="newest",
        bypass_cache=bypass_cache,
    )
    if not valid_folders:
        return {"configured": False, "memories": []}

    now_local, offset_sec = _resolve_client_calendar(local_date=local_date, utc_offset_sec=utc_offset_sec)
    cur_year = now_local.year
    cur_month = now_local.month
    cur_day = now_local.day
    today_date = now_local.date()
    day_ordinal = today_date.toordinal()
    end_of_today_utc = int(
        datetime(cur_year, cur_month, cur_day, 23, 59, 59, tzinfo=timezone.utc).timestamp()
    ) - offset_sec

    username = str((user_rec or {}).get("username") or "user")
    daily_seed_key = f"{username}:{now_local.strftime('%Y-%m-%d')}"
    daily_seed_int = int.from_bytes(hashlib.sha256(daily_seed_key.encode("utf-8")).digest()[:8], "big")
    _daily_rng = random.Random(daily_seed_int)

    exact_otd: List[Dict[str, Any]] = []
    week_years_past: List[Dict[str, Any]] = []
    recent_days_map: Dict[str, List[Dict[str, Any]]] = {}
    this_month_items: List[Dict[str, Any]] = []
    prev_month_items: List[Dict[str, Any]] = []
    year_items: List[Dict[str, Any]] = []
    loc_buckets: Dict[str, List[Dict[str, Any]]] = {}
    archive_days_map: Dict[str, List[Dict[str, Any]]] = {}
    throwback_month_map: Dict[Tuple[int, int], List[Dict[str, Any]]] = {}
    year_all_map: Dict[int, List[Dict[str, Any]]] = {}
    clean_items: List[Dict[str, Any]] = []

    prev_year = cur_year if cur_month > 1 else cur_year - 1
    prev_month = cur_month - 1 if cur_month > 1 else 12
    review_year = cur_year - 1 if (cur_month == 1 and cur_day <= 7) else cur_year

    for item in all_items:
        loc_nm = str(item.get("location_name") or "").strip()
        if loc_nm and not loc_nm.startswith("Area "):
            loc_buckets.setdefault(loc_nm, []).append(item)

        is_quality = _is_quality_memory_media(item)
        if is_quality:
            clean_items.append(item)

        eff_mtime = int(item.get("mtime") or 0)
        if eff_mtime <= 0:
            continue
        try:
            dt = datetime.fromtimestamp(eff_mtime + offset_sec, tz=timezone.utc)
        except Exception:
            continue

        if dt.year < cur_year and dt.month == cur_month and dt.day == cur_day:
            exact_otd.append(item)
        elif dt.year < cur_year and is_quality:
            try:
                ref_past_dt = datetime(dt.year, cur_month, min(cur_day, calendar.monthrange(dt.year, cur_month)[1]), tzinfo=timezone.utc).date()
                if 1 <= abs((ref_past_dt - dt.date()).days) <= 3:
                    week_years_past.append(item)
            except Exception:
                pass

        delta_days = (today_date - dt.date()).days
        if 1 <= delta_days <= 5 and is_quality:
            d_key = dt.strftime("%Y-%m-%d")
            recent_days_map.setdefault(d_key, []).append(item)

        if is_quality:
            if delta_days > 14:
                archive_days_map.setdefault(dt.strftime("%Y-%m-%d"), []).append(item)
            if delta_days > 60:
                throwback_month_map.setdefault((dt.year, dt.month), []).append(item)
            year_all_map.setdefault(dt.year, []).append(item)

        if dt.year == cur_year and dt.month == cur_month and is_quality:
            this_month_items.append(item)
        if dt.year == prev_year and dt.month == prev_month and is_quality:
            prev_month_items.append(item)
        if dt.year == review_year and is_quality:
            year_items.append(item)

    memories: List[Dict[str, Any]] = []
    used_covers: Set[str] = set()
    used_ids: Set[str] = set()
    target_max = 6

    def _push_memory(card: Dict[str, Any]) -> bool:
        cid = str(card.get("id") or "")
        items_c = card.get("items") or []
        if not cid or cid in used_ids or not items_c:
            return False
        cover_it = _pick_distinct_cover(items_c, used_covers)
        card["cover_item"] = cover_it
        memories.append(card)
        used_ids.add(cid)
        return True

    # === Tier 1: Contextual Today ===
    # 1. Exact "On This Day" (max 1 card; hides automatically after midnight)
    otd_clean = [it for it in exact_otd if _is_quality_memory_media(it)]
    otd_pool = otd_clean if otd_clean else exact_otd
    otd_items = _curate_moment_items(
        otd_pool, max_items=45, cur_month=cur_month, cur_day=cur_day, offset_sec=offset_sec, balance_by_year=True
    )
    if otd_items:
        years_present = sorted({
            datetime.fromtimestamp(int(it.get("mtime") or 0) + offset_sec, tz=timezone.utc).year
            for it in otd_items
            if int(it.get("mtime") or 0) > 0
        })
        if len(years_present) > 1:
            sub_txt = f"{years_present[0]} - {years_present[-1]} ({len(otd_items)} items)"
        elif len(years_present) == 1:
            sub_txt = f"{years_present[0]} ({len(otd_items)} items)"
        else:
            sub_txt = f"{len(otd_items)} items"
        _push_memory({
            "id": f"on_this_day_{cur_month:02d}_{cur_day:02d}",
            "kind": "on_this_day",
            "title_en": "On This Day",
            "title_id": "Pada Hari Ini",
            "subtitle": sub_txt,
            "count": len(otd_items),
            "expires_at": end_of_today_utc,
            "items": otd_items,
        })
    elif len(week_years_past) >= 5:
        wy_items = _curate_moment_items(
            week_years_past, max_items=36, cur_month=0, cur_day=0, offset_sec=offset_sec, balance_by_year=True
        )
        if len(wy_items) >= 5:
            _push_memory({
                "id": f"week_past_{cur_month:02d}_{cur_day:02d}",
                "kind": "on_this_day",
                "title_en": "This Week in Years Past",
                "title_id": "Minggu Ini di Tahun Lalu",
                "subtitle": f"{len(wy_items)} moments",
                "count": len(wy_items),
                "expires_at": end_of_today_utc,
                "items": wy_items,
            })

    # 2. Recent GPS Trips (exclude inferred Home locations; keep exact title/kind for compatibility)
    total_geo_items = sum(len(v) for v in loc_buckets.values())
    home_locations: Set[str] = set()
    loc_day_sets: Dict[str, Set[str]] = {}
    loc_centroids: Dict[str, Tuple[float, float]] = {}

    for loc_nm, l_items in loc_buckets.items():
        day_set: Set[str] = set()
        month_set: Set[str] = set()
        lats: List[float] = []
        lons: List[float] = []
        for it in l_items:
            ts_it = int(it.get("mtime") or 0)
            if ts_it > 0:
                try:
                    dt_it = datetime.fromtimestamp(ts_it + offset_sec, tz=timezone.utc)
                    day_set.add(dt_it.strftime("%Y-%m-%d"))
                    month_set.add(dt_it.strftime("%Y-%m"))
                except Exception:
                    pass
            la = it.get("lat")
            lo = it.get("lon")
            if isinstance(la, (int, float)) and isinstance(lo, (int, float)):
                lats.append(float(la))
                lons.append(float(lo))
        loc_day_sets[loc_nm] = day_set
        if lats and lons:
            lats.sort()
            lons.sort()
            loc_centroids[loc_nm] = (lats[len(lats) // 2], lons[len(lons) // 2])
        is_dominant = total_geo_items >= 8 and len(l_items) >= 4 and (len(l_items) / float(total_geo_items)) >= 0.22
        is_multi_month = len(month_set) >= 3
        is_many_days = len(day_set) >= 8
        if is_dominant or is_multi_month or is_many_days:
            home_locations.add(loc_nm)

    if loc_buckets:
        top_loc_nm = max(loc_buckets.keys(), key=lambda k: len(loc_buckets[k]))
        if len(loc_buckets[top_loc_nm]) >= 15 and top_loc_nm in loc_centroids:
            t_lat, t_lon = loc_centroids[top_loc_nm]
            home_locations.add(top_loc_nm)
            for loc_nm, (c_lat, c_lon) in loc_centroids.items():
                if loc_nm in home_locations:
                    continue
                if len(loc_day_sets.get(loc_nm, set())) >= 3 and _haversine_km(t_lat, t_lon, c_lat, c_lon) <= 20.0:
                    home_locations.add(loc_nm)

    recent_loc_candidates: List[Tuple[int, str, List[Dict[str, Any]]]] = []
    flashback_loc_candidates: List[Tuple[str, List[Dict[str, Any]]]] = []
    for loc_nm, l_items in loc_buckets.items():
        if loc_nm in home_locations or loc_nm.startswith("Area "):
            continue
        recent_trip_items: List[Dict[str, Any]] = []
        older_trip_items: List[Dict[str, Any]] = []
        latest_ts = 0
        for it in l_items:
            ts_it = int(it.get("mtime") or 0)
            if ts_it <= 0:
                continue
            try:
                dt_it = datetime.fromtimestamp(ts_it + offset_sec, tz=timezone.utc)
            except Exception:
                continue
            age_days = (today_date - dt_it.date()).days
            if not _is_quality_memory_media(it):
                continue
            if 0 <= age_days <= 14:
                recent_trip_items.append(it)
                if ts_it > latest_ts:
                    latest_ts = ts_it
            elif age_days > 14:
                older_trip_items.append(it)
        if len(recent_trip_items) >= 4 and latest_ts > 0:
            recent_loc_candidates.append((latest_ts, loc_nm, recent_trip_items))
        elif len(older_trip_items) >= 6:
            flashback_loc_candidates.append((loc_nm, older_trip_items))

    recent_loc_candidates.sort(key=lambda x: (-x[0], -len(x[2])))
    recent_trip_locs: Set[str] = set()
    for idx, (latest_ts, loc_nm, l_items) in enumerate(recent_loc_candidates[:2]):
        l_slice = _curate_moment_items(
            l_items, max_items=32, cur_month=0, cur_day=0, offset_sec=offset_sec
        )
        if not l_slice:
            continue
        recent_trip_locs.add(loc_nm)
        _push_memory({
            "id": f"loc_recent_{idx}_{loc_nm.lower().replace(' ', '_')}",
            "kind": "location_trip",
            "location_name": loc_nm,
            "title_en": f"Trip to {loc_nm}",
            "title_id": f"Perjalanan di {loc_nm}",
            "subtitle": f"{len(l_slice)} items",
            "count": len(l_slice),
            "expires_at": int(latest_ts + 14 * 86400),
            "items": l_slice,
        })

    # 3. Recent Event Spotlight (1..5 days ago)
    best_recent_day = None
    for d_key, d_items in recent_days_map.items():
        curated_day = _curate_moment_items(
            d_items, max_items=30, cur_month=0, cur_day=0, offset_sec=offset_sec
        )
        if len(curated_day) >= 6:
            day_dt = datetime.strptime(d_key, "%Y-%m-%d")
            day_score = len(curated_day) + (8 if any(it.get("is_favorite") for it in curated_day) else 0)
            if best_recent_day is None or day_score > best_recent_day[0]:
                best_recent_day = (day_score, day_dt, curated_day)
    if best_recent_day is not None:
        _, day_dt, day_items = best_recent_day
        exp_ts = int(datetime(day_dt.year, day_dt.month, day_dt.day, 23, 59, 59, tzinfo=timezone.utc).timestamp()) + (5 * 86400) - offset_sec
        label_en = f"{day_dt.day} {_MONTH_NAMES_EN[day_dt.month][:3]}"
        _push_memory({
            "id": f"recent_event_{day_dt.strftime('%Y%m%d')}",
            "kind": "recent_event",
            "title_en": f"Highlights, {label_en}",
            "title_id": f"Sorotan {label_en}",
            "subtitle": f"{len(day_items)} moments",
            "count": len(day_items),
            "expires_at": exp_ts,
            "items": day_items,
        })

    # 4. Month Recap & 5. Year in Review (same calendar triggers)
    days_in_cur_month = calendar.monthrange(cur_year, cur_month)[1]
    if cur_day >= days_in_cur_month - 2 and len(this_month_items) >= 8:
        m_items = _curate_moment_items(this_month_items, max_items=32, cur_month=0, cur_day=0, offset_sec=offset_sec)
        next_m_dt = (datetime(cur_year, cur_month, 28, tzinfo=timezone.utc) + timedelta(days=7)).replace(day=4)
        exp_ts = int(next_m_dt.timestamp()) - offset_sec
        if len(m_items) >= 5:
            _push_memory({
                "id": f"month_recap_{cur_year}_{cur_month:02d}",
                "kind": "this_month",
                "title_en": f"{_MONTH_NAMES_EN[cur_month]} Recap",
                "title_id": f"Kilas {_MONTH_NAMES_ID[cur_month]}",
                "subtitle": f"{_MONTH_NAMES_EN[cur_month]} {cur_year}",
                "count": len(m_items),
                "expires_at": exp_ts,
                "items": m_items,
            })
    elif cur_day <= 3 and len(prev_month_items) >= 8:
        m_items = _curate_moment_items(prev_month_items, max_items=32, cur_month=0, cur_day=0, offset_sec=offset_sec)
        exp_ts = int(datetime(cur_year, cur_month, 3, 23, 59, 59, tzinfo=timezone.utc).timestamp()) - offset_sec
        if len(m_items) >= 5:
            _push_memory({
                "id": f"month_recap_{prev_year}_{prev_month:02d}",
                "kind": "this_month",
                "title_en": f"{_MONTH_NAMES_EN[prev_month]} Recap",
                "title_id": f"Kilas {_MONTH_NAMES_ID[prev_month]}",
                "subtitle": f"{_MONTH_NAMES_EN[prev_month]} {prev_year}",
                "count": len(m_items),
                "expires_at": exp_ts,
                "items": m_items,
            })

    if ((cur_month == 12 and cur_day >= 20) or (cur_month == 1 and cur_day <= 7)) and len(year_items) >= 15:
        yr_items = _curate_moment_items(year_items, max_items=40, cur_month=0, cur_day=0, offset_sec=offset_sec)
        exp_ts = int(datetime(review_year + 1, 1, 7, 23, 59, 59, tzinfo=timezone.utc).timestamp()) - offset_sec
        if len(yr_items) >= 5:
            _push_memory({
                "id": f"year_in_review_{review_year}",
                "kind": "year_in_review",
                "title_en": f"{review_year} in Review",
                "title_id": f"Kilas Balik {review_year}",
                "subtitle": f"{len(yr_items)} highlights",
                "count": len(yr_items),
                "expires_at": exp_ts,
                "items": yr_items,
            })

    # === Tier 2: Archive Trip & Event Mining (across entire archive) ===
    if len(memories) < target_max and flashback_loc_candidates:
        curated_flashbacks: List[Tuple[str, List[Dict[str, Any]]]] = []
        for loc_nm, f_items in sorted(flashback_loc_candidates, key=lambda x: x[0].lower()):
            if loc_nm in recent_trip_locs:
                continue
            c_list = _curate_moment_items(f_items, max_items=30, cur_month=0, cur_day=0, offset_sec=offset_sec)
            if len(c_list) >= 6:
                curated_flashbacks.append((loc_nm, c_list))
        if curated_flashbacks:
            loc_nm, f_slice = curated_flashbacks[day_ordinal % len(curated_flashbacks)]
            _push_memory({
                "id": f"flashback_loc_{loc_nm.lower().replace(' ', '_')}",
                "kind": "location_trip",
                "location_name": loc_nm,
                "title_en": f"Back to {loc_nm}",
                "title_id": f"Kembali ke {loc_nm}",
                "subtitle": f"{len(f_slice)} highlights",
                "count": len(f_slice),
                "expires_at": end_of_today_utc,
                "items": f_slice,
            })

    if len(memories) < target_max and archive_days_map:
        spike_clusters: List[Tuple[datetime, List[Dict[str, Any]]]] = []
        sorted_day_keys = sorted(archive_days_map.keys())
        used_day_keys: Set[str] = set()
        for dk in sorted_day_keys:
            if dk in used_day_keys:
                continue
            day_dt = datetime.strptime(dk, "%Y-%m-%d")
            next_dk = (day_dt + timedelta(days=1)).strftime("%Y-%m-%d")
            combined = list(archive_days_map[dk])
            consumed = [dk]
            if next_dk in archive_days_map and len(archive_days_map[next_dk]) >= 4:
                combined.extend(archive_days_map[next_dk])
                consumed.append(next_dk)
            curated_sp = _curate_moment_items(combined, max_items=32, cur_month=0, cur_day=0, offset_sec=offset_sec)
            if len(curated_sp) >= 8:
                spike_clusters.append((day_dt, curated_sp))
                used_day_keys.update(consumed)
        if spike_clusters:
            spike_pick_idx = (day_ordinal * 7 + 3) % len(spike_clusters)
            sp_dt, sp_items = spike_clusters[spike_pick_idx]
            sp_label_en = f"{sp_dt.day} {_MONTH_NAMES_EN[sp_dt.month][:3]} {sp_dt.year}"
            sp_label_id = f"{sp_dt.day} {_MONTH_NAMES_ID[sp_dt.month][:3]} {sp_dt.year}"
            _push_memory({
                "id": f"past_event_{sp_dt.strftime('%Y%m%d')}",
                "kind": "recent_event",
                "title_en": f"Special Moments",
                "title_id": f"Momen Spesial",
                "subtitle": f"{sp_label_en} · {len(sp_items)} items",
                "count": len(sp_items),
                "expires_at": end_of_today_utc,
                "items": sp_items,
            })

    # === Tier 3: Thematic & Discovery Fill (ensure 4-6 diverse cards daily) ===
    folder_counts: Dict[str, int] = {}
    parent_buckets: Dict[str, List[Dict[str, Any]]] = {}
    primary_buckets: Dict[str, Dict[str, Any]] = {}
    fav_items_clean: List[Dict[str, Any]] = []
    vid_items_clean: List[Dict[str, Any]] = []
    fav_total = 0
    vid_total = 0
    fav_cover = None
    vid_cover = None
    for item in all_items:
        sf = str(item.get("source_folder") or "").replace("\\", "/").strip("/")
        if sf:
            folder_counts[sf] = folder_counts.get(sf, 0) + 1
        rel_p = str(item.get("relative_path") or "").replace("\\", "/").strip("/")
        parent_dir = os.path.dirname(rel_p).replace("\\", "/").strip("/")
        if parent_dir:
            parent_buckets.setdefault(parent_dir, []).append(item)
        if sf and rel_p.startswith(sf + "/"):
            rem = rel_p[len(sf) + 1:]
            parts = [p for p in rem.split("/") if p]
            if len(parts) <= 1:
                p_path = sf
                p_name = sf.rsplit("/", 1)[-1] if "/" in sf else sf
                p_exact = True
                sub_child = ""
            else:
                p_path = f"{sf}/{parts[0]}"
                p_name = parts[0]
                p_exact = False
                sub_child = parts[1] if len(parts) >= 3 else ""
            pb = primary_buckets.get(p_path)
            if pb is None:
                pb = {
                    "path": p_path,
                    "name": p_name,
                    "items": [],
                    "exact_folder": p_exact,
                    "sub_children": set(),
                }
                primary_buckets[p_path] = pb
            pb["items"].append(item)
            if sub_child:
                pb["sub_children"].add(sub_child)
        if item.get("is_favorite"):
            fav_total += 1
            fav_items_clean.append(item)
            if fav_cover is None:
                fav_cover = item
        if item.get("media_kind") == "video":
            vid_total += 1
            if not _is_screenshot_or_junk(item):
                vid_items_clean.append(item)
            if vid_cover is None:
                vid_cover = item

    # 3a. Throwback Month (> 60 days old, >= 8 quality items)
    if len(memories) < target_max and throwback_month_map:
        tb_candidates = [
            (ym, m_list)
            for ym, m_list in sorted(throwback_month_map.items())
            if len(m_list) >= 8 and f"month_recap_{ym[0]}_{ym[1]:02d}" not in used_ids
        ]
        if tb_candidates:
            _daily_rng.shuffle(tb_candidates)
            (tb_yr, tb_mo), raw_tb = tb_candidates[day_ordinal % len(tb_candidates)]
            tb_curated = _curate_moment_items(raw_tb, max_items=30, cur_month=0, cur_day=0, offset_sec=offset_sec)
            if len(tb_curated) >= 6:
                _push_memory({
                    "id": f"throwback_{tb_yr}_{tb_mo:02d}",
                    "kind": "this_month",
                    "title_en": f"{_MONTH_NAMES_EN[tb_mo]} {tb_yr}",
                    "title_id": f"Kenangan {_MONTH_NAMES_ID[tb_mo]} {tb_yr}",
                    "subtitle": f"{len(tb_curated)} moments",
                    "count": len(tb_curated),
                    "expires_at": end_of_today_utc,
                    "items": tb_curated,
                })

    # 3b. Best of [Year]
    if len(memories) < target_max and year_all_map:
        yr_candidates = [
            (yr, y_list)
            for yr, y_list in sorted(year_all_map.items())
            if len(y_list) >= 8 and f"year_in_review_{yr}" not in used_ids
        ]
        if yr_candidates:
            _daily_rng.shuffle(yr_candidates)
            best_yr, raw_yr = yr_candidates[(day_ordinal + 2) % len(yr_candidates)]
            yr_curated = _curate_moment_items(raw_yr, max_items=32, cur_month=0, cur_day=0, offset_sec=offset_sec)
            if len(yr_curated) >= 6:
                _push_memory({
                    "id": f"best_of_{best_yr}",
                    "kind": "year_in_review",
                    "title_en": f"Best of {best_yr}",
                    "title_id": f"Terbaik dari {best_yr}",
                    "subtitle": f"{len(yr_curated)} highlights",
                    "count": len(yr_curated),
                    "expires_at": end_of_today_utc,
                    "items": yr_curated,
                })

    # 3c. Album Spotlight
    if len(memories) < target_max and parent_buckets:
        album_cands = []
        for a_dir, a_items in sorted(parent_buckets.items()):
            a_clean = [it for it in a_items if _is_quality_memory_media(it)]
            if len(a_clean) >= 6:
                album_cands.append((a_dir, a_clean))
        if album_cands:
            _daily_rng.shuffle(album_cands)
            a_dir, a_raw = album_cands[(day_ordinal * 5) % len(album_cands)]
            a_name = a_dir.rsplit("/", 1)[-1] if "/" in a_dir else a_dir
            a_curated = _curate_moment_items(a_raw, max_items=28, cur_month=0, cur_day=0, offset_sec=offset_sec)
            if len(a_curated) >= 5:
                _push_memory({
                    "id": f"album_spot_{hashlib.md5(a_dir.encode('utf-8')).hexdigest()[:8]}",
                    "kind": "this_month",
                    "title_en": f"{a_name}",
                    "title_id": f"Sorotan: {a_name}",
                    "subtitle": f"{len(a_curated)} highlights",
                    "count": len(a_curated),
                    "expires_at": end_of_today_utc,
                    "items": a_curated,
                })

    # 3d. Favorites Mix / Video Highlights
    if len(memories) < target_max and len(fav_items_clean) >= 5:
        fav_curated = _curate_moment_items(fav_items_clean, max_items=28, cur_month=0, cur_day=0, offset_sec=offset_sec)
        if len(fav_curated) >= 5:
            _push_memory({
                "id": "favorites_spotlight",
                "kind": "this_month",
                "title_en": "Favorite Moments",
                "title_id": "Momen Favorit",
                "subtitle": f"{len(fav_curated)} favorites",
                "count": len(fav_curated),
                "expires_at": end_of_today_utc,
                "items": fav_curated,
            })

    if len(memories) < target_max and len(vid_items_clean) >= 5:
        vid_curated = _curate_moment_items(vid_items_clean, max_items=24, cur_month=0, cur_day=0, offset_sec=offset_sec)
        if len(vid_curated) >= 5:
            _push_memory({
                "id": "video_highlights",
                "kind": "recent_event",
                "title_en": "Video Highlights",
                "title_id": "Sorotan Video",
                "subtitle": f"{len(vid_curated)} clips",
                "count": len(vid_curated),
                "expires_at": end_of_today_utc,
                "items": vid_curated,
            })

    primary_albums = [
        {
            "path": pb["path"],
            "name": pb["name"],
            "count": len(pb["items"]),
            "cover_item": pb["items"][0],
            "latest_mtime": max((int(it.get("mtime") or 0) for it in pb["items"]), default=0),
            "exact_folder": bool(pb["exact_folder"]),
            "sub_album_count": len(pb["sub_children"]),
        }
        for pb in sorted(
            primary_buckets.values(),
            key=lambda x: (-max((int(it.get("mtime") or 0) for it in x["items"]), default=0), str(x["name"]).lower()),
        )
    ]

    folder_albums = [
        {
            "path": parent_dir,
            "name": parent_dir.rsplit("/", 1)[-1] if "/" in parent_dir else parent_dir,
            "count": len(p_items),
            "cover_item": p_items[0],
            "latest_mtime": max((int(it.get("mtime") or 0) for it in p_items), default=0),
        }
        for parent_dir, p_items in sorted(
            parent_buckets.items(),
            key=lambda kv: (-max((int(it.get("mtime") or 0) for it in kv[1]), default=0), kv[0].lower()),
        )
    ]

    album_counts = {
        "total": len(all_items),
        "favorites": fav_total,
        "favorites_cover": fav_cover,
        "videos": vid_total,
        "videos_cover": vid_cover,
        "folders": folder_counts,
        "primary_albums": primary_albums,
        "folder_albums": folder_albums,
        "locations": [
            {
                "name": loc_nm,
                "count": len(l_items),
                "cover_item": l_items[0],
            }
            for loc_nm, l_items in sorted(loc_buckets.items(), key=lambda kv: -len(kv[1]))
        ],
    }

    return {
        "configured": True,
        "local_date": now_local.strftime("%Y-%m-%d"),
        "memories": memories[:target_max],
        "album_counts": album_counts,
    }


def _build_smart_widget_mix_payload(
    storage_root: str,
    db_path: str,
    user_rec: Optional[Dict[str, Any]],
    allowed_list: List[str],
    is_admin: bool,
    source: str = "auto",
    limit: int = 120,
    local_date: Optional[str] = None,
    utc_offset_sec: Optional[int] = None,
    seed: Optional[int] = None,
) -> Dict[str, Any]:
    """Generate stratified, high-quality slideshow items across all user albums and years for the Dashboard widget."""
    clean_src = str(source or "auto").strip() or "auto"
    folder_arg = clean_src[6:] if clean_src.startswith("album:") else ""
    loc_arg = clean_src[9:] if clean_src.startswith("location:") else ""
    fav_only = (clean_src == "favorites")

    valid_folders, all_items = _collect_sorted_gallery_items(
        storage_root=storage_root,
        db_path=db_path,
        user_rec=user_rec,
        allowed_list=allowed_list,
        is_admin=is_admin,
        folder=folder_arg,
        favorite_only=fav_only,
        location=loc_arg,
        sort="newest",
        bypass_cache=False,
    )
    if not valid_folders:
        return {"configured": False, "source": clean_src, "total_pool": 0, "slides": []}

    now_local, offset_sec = _resolve_client_calendar(local_date=local_date, utc_offset_sec=utc_offset_sec)
    cur_month = now_local.month
    cur_day = now_local.day
    rng = random.Random(seed if seed is not None else int(time.time() * 1000))

    if clean_src == "timeline":
        pool = list(all_items)
        # Keep recent chronological order for explicit timeline mode
        picked_items = pool[:limit]
    else:
        non_junk = [it for it in all_items if _is_quality_memory_media(it)]
        pool = non_junk if len(non_junk) >= 10 else list(all_items)
        if not pool:
            return {"configured": True, "source": clean_src, "total_pool": 0, "slides": []}

        # Deduplicate 90s burst clusters without giving On-This-Day a score bonus
        deduped = _curate_moment_items(
            pool,
            max_items=max(limit * 4, 600),
            cur_month=0,
            cur_day=0,
            offset_sec=offset_sec,
            balance_by_year=False,
        )
        if len(deduped) < min(len(pool), limit):
            seen_d = {str(it.get("relative_path") or "") for it in deduped}
            for it in pool:
                rp = str(it.get("relative_path") or "")
                if rp not in seen_d:
                    deduped.append(it)
                    seen_d.add(rp)
                if len(deduped) >= max(limit * 3, 400):
                    break

        today_date = now_local.date()

        def _shuffle_weighted_strata(cand_list: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
            if not cand_list:
                return []
            strata: Dict[Tuple[str, str], List[Tuple[float, Dict[str, Any]]]] = {}
            for it in cand_list:
                rel_p = str(it.get("relative_path") or "")
                album_dir = os.path.dirname(rel_p).replace("\\", "/").strip("/") or str(it.get("source_folder") or "root")
                eff_ts = int(it.get("mtime") or 0)
                try:
                    ym = datetime.fromtimestamp(eff_ts + offset_sec, tz=timezone.utc).strftime("%Y-%m") if eff_ts > 0 else "0000-00"
                except Exception:
                    ym = "0000-00"
                base_score = _score_gallery_item(it, cur_month=0, cur_day=0, offset_sec=offset_sec)
                noisy_score = base_score + rng.uniform(-14.0, 14.0)
                strata.setdefault((album_dir, ym), []).append((noisy_score, it))
            b_list: List[List[Dict[str, Any]]] = []
            for s_list in strata.values():
                s_list.sort(key=lambda x: -x[0])
                b_list.append([it for _, it in s_list])
            rng.shuffle(b_list)
            out_s: List[Dict[str, Any]] = []
            ptrs_s = [0] * len(b_list)
            while len(out_s) < len(cand_list):
                progressed = False
                for bi, b_items in enumerate(b_list):
                    if ptrs_s[bi] < len(b_items):
                        out_s.append(b_items[ptrs_s[bi]])
                        ptrs_s[bi] += 1
                        progressed = True
                if not progressed:
                    break
            return out_s

        if clean_src == "auto" and len(deduped) >= 12:
            deep_raw: List[Dict[str, Any]] = []
            recent_raw: List[Dict[str, Any]] = []
            fav_raw: List[Dict[str, Any]] = []
            otd_raw: List[Dict[str, Any]] = []

            for it in deduped:
                eff_ts = int(it.get("mtime") or 0)
                age_days = 9999
                is_otd_win = False
                if eff_ts > 0:
                    try:
                        dt = datetime.fromtimestamp(eff_ts + offset_sec, tz=timezone.utc)
                        age_days = (today_date - dt.date()).days
                        if dt.year < now_local.year:
                            ref_past = datetime(dt.year, cur_month, min(cur_day, calendar.monthrange(dt.year, cur_month)[1]), tzinfo=timezone.utc).date()
                            is_otd_win = abs((ref_past - dt.date()).days) <= 3
                    except Exception:
                        pass
                if is_otd_win:
                    otd_raw.append(it)
                if it.get("is_favorite"):
                    fav_raw.append(it)
                if 0 <= age_days <= 90:
                    recent_raw.append(it)
                else:
                    deep_raw.append(it)

            b_deep = _shuffle_weighted_strata(deep_raw or deduped)
            b_recent = _shuffle_weighted_strata(recent_raw)
            b_fav = _shuffle_weighted_strata(fav_raw)
            b_otd = _shuffle_weighted_strata(otd_raw)

            q_otd = max(1, int(round(limit * 0.15))) if b_otd else 0
            q_fav = int(round(limit * 0.18)) if b_fav else 0
            q_recent = int(round(limit * 0.25)) if b_recent else 0
            q_deep = max(1, limit - q_otd - q_fav - q_recent)

            raw_candidates: List[Dict[str, Any]] = []
            seen_out: Set[str] = set()

            def _take_from(src_list: List[Dict[str, Any]], cap: int) -> None:
                taken = 0
                for cand in src_list:
                    if taken >= cap or len(raw_candidates) >= limit * 2:
                        break
                    rp = str(cand.get("relative_path") or "")
                    if rp and rp not in seen_out:
                        seen_out.add(rp)
                        raw_candidates.append(cand)
                        taken += 1

            _take_from(b_deep, q_deep)
            _take_from(b_recent, q_recent)
            _take_from(b_fav, q_fav)
            _take_from(b_otd, q_otd)
            for spill in (b_deep, b_recent, b_fav, _shuffle_weighted_strata(deduped)):
                _take_from(spill, limit)

            # Apply anti-clumping spacing (minimum 4 slides apart for same day OR same album)
            rng.shuffle(raw_candidates)
            picked_items = []
            deferred = list(raw_candidates)
            recent_days_win: List[str] = []
            recent_dirs_win: List[str] = []
            while deferred and len(picked_items) < limit:
                chosen_idx = 0
                for idx_c, cand in enumerate(deferred):
                    rp_c = str(cand.get("relative_path") or "")
                    dir_c = os.path.dirname(rp_c).replace("\\", "/").strip("/")
                    ts_c = int(cand.get("mtime") or 0)
                    day_c = ""
                    if ts_c > 0:
                        try:
                            day_c = datetime.fromtimestamp(ts_c + offset_sec, tz=timezone.utc).strftime("%Y-%m-%d")
                        except Exception:
                            day_c = ""
                    if (not day_c or day_c not in recent_days_win) and (not dir_c or dir_c not in recent_dirs_win):
                        chosen_idx = idx_c
                        break
                picked_c = deferred.pop(chosen_idx)
                picked_items.append(picked_c)
                rp_p = str(picked_c.get("relative_path") or "")
                dir_p = os.path.dirname(rp_p).replace("\\", "/").strip("/")
                ts_p = int(picked_c.get("mtime") or 0)
                day_p = ""
                if ts_p > 0:
                    try:
                        day_p = datetime.fromtimestamp(ts_p + offset_sec, tz=timezone.utc).strftime("%Y-%m-%d")
                    except Exception:
                        day_p = ""
                recent_days_win = (recent_days_win + [day_p])[-4:]
                recent_dirs_win = (recent_dirs_win + [dir_p])[-4:]
        else:
            picked_items = _shuffle_weighted_strata(deduped)[:limit]

    slides: List[Dict[str, Any]] = []
    for it in picked_items:
        rel_p = str(it.get("relative_path") or "")
        parent_name = os.path.dirname(rel_p).replace("\\", "/").strip("/").rsplit("/", 1)[-1]
        eff_ts = int(it.get("mtime") or 0)
        yr_str = ""
        is_otd = False
        if eff_ts > 0:
            try:
                dt = datetime.fromtimestamp(eff_ts + offset_sec, tz=timezone.utc)
                yr_str = str(dt.year)
                is_otd = (dt.year < now_local.year and dt.month == cur_month and dt.day == cur_day)
            except Exception:
                pass
        loc_nm = str(it.get("location_name") or "").strip()
        if loc_nm.startswith("Area "):
            loc_nm = ""
        if is_otd:
            title_en = f"On This Day {yr_str}".strip()
            title_id = f"Hari Ini di {yr_str}".strip()
        elif loc_nm:
            title_en = loc_nm
            title_id = loc_nm
        elif it.get("is_favorite"):
            title_en = f"Favorite, {yr_str}" if yr_str else "Favorite"
            title_id = f"Favorit, {yr_str}" if yr_str else "Favorit"
        elif parent_name:
            title_en = f"{parent_name}, {yr_str}" if yr_str else parent_name
            title_id = title_en
        else:
            title_en = yr_str or "Gallery"
            title_id = yr_str or "Galeri"

        slides.append({
            "item": it,
            "title_en": title_en,
            "title_id": title_id,
            "total_pool": len(pool),
        })

    return {
        "configured": True,
        "source": clean_src,
        "total_pool": len(pool),
        "slides": slides,
    }


@router.get("/gallery/memories")
def get_gallery_memories(
    folder: Optional[str] = Query(default=""),
    refresh: bool = Query(default=False),
    local_date: Optional[str] = Query(default=None),
    utc_offset_sec: Optional[int] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Mengambil koleksi kenangan musiman & berbatas tanggal berbasis metadata EXIF/GPS/waktu."""
    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(current_user, None, None)
    db_path = _db_path()
    user_rec = _resolve_caller_user_record(current_user, eff_user, db_path=db_path)
    storage_root = _storage_dir()
    return _build_gallery_memories_payload(
        storage_root=storage_root,
        db_path=db_path,
        user_rec=user_rec,
        allowed_list=allowed_list,
        is_admin=is_admin,
        folder=folder,
        bypass_cache=bool(refresh),
        local_date=local_date,
        utc_offset_sec=utc_offset_sec,
    )


@router.get("/gallery/widget-mix")
def get_gallery_widget_mix(
    source: str = Query(default="auto"),
    limit: int = Query(default=120, ge=10, le=200),
    local_date: Optional[str] = Query(default=None),
    utc_offset_sec: Optional[int] = Query(default=None),
    seed: Optional[int] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Fetch smart, stratified photo/video slideshow items across all user albums for the Dashboard widget."""
    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(current_user, None, None)
    db_path = _db_path()
    user_rec = _resolve_caller_user_record(current_user, eff_user, db_path=db_path)
    storage_root = _storage_dir()
    return _build_smart_widget_mix_payload(
        storage_root=storage_root,
        db_path=db_path,
        user_rec=user_rec,
        allowed_list=allowed_list,
        is_admin=is_admin,
        source=source,
        limit=int(limit),
        local_date=local_date,
        utc_offset_sec=utc_offset_sec,
        seed=seed,
    )


_ZIP_STORED_EXTS = {
    ".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".gif",
    ".mp4", ".mov", ".m4v", ".mkv", ".mp3", ".m4a",
}


def _extract_jpeg_info_pure(abs_path: str) -> Dict[str, Any]:
    """Pure-Python JPEG APP1 EXIF + SOF0..SOF15 parser with bounded reads."""
    out: Dict[str, Any] = {}
    try:
        with open(abs_path, "rb") as fp:
            head = fp.read(131072)
        if not head.startswith(b"\xff\xd8"):
            return out
        pos = 2
        n = len(head)
        while pos + 4 <= n:
            if head[pos] != 0xFF:
                break
            marker = head[pos + 1]
            if marker in (0xD8, 0xD9, 0xDA):
                break
            seg_len = struct.unpack(">H", head[pos + 2: pos + 4])[0]
            seg_start = pos + 4
            seg_end = seg_start + max(0, seg_len - 2)
            if seg_len < 2 or seg_end > n:
                break
            if marker == 0xE1 and head[seg_start: seg_start + 6] == b"Exif\x00\x00":
                tiff = head[seg_start + 6: seg_end]
                if len(tiff) >= 8:
                    endian = "<" if tiff[:2] == b"II" else (">" if tiff[:2] == b"MM" else "")
                    if endian:
                        ifd0_off = struct.unpack(endian + "I", tiff[4:8])[0]

                        def _read_ifd_full(off: int) -> Dict[int, Any]:
                            tags: Dict[int, Any] = {}
                            if off + 2 > len(tiff):
                                return tags
                            cnt = struct.unpack(endian + "H", tiff[off: off + 2])[0]
                            for i in range(min(cnt, 256)):
                                ent_off = off + 2 + i * 12
                                if ent_off + 12 > len(tiff):
                                    break
                                tag_id, typ, count = struct.unpack(endian + "HHI", tiff[ent_off: ent_off + 8])
                                val_bytes = tiff[ent_off + 8: ent_off + 12]
                                if typ == 2 and count > 0:
                                    if count <= 4:
                                        raw_s = val_bytes[:count]
                                    else:
                                        str_off = struct.unpack(endian + "I", val_bytes)[0]
                                        if str_off + count > len(tiff):
                                            continue
                                        raw_s = tiff[str_off: str_off + count]
                                    tags[tag_id] = raw_s.split(b"\x00", 1)[0].decode("ascii", errors="ignore").strip()
                                elif typ == 3 and count >= 1:
                                    tags[tag_id] = struct.unpack(endian + "H", val_bytes[:2])[0]
                                elif typ == 4 and count >= 1:
                                    tags[tag_id] = struct.unpack(endian + "I", val_bytes)[0]
                                elif typ in (5, 10) and count >= 1:
                                    r_off = struct.unpack(endian + "I", val_bytes)[0]
                                    if r_off + 8 <= len(tiff):
                                        fmt = "II" if typ == 5 else "ii"
                                        num, den = struct.unpack(endian + fmt, tiff[r_off: r_off + 8])
                                        tags[tag_id] = (num, den)
                            return tags

                        ifd0 = _read_ifd_full(ifd0_off)
                        if ifd0.get(0x010F):
                            out["camera_make"] = str(ifd0[0x010F])
                        if ifd0.get(0x0110):
                            out["camera_model"] = str(ifd0[0x0110])
                        if isinstance(ifd0.get(0x0132), str):
                            ts = _parse_exif_datetime_str(ifd0[0x0132])
                            if ts:
                                out["taken_at"] = ts
                        if isinstance(ifd0.get(0x8769), int):
                            exif_ifd = _read_ifd_full(int(ifd0[0x8769]))
                            for t_tag in (0x9003, 0x9004):
                                if isinstance(exif_ifd.get(t_tag), str):
                                    ts = _parse_exif_datetime_str(exif_ifd[t_tag])
                                    if ts:
                                        out["taken_at"] = ts
                                        break
                            if exif_ifd.get(0xA434):
                                out["lens_model"] = str(exif_ifd[0xA434])
                            if isinstance(exif_ifd.get(0x8827), int):
                                out["iso"] = int(exif_ifd[0x8827])
                            if isinstance(exif_ifd.get(0x829D), tuple):
                                num, den = exif_ifd[0x829D]
                                if den:
                                    out["f_number"] = round(num / den, 1)
                            if isinstance(exif_ifd.get(0x829A), tuple):
                                num, den = exif_ifd[0x829A]
                                if den and num > 0:
                                    if num < den:
                                        out["exposure_time"] = f"1/{max(1, round(den / num))}"
                                    else:
                                        out["exposure_time"] = f"{round(num / den, 2)}s"
                            if isinstance(exif_ifd.get(0x920A), tuple):
                                num, den = exif_ifd[0x920A]
                                if den:
                                    out["focal_length"] = round(num / den, 1)
            elif 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                if seg_start + 5 <= seg_end:
                    h, w = struct.unpack(">HH", head[seg_start + 1: seg_start + 5])
                    if w > 0 and h > 0:
                        out["width"] = int(w)
                        out["height"] = int(h)
            pos = seg_end
    except Exception:
        pass
    return out


def _extract_png_info_pure(abs_path: str) -> Dict[str, Any]:
    """Pure-Python PNG IHDR dimension parser."""
    try:
        with open(abs_path, "rb") as fp:
            head = fp.read(24)
        if len(head) == 24 and head[:8] == b"\x89PNG\r\n\x1a\n" and head[12:16] == b"IHDR":
            w, h = struct.unpack(">II", head[16:24])
            if w > 0 and h > 0:
                return {"width": int(w), "height": int(h)}
    except Exception:
        pass
    return {}


def _extract_mp4_info_pure(abs_path: str) -> Dict[str, Any]:
    """Pure-Python MP4/MOV moov->mvhd & trak->tkhd parser for duration, dimensions, and creation_time."""
    out: Dict[str, Any] = {}
    try:
        file_size = os.path.getsize(abs_path)
        if file_size < 16:
            return out
        with open(abs_path, "rb") as fp:
            def _iter_boxes(start: int, end: int):
                pos = start
                count = 0
                while pos + 8 <= end and count < 1024:
                    count += 1
                    fp.seek(pos)
                    hdr = fp.read(8)
                    if len(hdr) < 8:
                        break
                    box_size, box_type = struct.unpack(">I4s", hdr)
                    hdr_len = 8
                    if box_size == 1:
                        ext_hdr = fp.read(8)
                        if len(ext_hdr) < 8:
                            break
                        box_size = struct.unpack(">Q", ext_hdr)[0]
                        hdr_len = 16
                    elif box_size == 0:
                        box_size = end - pos
                    if box_size < hdr_len:
                        break
                    yield box_type, pos + hdr_len, min(end, pos + box_size)
                    pos += box_size

            for btype, m_start, m_end in _iter_boxes(0, file_size):
                if btype != b"moov":
                    continue
                for sub_type, s_start, s_end in _iter_boxes(m_start, m_end):
                    if sub_type == b"mvhd" and s_end - s_start >= 20:
                        fp.seek(s_start)
                        ver = fp.read(4)[0]
                        if ver == 0 and s_end - s_start >= 20:
                            c_ts, _, timescale, duration = struct.unpack(">IIII", fp.read(16))
                        elif ver == 1 and s_end - s_start >= 32:
                            c_ts, _, timescale, duration = struct.unpack(">QQIQ", fp.read(28))
                        else:
                            continue
                        if timescale > 0 and duration > 0:
                            out["duration_sec"] = round(duration / timescale, 2)
                        unix_ts = int(c_ts) - 2082844800
                        if 631152000 <= unix_ts <= int(time.time()) + 86400:
                            out["taken_at"] = unix_ts
                    elif sub_type == b"trak":
                        for t_type, t_start, t_end in _iter_boxes(s_start, s_end):
                            if t_type == b"tkhd" and t_end - t_start >= 84:
                                fp.seek(t_start)
                                ver = fp.read(4)[0]
                                wh_off = t_start + (76 if ver == 0 else 88)
                                if wh_off + 8 <= t_end:
                                    fp.seek(wh_off)
                                    raw_w, raw_h = struct.unpack(">II", fp.read(8))
                                    w = raw_w >> 16
                                    h = raw_h >> 16
                                    if w > 0 and h > 0 and "width" not in out:
                                        out["width"] = int(w)
                                        out["height"] = int(h)
                break
    except Exception:
        pass
    return out


def _extract_media_info_details(abs_path: str, ext: str, is_dir: bool) -> Dict[str, Any]:
    """Mengekstrak dimensi, durasi, dan metadata EXIF secara aman (pure-Python + Pillow/ffprobe opsional)."""
    info: Dict[str, Any] = {
        "width": None,
        "height": None,
        "duration_sec": None,
        "camera_make": None,
        "camera_model": None,
        "lens_model": None,
        "iso": None,
        "f_number": None,
        "exposure_time": None,
        "focal_length": None,
        "video_codec": None,
        "taken_at": None,
    }
    if is_dir:
        return info

    ext_low = str(ext or "").lower()
    if ext_low in (".jpg", ".jpeg"):
        info.update({k: v for k, v in _extract_jpeg_info_pure(abs_path).items() if v is not None})
    elif ext_low == ".png":
        info.update({k: v for k, v in _extract_png_info_pure(abs_path).items() if v is not None})
    elif ext_low in (".mp4", ".m4v", ".mov", ".3gp", ".3g2"):
        info.update({k: v for k, v in _extract_mp4_info_pure(abs_path).items() if v is not None})

    if ext_low in _GALLERY_IMAGE_EXTS:
        try:
            from PIL import Image
            with Image.open(abs_path) as im:
                if not info["width"] or not info["height"]:
                    info["width"], info["height"] = int(im.size[0]), int(im.size[1])
                exif = im.getexif()
                if exif:
                    if not info["camera_make"] and exif.get(271):
                        info["camera_make"] = str(exif.get(271)).strip()
                    if not info["camera_model"] and exif.get(272):
                        info["camera_model"] = str(exif.get(272)).strip()
                    try:
                        exif_ifd = exif.get_ifd(0x8769)
                        if exif_ifd:
                            if not info["lens_model"] and exif_ifd.get(42036):
                                info["lens_model"] = str(exif_ifd.get(42036)).strip()
                            if info["iso"] is None and exif_ifd.get(34855):
                                info["iso"] = int(exif_ifd.get(34855))
                            if info["taken_at"] is None and exif_ifd.get(36867):
                                ts = _parse_exif_datetime_str(exif_ifd.get(36867))
                                if ts:
                                    info["taken_at"] = ts
                    except Exception:
                        pass
        except Exception:
            pass
    elif ext_low in _GALLERY_VIDEO_EXTS:
        ffprobe_bin = shutil.which("ffprobe")
        if ffprobe_bin:
            try:
                proc = subprocess.run(
                    [
                        ffprobe_bin,
                        "-v", "quiet",
                        "-print_format", "json",
                        "-show_entries", "format=duration:stream=width,height,codec_name:format_tags=creation_time",
                        abs_path,
                    ],
                    capture_output=True,
                    text=True,
                    timeout=2.0,
                )
                if proc.returncode == 0 and proc.stdout:
                    meta = json.loads(proc.stdout)
                    fmt = meta.get("format") or {}
                    if info["duration_sec"] is None and fmt.get("duration"):
                        try:
                            info["duration_sec"] = round(float(fmt["duration"]), 2)
                        except Exception:
                            pass
                    for st in (meta.get("streams") or []):
                        if info["width"] is None and st.get("width") and st.get("height"):
                            info["width"] = int(st["width"])
                            info["height"] = int(st["height"])
                        if info["video_codec"] is None and st.get("codec_name"):
                            info["video_codec"] = str(st["codec_name"])
            except Exception:
                pass
    return info


def _build_storage_info_payload(
    storage_root: str,
    db_path: str,
    user_rec: Optional[Dict[str, Any]],
    allowed_list: List[str],
    is_admin: bool,
    raw_path: str,
) -> Dict[str, Any]:
    canonical_rel, target_abs = _resolve_storage_or_400(storage_root, raw_path)
    if not canonical_rel:
        raise HTTPException(status_code=400, detail="Path tidak boleh kosong.")
    if canonical_rel.startswith(".trash/") and not _can_access_trash_entry(storage_root, canonical_rel, str((user_rec or {}).get("username") or ""), is_admin):
        raise HTTPException(status_code=403, detail="Tidak diizinkan mengakses info item Trash milik pengguna lain.")
    perm = resolve_effective_path_permission(canonical_rel, user_rec, allowed_list, is_admin, db_path=db_path)
    if perm["level"] == "none":
        raise HTTPException(status_code=403, detail="Tidak diizinkan mengakses berkas atau folder ini.")
    if not os.path.exists(target_abs):
        raise HTTPException(status_code=404, detail="Berkas atau folder tidak ditemukan.")

    is_dir = os.path.isdir(target_abs)
    st = os.stat(target_abs)
    ext = "" if is_dir else os.path.splitext(target_abs)[1].lower()
    details = _extract_media_info_details(target_abs, ext, is_dir)
    lat: Optional[float] = None
    lon: Optional[float] = None
    location_name: Optional[str] = None
    if not is_dir and (ext in _GALLERY_IMAGE_EXTS or ext in _GALLERY_VIDEO_EXTS):
        lat, lon, location_name = _resolve_media_location(target_abs, ext in _GALLERY_VIDEO_EXTS)
    uid = user_rec.get("id") if user_rec else None
    fav_paths = get_user_favorite_paths(uid, db_path=db_path)
    folder = os.path.dirname(canonical_rel).replace("\\", "/").strip("/")
    media_kind = (
        "dir" if is_dir else (
            "video" if ext in _GALLERY_VIDEO_EXTS else (
                "image" if ext in _GALLERY_IMAGE_EXTS else "file"
            )
        )
    )
    dir_total_size = 0
    dir_file_count = 0
    dir_folder_count = 0
    dir_stats_truncated = False
    if is_dir:
        dir_total_size, dir_file_count, dir_folder_count, dir_stats_truncated = _calc_dir_info_bounded(target_abs)

    return {
        "name": os.path.basename(target_abs),
        "relative_path": canonical_rel,
        "folder": folder,
        "is_dir": is_dir,
        "size": dir_total_size if is_dir else int(st.st_size),
        "total_size": dir_total_size if is_dir else int(st.st_size),
        "file_count": dir_file_count if is_dir else None,
        "folder_count": dir_folder_count if is_dir else None,
        "stats_truncated": dir_stats_truncated if is_dir else False,
        "mtime": int(st.st_mtime),
        "ctime": int(st.st_ctime),
        "fs_mtime": int(st.st_mtime),
        "permission_level": perm.get("level"),
        "taken_at": details.get("taken_at"),
        "extension": ext,
        "mime_type": "inode/directory" if is_dir else _guess_media_mime(target_abs),
        "media_kind": media_kind,
        "is_favorite": (not is_dir) and (canonical_rel in fav_paths),
        "width": details.get("width"),
        "height": details.get("height"),
        "duration_sec": details.get("duration_sec"),
        "camera_make": details.get("camera_make"),
        "camera_model": details.get("camera_model"),
        "lens_model": details.get("lens_model"),
        "iso": details.get("iso"),
        "f_number": details.get("f_number"),
        "exposure_time": details.get("exposure_time"),
        "focal_length": details.get("focal_length"),
        "video_codec": details.get("video_codec"),
        "lat": lat,
        "lon": lon,
        "location_name": location_name,
    }


@router.get("/info")
def get_storage_info_endpoint(
    path: str = Query(...),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Mengambil metadata detail berkas/media (EXIF, dimensi, durasi, ukuran, folder, favorit)."""
    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(current_user, None, None)
    db_path = _db_path()
    user_rec = _resolve_caller_user_record(current_user, eff_user, db_path=db_path)
    storage_root = _storage_dir()
    return _build_storage_info_payload(
        storage_root=storage_root,
        db_path=db_path,
        user_rec=user_rec,
        allowed_list=allowed_list,
        is_admin=is_admin,
        raw_path=path,
    )


def _build_batch_zip_spooled(
    storage_root: str,
    db_path: str,
    user_rec: Optional[Dict[str, Any]],
    allowed_list: List[str],
    is_admin: bool,
    raw_paths: List[str],
):
    """Memvalidasi ACL/traversal dan mengarsipkan hingga 200 berkas menjadi SpooledTemporaryFile ZIP."""
    unique_raw = list(dict.fromkeys(str(p).strip() for p in (raw_paths or []) if str(p or "").strip()))
    if not unique_raw:
        raise HTTPException(status_code=400, detail="Daftar path tidak boleh kosong.")
    if len(unique_raw) > 200:
        raise HTTPException(status_code=400, detail="Maksimal 200 berkas per unduhan ZIP.")

    resolved_files: List[Tuple[str, str]] = []
    for raw_p in unique_raw:
        canonical_rel, target_abs = _resolve_storage_or_400(storage_root, raw_p)
        if not canonical_rel:
            raise HTTPException(status_code=400, detail="Path tidak boleh kosong.")
        if canonical_rel.startswith(".trash/") and not _can_access_trash_entry(storage_root, canonical_rel, str((user_rec or {}).get("username") or ""), is_admin):
            raise HTTPException(status_code=403, detail="Tidak diizinkan mengunduh item Trash milik pengguna lain.")
        perm = resolve_effective_path_permission(canonical_rel, user_rec, allowed_list, is_admin, db_path=db_path)
        if perm["level"] == "none":
            raise HTTPException(status_code=403, detail=f"Tidak diizinkan mengunduh '{canonical_rel}'.")
        if os.path.isfile(target_abs):
            resolved_files.append((canonical_rel, target_abs))

    if not resolved_files:
        raise HTTPException(status_code=400, detail="Tidak ada berkas valid untuk diunduh.")

    spool = tempfile.SpooledTemporaryFile(max_size=16 * 1024 * 1024)
    used_lower: Set[str] = set()
    try:
        with zipfile.ZipFile(spool, mode="w", allowZip64=True) as zf:
            for _, target_abs in resolved_files:
                base = os.path.basename(target_abs).replace("\\", "/").replace("..", "").strip("/") or "file"
                stem, ext = os.path.splitext(base)
                arcname = base
                idx = 1
                while arcname.lower() in used_lower:
                    arcname = f"{stem} ({idx}){ext}"
                    idx += 1
                used_lower.add(arcname.lower())
                comp = zipfile.ZIP_STORED if ext.lower() in _ZIP_STORED_EXTS else zipfile.ZIP_DEFLATED
                zf.write(target_abs, arcname=arcname, compress_type=comp)
    except Exception:
        spool.close()
        raise
    spool.seek(0)
    return spool


@router.post("/download-zip")
def download_batch_zip_endpoint(
    req: BatchDownloadRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Mengunduh beberapa berkas sekaligus sebagai arsip ZIP yang aman dari Zip-Slip."""
    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(current_user, None, None)
    db_path = _db_path()
    user_rec = _resolve_caller_user_record(current_user, eff_user, db_path=db_path)
    storage_root = _storage_dir()
    spool = _build_batch_zip_spooled(
        storage_root=storage_root,
        db_path=db_path,
        user_rec=user_rec,
        allowed_list=allowed_list,
        is_admin=is_admin,
        raw_paths=getattr(req, "paths", None) or [],
    )

    def _zip_streamer():
        try:
            while True:
                chunk = spool.read(65536)
                if not chunk:
                    break
                yield chunk
        finally:
            spool.close()

    return StreamingResponse(
        _zip_streamer(),
        media_type="application/zip",
        headers={
            "Content-Disposition": build_content_disposition("attachment", "myserver-media.zip"),
            "X-Content-Type-Options": "nosniff",
        },
    )


# ─────────────────────────────────────────────────────────────────────────────
# Background ZIP Extract & Compress Engine (v2.4.0 — Pure Python stdlib zipfile)
# ─────────────────────────────────────────────────────────────────────────────
_ARCHIVE_EXECUTOR = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="archive-job")
_ARCHIVE_JOBS_LOCK = threading.Lock()
_ARCHIVE_JOBS: Dict[str, Dict[str, Any]] = {}
ARCHIVE_MAX_EXTRACT_BYTES = 50 * 1024 * 1024 * 1024  # 50 GB safety cap
ARCHIVE_MAX_FILES = 50_000
ARCHIVE_MIN_FREE_BYTES = 128 * 1024 * 1024  # keep at least 128 MB free


def _prune_archive_jobs_locked() -> None:
    now_ts = time.time()
    stale = [
        jid for jid, rec in _ARCHIVE_JOBS.items()
        if rec.get("status") in ("done", "error") and (now_ts - float(rec.get("updated_at") or 0)) > 1800.0
    ]
    for jid in stale:
        _ARCHIVE_JOBS.pop(jid, None)
    if len(_ARCHIVE_JOBS) > 100:
        ordered = sorted(_ARCHIVE_JOBS.items(), key=lambda kv: float(kv[1].get("created_at") or 0))
        for jid, _ in ordered[: len(_ARCHIVE_JOBS) - 100]:
            _ARCHIVE_JOBS.pop(jid, None)


def _create_archive_job(owner: str, op: str, source_path: str, target_path: str = "") -> Dict[str, Any]:
    now_ts = time.time()
    job_id = uuid.uuid4().hex[:16]
    rec: Dict[str, Any] = {
        "job_id": job_id,
        "owner": str(owner or ""),
        "op": op,
        "source_path": source_path,
        "target_path": target_path,
        "status": "queued",
        "progress": 0,
        "processed_files": 0,
        "total_files": 0,
        "processed_bytes": 0,
        "total_bytes": 0,
        "message": "Queued",
        "error": None,
        "created_at": now_ts,
        "updated_at": now_ts,
    }
    with _ARCHIVE_JOBS_LOCK:
        _prune_archive_jobs_locked()
        _ARCHIVE_JOBS[job_id] = rec
    return dict(rec)


def _update_archive_job(job_id: str, **fields: Any) -> None:
    with _ARCHIVE_JOBS_LOCK:
        rec = _ARCHIVE_JOBS.get(job_id)
        if not rec:
            return
        rec.update(fields)
        rec["updated_at"] = time.time()


def _validate_zip_member_safe(dest_root_real: str, info: zipfile.ZipInfo) -> str:
    """Memvalidasi satu entri ZIP terhadap Zip-Slip, path absolut, drive letter, dan symlink."""
    raw_name = str(info.filename or "").replace("\\", "/")
    if not raw_name or raw_name.startswith("/") or raw_name.startswith("~"):
        raise ValueError(f"Path arsip tidak aman: {raw_name}")
    parts = [p for p in raw_name.split("/") if p not in ("", ".")]
    if not parts:
        return dest_root_real
    if any(p == ".." or ":" in p for p in parts):
        raise ValueError(f"Path traversal terdeteksi di arsip: {raw_name}")
    mode_bits = (int(info.external_attr or 0) >> 16) & 0o170000
    if mode_bits == 0o120000:
        raise ValueError(f"Symlink di dalam arsip ditolak demi keamanan: {raw_name}")
    candidate = os.path.realpath(os.path.join(dest_root_real, *parts))
    if os.path.commonpath([dest_root_real, candidate]) != dest_root_real:
        raise ValueError(f"Zip-Slip terdeteksi: {raw_name}")
    return candidate


def _run_extract_zip_job(
    job_id: str,
    storage_root: str,
    src_abs: str,
    dest_parent_abs: str,
    mode: str,
    stem: str,
    password: Optional[str],
    owner: str,
    src_rel: str,
) -> None:
    _update_archive_job(job_id, status="running", progress=1, message="Inspecting archive...")
    pwd_bytes = password.encode("utf-8") if password else None
    try:
        if not os.path.isfile(src_abs) or not zipfile.is_zipfile(src_abs):
            raise ValueError("Berkas bukan arsip ZIP yang valid.")
        compressed_size = max(1, int(os.path.getsize(src_abs)))
        with zipfile.ZipFile(src_abs, "r") as zf:
            infos = zf.infolist()
            if len(infos) > ARCHIVE_MAX_FILES:
                raise ValueError(f"Arsip melebihi batas maksimum {ARCHIVE_MAX_FILES} berkas.")
            total_uncompressed = sum(max(0, int(i.file_size or 0)) for i in infos)
            if total_uncompressed > ARCHIVE_MAX_EXTRACT_BYTES:
                raise ValueError("Ukuran hasil ekstrak melebihi batas keamanan 50 GB.")
            if total_uncompressed > 500 * 1024 * 1024 and (total_uncompressed / float(compressed_size)) > 100.0:
                raise ValueError("Rasio kompresi mencurigakan (potensi Zip-Bomb ditolak).")

            try:
                free_bytes = int(shutil.disk_usage(dest_parent_abs).free)
                if free_bytes < (total_uncompressed + ARCHIVE_MIN_FREE_BYTES):
                    raise ValueError("Ruang kosong disk tidak mencukupi untuk mengekstrak arsip ini.")
            except OSError:
                pass

            if mode == "folder":
                with _UPLOAD_RENAME_LOCK:
                    _, dest_root_abs, _ = resolve_non_colliding_target(dest_parent_abs, stem or "Extracted")
                    os.makedirs(dest_root_abs, exist_ok=True)
            else:
                dest_root_abs = dest_parent_abs
                os.makedirs(dest_root_abs, exist_ok=True)

            dest_root_real = os.path.realpath(dest_root_abs)
            target_rel = os.path.relpath(dest_root_abs, storage_root).replace("\\", "/")
            if target_rel == ".":
                target_rel = ""

            # Pre-validate ALL entries before writing a single byte
            validated: List[Tuple[zipfile.ZipInfo, str]] = []
            for info in infos:
                target_file = _validate_zip_member_safe(dest_root_real, info)
                validated.append((info, target_file))

            file_entries = [(i, p) for i, p in validated if not i.is_dir()]
            _update_archive_job(
                job_id,
                target_path=target_rel,
                total_files=len(file_entries),
                total_bytes=total_uncompressed,
                message=f"Extracting {len(file_entries)} files...",
            )

            processed_files = 0
            processed_bytes = 0
            for info, target_file in validated:
                if info.is_dir():
                    os.makedirs(target_file, exist_ok=True)
                    continue
                parent_dir = os.path.dirname(target_file)
                os.makedirs(parent_dir, exist_ok=True)
                out_path = target_file
                if mode == "here" and os.path.exists(out_path):
                    with _UPLOAD_RENAME_LOCK:
                        _, out_path, _ = resolve_non_colliding_target(parent_dir, os.path.basename(target_file))
                try:
                    with zf.open(info, "r", pwd=pwd_bytes) as src_fp, open(out_path, "wb") as dst_fp:
                        while True:
                            chunk = src_fp.read(65536)
                            if not chunk:
                                break
                            dst_fp.write(chunk)
                            processed_bytes += len(chunk)
                            if processed_bytes > ARCHIVE_MAX_EXTRACT_BYTES:
                                raise ValueError("Ukuran hasil ekstrak melebihi batas keamanan.")
                except RuntimeError as rt_err:
                    msg_low = str(rt_err).lower()
                    if "password" in msg_low or "encrypted" in msg_low:
                        raise ValueError("Arsip ZIP dilindungi password atau password salah.")
                    raise
                processed_files += 1
                pct = 99
                if total_uncompressed > 0:
                    pct = min(99, max(1, int(round((processed_bytes * 100.0) / float(total_uncompressed)))))
                elif len(file_entries) > 0:
                    pct = min(99, max(1, int(round((processed_files * 100.0) / float(len(file_entries))))))
                _update_archive_job(
                    job_id,
                    processed_files=processed_files,
                    processed_bytes=processed_bytes,
                    progress=pct,
                )

        with _GALLERY_SCAN_CACHE_LOCK:
            _GALLERY_SCAN_CACHE.clear()
        try:
            log_activity(
                None,
                None,
                "STORAGE_ARCHIVE_EXTRACT",
                f"User '{owner or 'anonymous'}' mengekstrak '{src_rel}' ke '{target_rel or '/'}'",
                {"source": src_rel, "target": target_rel, "files": processed_files},
            )
        except Exception:
            pass
        _update_archive_job(
            job_id,
            status="done",
            progress=100,
            processed_files=processed_files,
            processed_bytes=processed_bytes,
            message=f"Extracted {processed_files} files",
        )
    except Exception as exc:
        _update_archive_job(job_id, status="error", error=str(exc), message=str(exc))


def _run_compress_zip_job(
    job_id: str,
    storage_root: str,
    src_pairs: List[Tuple[str, str]],
    dest_parent_abs: str,
    zip_filename: str,
    owner: str,
) -> None:
    _update_archive_job(job_id, status="running", progress=1, message="Scanning files...")
    tmp_zip = ""
    try:
        file_list: List[Tuple[str, str, int]] = []
        total_bytes = 0
        for rel_p, abs_p in src_pairs:
            base_name = os.path.basename(abs_p.rstrip("/\\"))
            if os.path.isfile(abs_p):
                sz = int(os.path.getsize(abs_p))
                file_list.append((abs_p, base_name, sz))
                total_bytes += sz
            elif os.path.isdir(abs_p):
                for dirpath, dirnames, filenames in os.walk(abs_p):
                    dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in {".myserver_thumbs", "@eaDir", "#recycle"}]
                    for fn in filenames:
                        full_f = os.path.join(dirpath, fn)
                        if os.path.islink(full_f):
                            continue
                        try:
                            sz = int(os.path.getsize(full_f))
                        except OSError:
                            continue
                        rel_inside = os.path.relpath(full_f, os.path.dirname(abs_p)).replace("\\", "/")
                        file_list.append((full_f, rel_inside, sz))
                        total_bytes += sz
                        if len(file_list) > ARCHIVE_MAX_FILES:
                            raise ValueError(f"Jumlah berkas melebihi batas maksimum {ARCHIVE_MAX_FILES}.")

        try:
            free_bytes = int(shutil.disk_usage(dest_parent_abs).free)
            if free_bytes < (total_bytes + ARCHIVE_MIN_FREE_BYTES):
                raise ValueError("Ruang kosong disk tidak mencukupi untuk membuat arsip ZIP.")
        except OSError:
            pass

        with _UPLOAD_RENAME_LOCK:
            _, out_zip_abs, _ = resolve_non_colliding_target(dest_parent_abs, zip_filename)
            tmp_zip = f"{out_zip_abs}.tmp.{uuid.uuid4().hex[:6]}"

        target_rel = os.path.relpath(out_zip_abs, storage_root).replace("\\", "/")
        _update_archive_job(
            job_id,
            target_path=target_rel,
            total_files=len(file_list),
            total_bytes=total_bytes,
            message=f"Compressing {len(file_list)} files...",
        )

        processed_files = 0
        processed_bytes = 0
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
            for full_f, arcname, sz in file_list:
                zf.write(full_f, arcname=arcname)
                processed_files += 1
                processed_bytes += sz
                pct = 99
                if total_bytes > 0:
                    pct = min(99, max(1, int(round((processed_bytes * 100.0) / float(total_bytes)))))
                elif len(file_list) > 0:
                    pct = min(99, max(1, int(round((processed_files * 100.0) / float(len(file_list))))))
                _update_archive_job(
                    job_id,
                    processed_files=processed_files,
                    processed_bytes=processed_bytes,
                    progress=pct,
                )

        os.replace(tmp_zip, out_zip_abs)
        tmp_zip = ""
        with _GALLERY_SCAN_CACHE_LOCK:
            _GALLERY_SCAN_CACHE.clear()
        try:
            log_activity(
                None,
                None,
                "STORAGE_ARCHIVE_COMPRESS",
                f"User '{owner or 'anonymous'}' mengompres {processed_files} berkas ke '{target_rel}'",
                {"target": target_rel, "files": processed_files},
            )
        except Exception:
            pass
        _update_archive_job(
            job_id,
            status="done",
            progress=100,
            processed_files=processed_files,
            processed_bytes=processed_bytes,
            message=f"Created {os.path.basename(out_zip_abs)}",
        )
    except Exception as exc:
        if tmp_zip and os.path.exists(tmp_zip):
            try:
                os.remove(tmp_zip)
            except OSError:
                pass
        _update_archive_job(job_id, status="error", error=str(exc), message=str(exc))


@router.post("/archive/extract")
def extract_zip_archive_endpoint(
    req: ArchiveExtractRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Mengekstrak arsip ZIP di latar belakang dengan proteksi Zip-Slip, Zip-Bomb, dan cek ruang disk."""
    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(current_user, None, None)
    db_path = _db_path()
    user_rec = _resolve_caller_user_record(current_user, eff_user, db_path=db_path)
    storage_root = _storage_dir()

    raw_path = str(getattr(req, "path", "") or "").strip()
    if not raw_path:
        raise HTTPException(status_code=400, detail="Path arsip ZIP wajib diisi.")
    try:
        src_rel, src_abs = resolve_safe_storage_target(storage_root, raw_path)
    except ValueError:
        raise HTTPException(status_code=400, detail="Path arsip tidak valid.")
    if _is_protected_trash_meta_rel(src_rel) or (src_rel.startswith(".trash/") and not _can_access_trash_entry(storage_root, src_rel, eff_user, is_admin)):
        raise HTTPException(status_code=403, detail="Tidak diizinkan mengekstrak item di dalam Trash.")
    if not os.path.isfile(src_abs):
        raise HTTPException(status_code=404, detail="Berkas arsip tidak ditemukan.")
    if not src_abs.lower().endswith(".zip"):
        raise HTTPException(status_code=400, detail="Saat ini hanya format .zip yang didukung.")

    read_perm = resolve_effective_path_permission(src_rel, user_rec, allowed_list, is_admin, db_path=db_path)
    if read_perm["level"] == "none":
        raise HTTPException(status_code=403, detail="Akses baca ke arsip ditolak.")

    parent_rel = os.path.dirname(src_rel).replace("\\", "/")
    if not is_admin and _is_trash_rel(parent_rel):
        raise HTTPException(status_code=403, detail="Tidak diizinkan mengekstrak arsip ke dalam Trash.")
    write_perm = resolve_effective_path_permission(parent_rel, user_rec, allowed_list, is_admin, db_path=db_path)
    if not is_admin and write_perm["level"] not in ("owner", "administrator", "editor", "write", "admin"):
        raise HTTPException(status_code=403, detail="Anda tidak memiliki izin tulis di folder tujuan.")

    mode = str(getattr(req, "mode", "folder") or "folder").strip().lower()
    if mode not in ("folder", "here"):
        mode = "folder"
    stem = os.path.splitext(os.path.basename(src_abs))[0] or "Extracted"
    dest_parent_abs = os.path.dirname(src_abs)

    job = _create_archive_job(eff_user, "extract", src_rel, parent_rel)
    _ARCHIVE_EXECUTOR.submit(
        _run_extract_zip_job,
        job["job_id"],
        storage_root,
        src_abs,
        dest_parent_abs,
        mode,
        stem,
        getattr(req, "password", None),
        eff_user,
        src_rel,
    )
    return job


@router.post("/archive/compress")
def compress_to_zip_endpoint(
    req: ArchiveCompressRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Mengompres satu atau beberapa berkas/folder menjadi arsip ZIP di latar belakang."""
    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(current_user, None, None)
    db_path = _db_path()
    user_rec = _resolve_caller_user_record(current_user, eff_user, db_path=db_path)
    storage_root = _storage_dir()

    raw_paths = getattr(req, "paths", None) or []
    if not raw_paths:
        raise HTTPException(status_code=400, detail="Daftar path yang akan dikompres wajib diisi.")

    src_pairs: List[Tuple[str, str]] = []
    for rp in raw_paths:
        try:
            rel_p, abs_p = resolve_safe_storage_target(storage_root, str(rp or "").strip())
        except ValueError:
            raise HTTPException(status_code=400, detail=f"Path tidak valid: {rp}")
        if _is_protected_trash_meta_rel(rel_p) or (rel_p.startswith(".trash/") and not _can_access_trash_entry(storage_root, rel_p, eff_user, is_admin)):
            raise HTTPException(status_code=403, detail="Tidak diizinkan mengompres item Trash milik pengguna lain.")
        if not os.path.exists(abs_p):
            raise HTTPException(status_code=404, detail=f"Berkas atau folder tidak ditemukan: {rel_p}")
        perm = resolve_effective_path_permission(rel_p, user_rec, allowed_list, is_admin, db_path=db_path)
        if perm["level"] == "none":
            raise HTTPException(status_code=403, detail=f"Akses baca ditolak untuk: {rel_p}")
        src_pairs.append((rel_p, abs_p))

    first_rel, first_abs = src_pairs[0]
    parent_rel = os.path.dirname(first_rel).replace("\\", "/")
    if not is_admin and _is_trash_rel(parent_rel):
        raise HTTPException(status_code=403, detail="Tidak diizinkan membuat arsip ZIP di dalam Trash.")
    write_perm = resolve_effective_path_permission(parent_rel, user_rec, allowed_list, is_admin, db_path=db_path)
    if not is_admin and write_perm["level"] not in ("owner", "administrator", "editor", "write", "admin"):
        raise HTTPException(status_code=403, detail="Anda tidak memiliki izin tulis di folder tujuan.")

    req_name = str(getattr(req, "archive_name", "") or "").strip()
    if req_name:
        safe_name = os.path.basename(req_name.replace("\\", "/"))
        zip_filename = safe_name if safe_name.lower().endswith(".zip") else f"{safe_name}.zip"
    elif len(src_pairs) == 1:
        base = os.path.basename(first_abs.rstrip("/\\"))
        stem = os.path.splitext(base)[0] if os.path.isfile(first_abs) else base
        zip_filename = f"{stem or 'Archive'}.zip"
    else:
        zip_filename = "Archive.zip"

    dest_parent_abs = os.path.dirname(first_abs.rstrip("/\\"))
    job = _create_archive_job(eff_user, "compress", first_rel, parent_rel)
    _ARCHIVE_EXECUTOR.submit(
        _run_compress_zip_job,
        job["job_id"],
        storage_root,
        src_pairs,
        dest_parent_abs,
        zip_filename,
        eff_user,
    )
    return job


@router.get("/archive/jobs")
def list_archive_jobs_endpoint(current_user: Dict[str, Any] = Depends(get_current_user)):
    """Mengambil daftar job ekstrak/kompres ZIP milik pengguna (atau semua untuk admin)."""
    eff_user, _allowed, is_admin = _resolve_authenticated_acl(current_user, None, None)
    with _ARCHIVE_JOBS_LOCK:
        _prune_archive_jobs_locked()
        jobs = [
            dict(rec) for rec in _ARCHIVE_JOBS.values()
            if is_admin or rec.get("owner") == eff_user
        ]
    jobs.sort(key=lambda r: float(r.get("created_at") or 0), reverse=True)
    return {"jobs": jobs[:10]}


@router.get("/archive/jobs/{job_id}")
def get_archive_job_endpoint(job_id: str, current_user: Dict[str, Any] = Depends(get_current_user)):
    """Mengambil status & progress satu job ekstrak/kompres ZIP."""
    eff_user, _allowed, is_admin = _resolve_authenticated_acl(current_user, None, None)
    with _ARCHIVE_JOBS_LOCK:
        rec = _ARCHIVE_JOBS.get(job_id)
        if not rec or (not is_admin and rec.get("owner") != eff_user):
            raise HTTPException(status_code=404, detail="Job arsip tidak ditemukan.")
        return dict(rec)


# ==================== PURE-PYTHON AUDIO TEXT TAG METADATA CACHE ====================
_AUDIO_TAGS_INIT_LOCK = threading.Lock()
_AUDIO_TAGS_DB_READY: set = set()


class AudioMetaBatchRequest(BaseModel):
    paths: List[str] = Field(default_factory=list)


class AudioMetaUpdateRequest(BaseModel):
    path: str = ""
    title: str = ""
    artist: str = ""
    album: str = ""
    album_artist: str = ""
    track_no: Optional[int] = 0
    disc_no: Optional[int] = 0
    year: Optional[int] = 0
    genre: str = ""
    composer: str = ""
    comment: str = ""
    lyrics: str = ""
    write_file_tags: bool = True
    reset_to_file: bool = False


_AUDIO_EXTRA_COLUMNS = (
    ("genre", "TEXT NOT NULL DEFAULT ''"),
    ("composer", "TEXT NOT NULL DEFAULT ''"),
    ("comment", "TEXT NOT NULL DEFAULT ''"),
    ("lyrics", "TEXT NOT NULL DEFAULT ''"),
    ("is_override", "INTEGER NOT NULL DEFAULT 0"),
    ("is_auto_tagged", "INTEGER NOT NULL DEFAULT 0"),
)

_WRITABLE_AUDIO_EXTS = {
    ".mp3", ".flac", ".m4a", ".m4b", ".m4p", ".mp4a", ".alac",
    ".aac", ".ogg", ".oga", ".opus", ".wav", ".wma", ".aiff", ".aif",
}


def _ensure_audio_tags_table(db_path: str) -> None:
    if db_path in _AUDIO_TAGS_DB_READY:
        return
    with _AUDIO_TAGS_INIT_LOCK:
        if db_path in _AUDIO_TAGS_DB_READY:
            return
        with get_db(db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS audio_track_tags (
                    rel_path TEXT PRIMARY KEY,
                    file_size INTEGER NOT NULL,
                    mtime_ms INTEGER NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    artist TEXT NOT NULL DEFAULT '',
                    album TEXT NOT NULL DEFAULT '',
                    album_artist TEXT NOT NULL DEFAULT '',
                    track_no INTEGER NOT NULL DEFAULT 0,
                    disc_no INTEGER NOT NULL DEFAULT 0,
                    year INTEGER NOT NULL DEFAULT 0,
                    genre TEXT NOT NULL DEFAULT '',
                    composer TEXT NOT NULL DEFAULT '',
                    comment TEXT NOT NULL DEFAULT '',
                    lyrics TEXT NOT NULL DEFAULT '',
                    is_override INTEGER NOT NULL DEFAULT 0,
                    updated_at INTEGER NOT NULL
                )
                """
            )
            existing_cols = {
                str(r[1]).lower()
                for r in conn.execute("PRAGMA table_info(audio_track_tags)").fetchall()
            }
            for col_name, col_def in _AUDIO_EXTRA_COLUMNS:
                if col_name not in existing_cols:
                    conn.execute(f"ALTER TABLE audio_track_tags ADD COLUMN {col_name} {col_def}")
            conn.commit()
        _AUDIO_TAGS_DB_READY.add(db_path)


def _clean_tag_text(val: Any, max_len: int = 240) -> str:
    if not val:
        return ""
    s = str(val).replace("\x00", " ").strip()
    if len(s) > max_len:
        s = s[:max_len].strip()
    return s


def _parse_tag_int(val: Any) -> int:
    s = str(val or "").strip()
    if not s:
        return 0
    head = s.split("/", 1)[0].strip()
    m = re.match(r"(\d+)", head)
    if not m:
        return 0
    try:
        n = int(m.group(1))
        return n if 0 < n < 10000 else 0
    except Exception:
        return 0


def _parse_tag_year(val: Any) -> int:
    s = str(val or "").strip()
    if not s:
        return 0
    m = re.search(r"((?:1[0-9]|20|21)\d{2})", s)
    if not m:
        return 0
    try:
        return int(m.group(1))
    except Exception:
        return 0


def _decode_id3_text(payload: bytes) -> str:
    if not payload:
        return ""
    enc = payload[0]
    raw = payload[1:]
    if not raw:
        return ""
    try:
        if enc == 0:
            text = raw.decode("latin-1", errors="ignore")
        elif enc == 1:
            if raw.startswith(b"\xff\xfe"):
                text = raw[2:].decode("utf-16-le", errors="ignore")
            elif raw.startswith(b"\xfe\xff"):
                text = raw[2:].decode("utf-16-be", errors="ignore")
            else:
                text = raw.decode("utf-16", errors="ignore")
        elif enc == 2:
            text = raw.decode("utf-16-be", errors="ignore")
        elif enc == 3:
            text = raw.decode("utf-8", errors="ignore")
        else:
            text = raw.decode("utf-8", errors="ignore")
    except Exception:
        return ""
    # Null-separated multi-value ID3v2.4 strings -> keep joined cleanly
    parts = [p.strip() for p in text.split("\x00") if p.strip()]
    if not parts:
        return ""
    return _clean_tag_text(", ".join(parts))


def _extract_id3v2_text_tags(f, out: Dict[str, Any], start_offset: int = 0, max_tag_bytes: int = 8 * 1024 * 1024) -> bool:
    f.seek(start_offset)
    hdr = f.read(10)
    if len(hdr) < 10 or hdr[:3] != b"ID3":
        return False
    ver_major = hdr[3]
    flags = hdr[5]
    if ver_major not in (2, 3, 4):
        return False
    tag_size = _synchsafe_int(hdr[6:10])
    if tag_size <= 0:
        return False
    read_size = min(tag_size, max_tag_bytes)
    tag_data = f.read(read_size)
    if len(tag_data) < 10:
        return False
    if flags & 0x80 and ver_major <= 3:
        tag_data = _id3_unsync_decode(tag_data)
    pos = 0
    if flags & 0x40 and len(tag_data) >= 4:
        if ver_major == 4:
            pos = max(4, _synchsafe_int(tag_data[:4]))
        elif ver_major == 3:
            pos = 4 + struct.unpack_from(">I", tag_data, 0)[0]

    total = len(tag_data)
    found = False
    frame_map = {
        b"TIT2": "title", b"TT2": "title",
        b"TPE1": "artist", b"TP1": "artist",
        b"TALB": "album", b"TAL": "album",
        b"TPE2": "album_artist", b"TP2": "album_artist",
        b"TRCK": "track_no", b"TRK": "track_no",
        b"TPOS": "disc_no", b"TPA": "disc_no",
        b"TDRC": "year", b"TYER": "year", b"TYE": "year",
        b"TCON": "genre", b"TCO": "genre",
        b"TCOM": "composer", b"TCM": "composer",
    }
    while pos < total:
        if tag_data[pos] == 0:
            break
        if ver_major == 2:
            if pos + 6 > total:
                break
            fid = tag_data[pos:pos + 3]
            fsize = (tag_data[pos + 3] << 16) | (tag_data[pos + 4] << 8) | tag_data[pos + 5]
            pos += 6
            if fsize <= 0 or pos + fsize > total:
                break
            frame = tag_data[pos:pos + fsize]
            pos += fsize
        else:
            if pos + 10 > total:
                break
            fid = tag_data[pos:pos + 4]
            if ver_major == 4:
                fsize = _synchsafe_int(tag_data[pos + 4:pos + 8])
            else:
                fsize = struct.unpack_from(">I", tag_data, pos + 4)[0]
            fflags = struct.unpack_from(">H", tag_data, pos + 8)[0]
            pos += 10
            if fsize <= 0 or pos + fsize > total:
                break
            frame = tag_data[pos:pos + fsize]
            pos += fsize
            if ver_major == 4 and (fflags & 0x0002):
                frame = _id3_unsync_decode(frame)
            if ver_major == 4 and (fflags & 0x0001) and len(frame) > 4:
                frame = frame[4:]
        if fid in (b"COMM", b"USLT") and len(frame) > 5 and len(frame) <= 65536:
            c_field = "comment" if fid == b"COMM" else "lyrics"
            if not out.get(c_field):
                c_enc = frame[0]
                c_body = frame[4:]
                if c_enc in (1, 2):
                    sep = c_body.find(b"\x00\x00")
                    if sep >= 0:
                        c_body = c_body[sep + 2:]
                else:
                    sep = c_body.find(b"\x00")
                    if sep >= 0:
                        c_body = c_body[sep + 1:]
                max_l = 8000 if c_field == "lyrics" else 500
                c_val = _clean_tag_text(_decode_id3_text(bytes([c_enc]) + c_body), max_len=max_l)
                if c_val:
                    out[c_field] = c_val
                    found = True
            continue
        field = frame_map.get(fid)
        if not field or field in ("track_no", "disc_no", "year") and out[field]:
            continue
        if field in ("title", "artist", "album", "album_artist", "genre", "composer") and out.get(field):
            continue
        # Skip huge embedded frames; text tags are tiny
        if len(frame) > 65536:
            continue
        val = _decode_id3_text(frame)
        if not val:
            continue
        if field == "genre":
            val = re.sub(r"^\(\d+\)\s*", "", val).strip() or val
        if field == "track_no":
            n = _parse_tag_int(val)
            if n:
                out["track_no"] = n
                found = True
        elif field == "disc_no":
            n = _parse_tag_int(val)
            if n:
                out["disc_no"] = n
                found = True
        elif field == "year":
            y = _parse_tag_year(val)
            if y:
                out["year"] = y
                found = True
        else:
            out[field] = val
            found = True
    return found


def _parse_vorbis_comment_block(block: bytes, out: Dict[str, Any]) -> bool:
    if len(block) < 8:
        return False
    pos = 0
    vendor_len = struct.unpack_from("<I", block, pos)[0]
    pos += 4 + vendor_len
    if pos + 4 > len(block):
        return False
    comment_count = struct.unpack_from("<I", block, pos)[0]
    pos += 4
    if comment_count > 512:
        comment_count = 512
    found = False
    for _ in range(comment_count):
        if pos + 4 > len(block):
            break
        clen = struct.unpack_from("<I", block, pos)[0]
        pos += 4
        if clen <= 0 or pos + clen > len(block):
            pos += max(0, clen)
            continue
        raw = block[pos:pos + clen]
        pos += clen
        if b"=" not in raw or len(raw) > 8192:
            continue
        k_raw, v_raw = raw.split(b"=", 1)
        k = k_raw.decode("ascii", errors="ignore").strip().upper()
        if k == "METADATA_BLOCK_PICTURE":
            continue
        v = _clean_tag_text(v_raw.decode("utf-8", errors="ignore"))
        if not v:
            continue
        if k == "TITLE" and not out["title"]:
            out["title"] = v
            found = True
        elif k == "ARTIST" and not out["artist"]:
            out["artist"] = v
            found = True
        elif k == "ALBUM" and not out["album"]:
            out["album"] = v
            found = True
        elif k in ("ALBUMARTIST", "ALBUM ARTIST", "ALBUM_ARTIST") and not out["album_artist"]:
            out["album_artist"] = v
            found = True
        elif k in ("TRACKNUMBER", "TRACK") and not out["track_no"]:
            n = _parse_tag_int(v)
            if n:
                out["track_no"] = n
                found = True
        elif k in ("DISCNUMBER", "DISC") and not out["disc_no"]:
            n = _parse_tag_int(v)
            if n:
                out["disc_no"] = n
                found = True
        elif k in ("DATE", "YEAR", "ORIGINALDATE") and not out["year"]:
            y = _parse_tag_year(v)
            if y:
                out["year"] = y
                found = True
        elif k == "GENRE" and not out.get("genre"):
            out["genre"] = v
            found = True
        elif k == "COMPOSER" and not out.get("composer"):
            out["composer"] = v
            found = True
        elif k in ("COMMENT", "DESCRIPTION") and not out.get("comment"):
            out["comment"] = _clean_tag_text(v, max_len=500)
            found = True
        elif k == "LYRICS" and not out.get("lyrics"):
            out["lyrics"] = _clean_tag_text(v, max_len=8000)
            found = True
    return found


def _extract_flac_text_tags(f, out: Dict[str, Any]) -> bool:
    f.seek(0)
    if f.read(4) != b"fLaC":
        return False
    while True:
        hdr = f.read(4)
        if len(hdr) < 4:
            break
        is_last = bool(hdr[0] & 0x80)
        btype = hdr[0] & 0x7F
        blen = (hdr[1] << 16) | (hdr[2] << 8) | hdr[3]
        if btype == 4 and 0 < blen <= 1024 * 1024:
            payload = f.read(blen)
            return _parse_vorbis_comment_block(payload, out)
        if blen > 0:
            f.seek(blen, 1)
        if is_last:
            break
    return False


def _extract_ogg_text_tags(f, out: Dict[str, Any]) -> bool:
    f.seek(0)
    stream = bytearray()
    raw_read = 0
    max_raw = 512 * 1024
    while raw_read < max_raw:
        hdr = f.read(27)
        if len(hdr) < 27 or hdr[:4] != b"OggS":
            break
        nseg = hdr[26]
        segs = f.read(nseg)
        if len(segs) < nseg:
            break
        body_len = sum(segs)
        body = f.read(body_len)
        if len(body) < body_len:
            break
        stream.extend(body)
        raw_read += 27 + nseg + body_len
        for sig in (b"\x03vorbis", b"OpusTags"):
            spos = stream.find(sig)
            if spos >= 0:
                payload = bytes(stream[spos + len(sig):])
                if len(payload) >= 8:
                    vlen = struct.unpack_from("<I", payload, 0)[0]
                    if 4 + vlen + 4 <= len(payload):
                        ccount = struct.unpack_from("<I", payload, 4 + vlen)[0]
                        if ccount <= 512 and (len(payload) >= 4 + vlen + 4 + min(ccount, 8) * 4 or raw_read >= 64 * 1024):
                            # Check if stream has full comment block
                            if _parse_vorbis_comment_block(payload, out):
                                if out["title"] or out["album"] or out["artist"]:
                                    return True
    return bool(out["title"] or out["album"] or out["artist"])


def _find_mp4_ilst(f, start: int, end: int, path_idx: int = 0) -> Optional[Tuple[int, int]]:
    target_path = (b"moov", b"udta", b"meta", b"ilst")
    if path_idx >= len(target_path):
        return (start, end)
    want = target_path[path_idx]
    for btype, b_start, b_end in _iter_mp4_boxes(f, start, end):
        if btype == want:
            sub_start = b_start
            if want == b"meta" and b_end - b_start >= 12:
                f.seek(b_start + 4)
                probe = f.read(4)
                if probe not in (b"hdlr", b"ilst", b"keys", b"mhdr"):
                    sub_start = b_start + 4
            hit = _find_mp4_ilst(f, sub_start, b_end, path_idx + 1)
            if hit is not None:
                return hit
    return None


def _extract_mp4_text_tags(f, file_size: int, out: Dict[str, Any]) -> bool:
    ilst = _find_mp4_ilst(f, 0, file_size, 0)
    if ilst is None:
        return False
    ilst_start, ilst_end = ilst
    found = False
    atom_map = {
        b"\xa9nam": "title",
        b"\xa9ART": "artist",
        b"\xa9alb": "album",
        b"aART": "album_artist",
        b"\xa9day": "year",
        b"trkn": "track_no",
        b"disk": "disc_no",
        b"\xa9gen": "genre",
        b"\xa9wrt": "composer",
        b"\xa9cmt": "comment",
        b"\xa9lyr": "lyrics",
    }
    for btype, b_start, b_end in _iter_mp4_boxes(f, ilst_start, ilst_end):
        field = atom_map.get(btype)
        if not field:
            continue
        for dtype, d_start, d_end in _iter_mp4_boxes(f, b_start, b_end):
            if dtype != b"data" or d_end - d_start < 8:
                continue
            f.seek(d_start)
            dhdr = f.read(8)
            if len(dhdr) < 8:
                continue
            ind = struct.unpack_from(">I", dhdr, 0)[0] & 0x00FFFFFF
            plen = d_end - (d_start + 8)
            if plen <= 0 or plen > 8192:
                continue
            payload = f.read(plen)
            if field in ("track_no", "disc_no"):
                if len(payload) >= 4:
                    n = struct.unpack_from(">H", payload, 2)[0]
                    if 0 < n < 10000:
                        out[field] = n
                        found = True
            elif field == "year":
                txt = payload.decode("utf-8", errors="ignore") if ind in (1, 0) else ""
                y = _parse_tag_year(txt)
                if y:
                    out["year"] = y
                    found = True
            elif ind in (1, 2, 0):
                enc = "utf-16-be" if ind == 2 else "utf-8"
                max_l = 8000 if field == "lyrics" else (500 if field == "comment" else 240)
                txt = _clean_tag_text(payload.decode(enc, errors="ignore"), max_len=max_l)
                if txt:
                    out[field] = txt
                    found = True
            break
    return found


def _extract_wav_text_tags(f, file_size: int, out: Dict[str, Any]) -> bool:
    f.seek(0)
    hdr = f.read(12)
    if len(hdr) < 12 or hdr[:4] != b"RIFF" or hdr[8:12] != b"WAVE":
        return False
    pos = 12
    found = False
    while pos + 8 <= file_size:
        f.seek(pos)
        ch = f.read(8)
        if len(ch) < 8:
            break
        cid = ch[:4]
        csize = struct.unpack_from("<I", ch, 4)[0]
        if cid in (b"id3 ", b"ID3 "):
            found = _extract_id3v2_text_tags(f, out, start_offset=pos + 8, max_tag_bytes=min(csize + 16, 4 * 1024 * 1024)) or found
        pos += 8 + csize + (csize & 1)
    return found


def _extract_audio_text_tags(abs_path: str) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "title": "",
        "artist": "",
        "album": "",
        "album_artist": "",
        "track_no": 0,
        "disc_no": 0,
        "year": 0,
        "genre": "",
        "composer": "",
        "comment": "",
        "lyrics": "",
    }
    try:
        file_size = os.path.getsize(abs_path)
        if file_size < 16:
            return out
        ext = os.path.splitext(abs_path)[1].lower()
        with open(abs_path, "rb") as f:
            magic = f.read(12)
            if magic[:3] == b"ID3":
                _extract_id3v2_text_tags(f, out, start_offset=0)
            if magic[:4] == b"fLaC" or ext == ".flac":
                _extract_flac_text_tags(f, out)
            elif (len(magic) >= 8 and magic[4:8] == b"ftyp") or ext in (".m4a", ".m4b", ".m4p", ".mp4a", ".alac", ".aac"):
                _extract_mp4_text_tags(f, file_size, out)
            elif magic[:4] == b"OggS" or ext in (".ogg", ".oga", ".opus"):
                _extract_ogg_text_tags(f, out)
            elif magic[:4] == b"RIFF" and magic[8:12] == b"WAVE":
                _extract_wav_text_tags(f, file_size, out)
    except Exception:
        pass
    return out


def _sanitize_audio_meta_payload(req: AudioMetaUpdateRequest) -> Dict[str, Any]:
    track_no = 0
    try:
        tn = int(req.track_no or 0)
        track_no = tn if 1 <= tn <= 999 else 0
    except Exception:
        track_no = 0
    disc_no = 0
    try:
        dn = int(req.disc_no or 0)
        disc_no = dn if 1 <= dn <= 99 else 0
    except Exception:
        disc_no = 0
    year = 0
    try:
        yr = int(req.year or 0)
    except Exception:
        yr = 0
    if yr != 0:
        if yr < 1900 or yr > 2100:
            raise HTTPException(status_code=400, detail="Tahun harus antara 1900 dan 2100 (atau kosong).")
        year = yr
    return {
        "title": _clean_tag_text(req.title, 240),
        "artist": _clean_tag_text(req.artist, 240),
        "album": _clean_tag_text(req.album, 240),
        "album_artist": _clean_tag_text(req.album_artist, 240),
        "track_no": track_no,
        "disc_no": disc_no,
        "year": year,
        "genre": _clean_tag_text(req.genre, 120),
        "composer": _clean_tag_text(req.composer, 240),
        "comment": _clean_tag_text(req.comment, 500),
        "lyrics": _clean_tag_text(req.lyrics, 8000),
    }


def _write_audio_tags_via_ffmpeg(abs_path: str, tags: Dict[str, Any]) -> Tuple[bool, str]:
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        return False, "ffmpeg is not installed on the server"
    ext = os.path.splitext(abs_path)[1].lower()
    if ext not in _WRITABLE_AUDIO_EXTS:
        return False, f"Embedded tag writing is not supported for {ext or 'this format'}"
    parent_dir = os.path.dirname(abs_path) or "."
    fd, tmp_path = tempfile.mkstemp(prefix=".myserver_tag_", suffix=ext, dir=parent_dir)
    os.close(fd)
    try:
        orig_size = os.path.getsize(abs_path)
        cmd: List[str] = [
            ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
            "-i", abs_path,
            "-map", "0", "-c", "copy",
            "-map_metadata", "0",
        ]
        if ext == ".mp3":
            cmd.extend(["-id3v2_version", "3"])
        elif ext in (".m4a", ".m4b", ".m4p", ".mp4a", ".alac"):
            cmd.extend(["-movflags", "+faststart"])
        meta_pairs = [
            ("title", tags.get("title", "")),
            ("artist", tags.get("artist", "")),
            ("album", tags.get("album", "")),
            ("album_artist", tags.get("album_artist", "")),
            ("genre", tags.get("genre", "")),
            ("composer", tags.get("composer", "")),
            ("comment", tags.get("comment", "")),
            ("track", str(tags["track_no"]) if int(tags.get("track_no") or 0) > 0 else ""),
            ("disc", str(tags["disc_no"]) if int(tags.get("disc_no") or 0) > 0 else ""),
            ("date", str(tags["year"]) if int(tags.get("year") or 0) > 0 else ""),
            ("lyrics", tags.get("lyrics", "")),
        ]
        for k, v in meta_pairs:
            cmd.extend(["-metadata", f"{k}={v}"])
        cmd.append(tmp_path)
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=45, check=False)
        if proc.returncode != 0 or not os.path.isfile(tmp_path):
            err = (proc.stderr or "").strip().splitlines()
            return False, (err[-1][:180] if err else "ffmpeg failed to rewrite tags")
        new_size = os.path.getsize(tmp_path)
        if new_size <= 0 or (orig_size > 4096 and new_size < int(orig_size * 0.4)):
            return False, "Refused to replace file with unexpectedly small output"
        try:
            shutil.copymode(abs_path, tmp_path)
        except Exception:
            pass
        os.replace(tmp_path, abs_path)
        return True, "ok"
    except Exception as exc:
        return False, str(exc)[:180]
    finally:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


@router.post("/audio-meta")
def get_audio_metadata_batch(
    payload: AudioMetaBatchRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Ekstraksi batch tag teks audio dengan cache SQLite dan dukungan override metadata."""
    raw_paths = payload.paths if isinstance(payload.paths, list) else []
    if not raw_paths:
        return {"items": {}}
    capped_paths = raw_paths[:400]
    storage_root = _storage_dir()
    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(current_user, None, None)
    db_path = _db_path()
    _ensure_audio_tags_table(db_path)

    valid_targets: List[Tuple[str, str, int, int]] = []
    seen: set = set()
    for rp in capped_paths:
        if not rp or not isinstance(rp, str):
            continue
        try:
            canonical_rel, abs_path = _resolve_storage_or_400(storage_root, rp)
        except HTTPException:
            continue
        if not canonical_rel or canonical_rel in seen:
            continue
        seen.add(canonical_rel)
        if not _resolve_thumb_permission_cached(canonical_rel, eff_user, allowed_list, is_admin, current_user):
            continue
        if not os.path.isfile(abs_path):
            continue
        try:
            st = os.stat(abs_path)
            valid_targets.append((canonical_rel, abs_path, int(st.st_size), int(st.st_mtime * 1000)))
        except OSError:
            continue

    if not valid_targets:
        return {"items": {}}

    rels = [t[0] for t in valid_targets]
    cached: Dict[str, Dict[str, Any]] = {}
    with get_db(db_path) as conn:
        placeholders = ",".join("?" for _ in rels)
        rows = conn.execute(
            f"SELECT rel_path, file_size, mtime_ms, title, artist, album, album_artist, "
            f"track_no, disc_no, year, genre, composer, comment, lyrics, is_override, is_auto_tagged "
            f"FROM audio_track_tags WHERE rel_path IN ({placeholders})",
            rels,
        ).fetchall()
        for r in rows:
            cached[r[0]] = {
                "file_size": r[1],
                "mtime_ms": r[2],
                "title": r[3] or "",
                "artist": r[4] or "",
                "album": r[5] or "",
                "album_artist": r[6] or "",
                "track_no": int(r[7] or 0),
                "disc_no": int(r[8] or 0),
                "year": int(r[9] or 0),
                "genre": r[10] or "",
                "composer": r[11] or "",
                "comment": r[12] or "",
                "lyrics": r[13] or "",
                "is_override": bool(r[14] or 0),
                "is_auto_tagged": bool(r[15] or 0),
            }

    items: Dict[str, Dict[str, Any]] = {}
    to_upsert: List[Tuple[Any, ...]] = []
    now_ms = int(time.time() * 1000)

    for rel, abs_path, fsize, mtime_ms in valid_targets:
        c = cached.get(rel)
        if c and (c["is_override"] or (c["file_size"] == fsize and c["mtime_ms"] == mtime_ms)):
            items[rel] = {
                "title": c["title"],
                "artist": c["artist"],
                "album": c["album"],
                "album_artist": c["album_artist"],
                "track_no": c["track_no"],
                "disc_no": c["disc_no"],
                "year": c["year"],
                "genre": c["genre"],
                "composer": c["composer"],
                "comment": c["comment"],
                "lyrics": c["lyrics"],
                "is_override": c["is_override"],
                "is_auto_tagged": c.get("is_auto_tagged", False),
            }
            continue
        tags = _extract_audio_text_tags(abs_path)
        tags["is_override"] = False
        tags["is_auto_tagged"] = False
        items[rel] = tags
        to_upsert.append((
            rel, fsize, mtime_ms,
            tags["title"], tags["artist"], tags["album"], tags["album_artist"],
            int(tags["track_no"] or 0), int(tags["disc_no"] or 0), int(tags["year"] or 0),
            tags.get("genre", ""), tags.get("composer", ""), tags.get("comment", ""), tags.get("lyrics", ""),
            0, now_ms,
        ))

    if to_upsert:
        try:
            with get_db(db_path) as conn:
                conn.executemany(
                    """
                    INSERT INTO audio_track_tags
                        (rel_path, file_size, mtime_ms, title, artist, album, album_artist,
                         track_no, disc_no, year, genre, composer, comment, lyrics, is_override, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(rel_path) DO UPDATE SET
                        file_size=excluded.file_size,
                        mtime_ms=excluded.mtime_ms,
                        title=excluded.title,
                        artist=excluded.artist,
                        album=excluded.album,
                        album_artist=excluded.album_artist,
                        track_no=excluded.track_no,
                        disc_no=excluded.disc_no,
                        year=excluded.year,
                        genre=excluded.genre,
                        composer=excluded.composer,
                        comment=excluded.comment,
                        lyrics=excluded.lyrics,
                        is_override=excluded.is_override,
                        updated_at=excluded.updated_at
                    """,
                    to_upsert,
                )
                conn.commit()
        except Exception:
            pass

    return {"items": items}


# ==================== AUDIO ARTWORK OVERRIDE & ONLINE AUTO-TAG LOOKUP ====================
_ALLOWED_ARTWORK_HOST_SUFFIXES = (
    ".mzstatic.com",
    "coverartarchive.org",
    "archive.org",
)
_MAX_ARTWORK_BYTES = 4 * 1024 * 1024


class AudioMetaOnlineLookupRequest(BaseModel):
    title: str = ""
    artist: str = ""
    album: str = ""
    duration: float = 0.0
    query: str = ""
    title_only: bool = False
    album_hint: str = ""
    artist_hint: str = ""


class AudioArtworkUpdateRequest(BaseModel):
    path: str = ""
    artwork_base64: str = ""
    artwork_url: str = ""
    remove_artwork: bool = False
    embed_into_file: bool = True


def _audio_cover_override_dir() -> str:
    return os.path.join(os.path.dirname(_db_path()), "audio_cover_overrides")


def _audio_cover_override_path(canonical_rel: str) -> str:
    digest = hashlib.sha256(canonical_rel.encode("utf-8", errors="ignore")).hexdigest()[:32]
    return os.path.join(_audio_cover_override_dir(), f"{digest}.jpg")


def _is_allowed_artwork_url(url: str) -> bool:
    try:
        from urllib.parse import urlparse
        parsed = urlparse(str(url or "").strip())
        if parsed.scheme != "https":
            return False
        host = (parsed.hostname or "").lower()
        if not host:
            return False
        return any(host == suf.lstrip(".") or host.endswith(suf) for suf in _ALLOWED_ARTWORK_HOST_SUFFIXES)
    except Exception:
        return False


def _validate_image_magic(raw: bytes) -> Optional[str]:
    if not raw or len(raw) < 12:
        return None
    if raw[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    return None


_GENERIC_FOLDER_NAMES = {
    "music", "audio", "songs", "downloads", "download", "server", "server music",
    "phone", "phone music", "internal", "storage", "media", "mp3", "flac", "tracks",
    "sound", "sounds", "library", "unknown", "misc", "other", "root",
}


def _clean_search_term(s: str) -> str:
    txt = str(s or "").replace("_", " ")
    txt = re.sub(r"\.(?:mp3|flac|m4a|m4b|ogg|oga|opus|wav|wma|aac|aiff|aif)$", "", txt, flags=re.IGNORECASE)
    txt = re.sub(r"^\s*\d{1,2}\s*-\s*\d{1,2}\s*[-._)]?\s*", "", txt)
    txt = re.sub(r"^\s*(?:\d{1,3}\s*[-._)]\s*|\d{1,2}\s+(?=[A-Za-z]))", "", txt)
    txt = re.sub(
        r"(\(\s*\d{2,3}\s*k(?:bps)?\s*\)|\[\s*\d{2,3}\s*k(?:bps)?\s*\]|"
        r"\(\s*(?:official\s*(?:music\s*)?(?:video|audio|lyric(?:s)?|visualizer|mv)|lyric(?:s)?|audio|hd|hq|4k|remaster(?:ed)?|bonus\s*track|explicit|clean|deluxe(?:\s*edition)?)\s*\)|"
        r"\[\s*(?:official\s*(?:music\s*)?(?:video|audio|lyric(?:s)?|visualizer|mv)|lyric(?:s)?|audio|hd|hq|4k|mv|flac|mp3|wav|m4a|aac|opus|ogg|explicit|clean|deluxe(?:\s*edition)?|bonus\s*track)\s*\])",
        " ",
        txt,
        flags=re.IGNORECASE,
    )
    return re.sub(r"\s+", " ", txt).strip(" -·|")


def _extract_path_hints(rel_path: str) -> Dict[str, str]:
    raw = str(rel_path or "").replace("\\", "/").strip("/")
    parts = [p.strip() for p in raw.split("/") if p.strip()]
    filename = parts[-1] if parts else ""
    dirs = [d for d in parts[:-1] if d.lower() not in _GENERIC_FOLDER_NAMES]
    folder_album = ""
    folder_artist = ""
    if len(dirs) >= 2:
        folder_album = _clean_search_term(dirs[-1])
        folder_artist = _clean_search_term(dirs[-2])
    elif len(dirs) == 1:
        folder_album = _clean_search_term(dirs[-1])
    return {
        "folder_album": folder_album,
        "folder_artist": folder_artist,
        "filename": _clean_search_term(filename),
    }


def _norm_compare_text(s: str) -> str:
    txt = _clean_search_term(s).lower()
    txt = re.sub(r"[^a-z0-9\u00c0-\u024f\u0400-\u04ff\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]+", " ", txt)
    return re.sub(r"\s+", " ", txt).strip()


def _text_similarity(a: str, b: str) -> float:
    from difflib import SequenceMatcher
    na = _norm_compare_text(a)
    nb = _norm_compare_text(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    seq = SequenceMatcher(None, na, nb).ratio()
    ta = set(na.split())
    tb = set(nb.split())
    jac = (len(ta & tb) / max(1, len(ta | tb))) if (ta and tb) else 0.0
    return max(seq, 0.55 * seq + 0.45 * jac)


def _score_lookup_candidate(
    title_ref: str,
    artist_ref: str,
    album_ref: str,
    duration_sec: float,
    cand: Dict[str, Any],
) -> Tuple[int, Optional[float]]:
    t_sim = _text_similarity(title_ref, cand.get("title") or "") if title_ref else 0.5
    a_sim = _text_similarity(artist_ref, cand.get("artist") or "") if artist_ref else -1.0
    alb_sim = _text_similarity(album_ref, cand.get("album") or "") if album_ref else -1.0
    c_dur = float(cand.get("duration") or 0.0)
    dur_diff: Optional[float] = None
    has_dur = duration_sec > 0 and c_dur > 0
    if has_dur:
        dur_diff = round(abs(duration_sec - c_dur), 1)
        if dur_diff <= 2.5:
            d_pts = 30.0
        elif dur_diff <= 5.0:
            d_pts = 18.0
        elif dur_diff <= 10.0:
            d_pts = 6.0
        elif dur_diff <= 15.0:
            d_pts = -4.0
        else:
            d_pts = -16.0
        score = t_sim * 45.0 + d_pts + (a_sim * 18.0 if a_sim >= 0 else 9.0) + (alb_sim * 7.0 if alb_sim >= 0 else 3.5)
    else:
        score = t_sim * 56.0 + (a_sim * 20.0 if a_sim >= 0 else 10.0) + (alb_sim * 8.0 if alb_sim >= 0 else 4.0)
        score = min(84.0, score)
    return max(0, min(100, int(round(score)))), dur_diff


def _http_get_bytes_safe(
    url: str,
    timeout: float = 6.0,
    max_bytes: int = _MAX_ARTWORK_BYTES,
    headers: Optional[Dict[str, str]] = None,
    restrict_artwork_hosts: bool = False,
) -> Tuple[int, bytes]:
    from urllib.parse import urljoin
    hdrs = {"User-Agent": "MyServerMusic/1.0 (+https://github.com/Gibranibang/My-Server-Backend)"}
    if headers:
        hdrs.update(headers)
    try:
        import httpx as _httpx
        cur_url = url
        with _httpx.Client(timeout=timeout, follow_redirects=False) as client:
            for _ in range(5):
                if restrict_artwork_hosts and not _is_allowed_artwork_url(cur_url):
                    return 400, b""
                with client.stream("GET", cur_url, headers=hdrs) as resp:
                    if resp.status_code in (301, 302, 303, 307, 308):
                        loc = resp.headers.get("location") or ""
                        if not loc:
                            return resp.status_code, b""
                        cur_url = urljoin(cur_url, loc)
                        continue
                    buf = bytearray()
                    for chunk in resp.iter_bytes():
                        buf.extend(chunk)
                        if len(buf) > max_bytes:
                            return 413, b""
                    return resp.status_code, bytes(buf)
            return 400, b""
    except ImportError:
        import urllib.request
        import urllib.error

        class _SafeRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers_obj, newurl):
                if restrict_artwork_hosts and not _is_allowed_artwork_url(newurl):
                    raise urllib.error.URLError("Disallowed redirect host")
                return super().redirect_request(req, fp, code, msg, headers_obj, newurl)

        opener = urllib.request.build_opener(_SafeRedirect) if restrict_artwork_hosts else urllib.request.build_opener()
        if restrict_artwork_hosts and not _is_allowed_artwork_url(url):
            return 400, b""
        req = urllib.request.Request(url, headers=hdrs)
        with opener.open(req, timeout=timeout) as resp:
            data = resp.read(max_bytes + 1)
            if len(data) > max_bytes:
                return 413, b""
            return getattr(resp, "status", 200), data


def _embed_cover_via_ffmpeg(abs_audio_path: str, cover_img_path: str) -> bool:
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        return False
    ext = os.path.splitext(abs_audio_path)[1].lower()
    if ext not in (".mp3", ".m4a", ".m4b", ".m4p", ".mp4a", ".alac", ".flac"):
        return False
    parent_dir = os.path.dirname(abs_audio_path) or "."
    fd, tmp_out = tempfile.mkstemp(prefix=".myserver_cov_", suffix=ext, dir=parent_dir)
    os.close(fd)
    try:
        orig_size = os.path.getsize(abs_audio_path)
        cmd = [
            ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
            "-i", abs_audio_path,
            "-i", cover_img_path,
            "-map", "0:a", "-map", "1:v",
            "-c:a", "copy", "-c:v", "mjpeg",
            "-disposition:v:0", "attached_pic",
            "-metadata:s:v", "title=Album cover",
            "-metadata:s:v", "comment=Cover (front)",
        ]
        if ext == ".mp3":
            cmd.extend(["-id3v2_version", "3"])
        elif ext in (".m4a", ".m4b", ".m4p", ".mp4a", ".alac"):
            cmd.extend(["-movflags", "+faststart"])
        cmd.append(tmp_out)
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=45, check=False)
        if proc.returncode != 0 or not os.path.isfile(tmp_out):
            return False
        new_size = os.path.getsize(tmp_out)
        if new_size <= 0 or (orig_size > 4096 and new_size < int(orig_size * 0.4)):
            return False
        try:
            shutil.copymode(abs_audio_path, tmp_out)
        except Exception:
            pass
        os.replace(tmp_out, abs_audio_path)
        return True
    except Exception:
        return False
    finally:
        if os.path.exists(tmp_out):
            try:
                os.unlink(tmp_out)
            except OSError:
                pass


def _extract_mb_genre(rec: Dict[str, Any], rel: Dict[str, Any]) -> str:
    for src in (rec.get("tags"), rel.get("tags")):
        if not isinstance(src, list) or not src:
            continue
        best = sorted(
            [t for t in src if isinstance(t, dict) and str(t.get("name") or "").strip()],
            key=lambda x: int(x.get("count") or 0),
            reverse=True,
        )
        if best:
            name = _clean_tag_text(best[0].get("name") or "", 80)
            if name:
                return name.title()
    return ""


def _extract_mb_track_disc(rel: Dict[str, Any]) -> Tuple[int, int]:
    media = rel.get("media") if isinstance(rel, dict) else None
    if not isinstance(media, list) or not media:
        return 0, 0
    m0 = media[0] if isinstance(media[0], dict) else {}
    disc_no = 0
    try:
        d = int(m0.get("position") or 0)
        disc_no = d if 1 <= d < 100 else 0
    except Exception:
        disc_no = 0
    track_no = 0
    tracks = m0.get("track")
    if isinstance(tracks, list) and tracks and isinstance(tracks[0], dict):
        raw_num = str(tracks[0].get("number") or "").strip()
        num_m = re.match(r"(\d{1,3})", raw_num)
        if num_m:
            tn = int(num_m.group(1))
            track_no = tn if 1 <= tn < 1000 else 0
    if track_no == 0 and m0.get("track-offset") is not None:
        try:
            tn = int(m0.get("track-offset")) + 1
            track_no = tn if 1 <= tn < 1000 else 0
        except Exception:
            track_no = 0
    return track_no, disc_no


def _lookup_audio_candidates_core(
    title: str = "",
    artist: str = "",
    album: str = "",
    duration: float = 0.0,
    query: str = "",
    title_only: bool = False,
    album_hint: str = "",
    artist_hint: str = "",
    timeout: float = 5.0,
) -> Tuple[str, List[Dict[str, Any]]]:
    from urllib.parse import urlencode
    import json as _json

    title_q = _clean_search_term(title)
    raw_artist = "" if title_only else artist
    artist_q = _clean_search_term(raw_artist)
    if artist_q.lower() in ("unknown artist", "server storage", "phone storage", "all music"):
        artist_q = ""
    album_q = _clean_search_term(album or album_hint)
    if not artist_q and not title_only and artist_hint:
        ah = _clean_search_term(artist_hint)
        if ah.lower() not in ("unknown artist", "server storage", "phone storage", "all music"):
            artist_q = ah
    raw_q = _clean_search_term(query)
    if raw_q:
        term = raw_q
    elif title_only and title_q:
        term = title_q
    elif artist_q and title_q:
        term = f"{artist_q} {title_q}".strip()
    else:
        term = title_q or artist_q or album_q
    if not term:
        return "", []

    candidates: List[Dict[str, Any]] = []
    # 1. iTunes Search API (free, fast, rich metadata + 600x600 cover art)
    try:
        it_url = "https://itunes.apple.com/search?" + urlencode({"term": term, "entity": "song", "limit": "8"})
        code, body = _http_get_bytes_safe(it_url, timeout=timeout, max_bytes=512 * 1024)
        if code == 200 and body:
            data = _json.loads(body.decode("utf-8", errors="ignore"))
            for r in (data.get("results") or [])[:8]:
                if not isinstance(r, dict):
                    continue
                art100 = str(r.get("artworkUrl100") or "")
                art600 = art100.replace("100x100bb", "600x600bb") if art100 else ""
                rel_date = str(r.get("releaseDate") or "")
                yr_m = re.match(r"(\d{4})", rel_date)
                yr = int(yr_m.group(1)) if yr_m else 0
                tn_raw = int(r.get("trackNumber") or 0)
                dn_raw = int(r.get("discNumber") or 0)
                candidates.append({
                    "source": "iTunes",
                    "title": _clean_tag_text(r.get("trackName") or "", 240),
                    "artist": _clean_tag_text(r.get("artistName") or "", 240),
                    "album": _clean_tag_text(r.get("collectionName") or "", 240),
                    "album_artist": _clean_tag_text(r.get("artistName") or "", 240),
                    "genre": _clean_tag_text(r.get("primaryGenreName") or "", 120),
                    "year": yr if 1900 <= yr <= 2100 else 0,
                    "track_no": tn_raw if 0 < tn_raw < 1000 else 0,
                    "disc_no": dn_raw if 0 < dn_raw < 100 else 0,
                    "duration": round(float(r.get("trackTimeMillis") or 0) / 1000.0, 1),
                    "artwork_thumb_url": art100,
                    "artwork_url": art600 or art100,
                })
    except Exception:
        pass

    # 2. MusicBrainz + Cover Art Archive complement
    try:
        mb_query = f'recording:"{title_q}"' if (title_only and title_q) else (f'recording:"{title_q}"' if title_q else term)
        if not title_only and artist_q and title_q:
            mb_query = f'recording:"{title_q}" AND artist:"{artist_q}"'
        mb_url = "https://musicbrainz.org/ws/2/recording/?" + urlencode({"query": mb_query, "fmt": "json", "limit": "5", "inc": "tags+releases+media"})
        code, body = _http_get_bytes_safe(mb_url, timeout=timeout, max_bytes=512 * 1024)
        if code == 200 and body:
            data = _json.loads(body.decode("utf-8", errors="ignore"))
            for rec in (data.get("recordings") or [])[:5]:
                if not isinstance(rec, dict):
                    continue
                credits = rec.get("artist-credit") or []
                mb_artist = "".join(
                    (str(c.get("name") or "") + str(c.get("joinphrase") or ""))
                    for c in credits if isinstance(c, dict)
                ).strip()
                releases = rec.get("releases") or []
                rel = releases[0] if releases and isinstance(releases[0], dict) else {}
                mb_album = str(rel.get("title") or "")
                mb_id = str(rel.get("id") or "")
                yr_m = re.match(r"(\d{4})", str(rel.get("date") or rec.get("first-release-date") or ""))
                yr = int(yr_m.group(1)) if yr_m else 0
                art_url = f"https://coverartarchive.org/release/{mb_id}/front-500" if mb_id else ""
                mb_track_no, mb_disc_no = _extract_mb_track_disc(rel)
                mb_genre = _extract_mb_genre(rec, rel)
                candidates.append({
                    "source": "MusicBrainz",
                    "title": _clean_tag_text(rec.get("title") or "", 240),
                    "artist": _clean_tag_text(mb_artist, 240),
                    "album": _clean_tag_text(mb_album, 240),
                    "album_artist": _clean_tag_text(mb_artist, 240),
                    "genre": mb_genre,
                    "year": yr if 1900 <= yr <= 2100 else 0,
                    "track_no": mb_track_no,
                    "disc_no": mb_disc_no,
                    "duration": round(float(rec.get("length") or 0) / 1000.0, 1),
                    "artwork_thumb_url": art_url,
                    "artwork_url": art_url,
                })
    except Exception:
        pass

    score_title = title_q or raw_q
    score_artist = "" if title_only else artist_q
    score_album = album_q
    for c in candidates:
        sc, dd = _score_lookup_candidate(score_title, score_artist, score_album, float(duration or 0.0), c)
        c["confidence"] = sc
        c["duration_diff_sec"] = dd
    candidates.sort(key=lambda x: (x.get("confidence", 0), 1 if x.get("artwork_url") else 0), reverse=True)
    return term, candidates


@router.post("/audio-meta/lookup-online")
def lookup_audio_metadata_online(
    payload: AudioMetaOnlineLookupRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Pencarian otomatis metadata lagu & album art dari iTunes Search + MusicBrainz/Cover Art Archive."""
    verify_active_jwt_user(current_user, allow_stream_scope=False)
    term, candidates = _lookup_audio_candidates_core(
        title=payload.title,
        artist=payload.artist,
        album=payload.album,
        duration=payload.duration,
        query=payload.query,
        title_only=payload.title_only,
        album_hint=payload.album_hint,
        artist_hint=payload.artist_hint,
        timeout=5.0,
    )
    if not term:
        raise HTTPException(status_code=400, detail="Masukkan minimal judul lagu untuk mencari metadata.")
    return {"status": "ok", "query_used": term, "candidates": candidates}


@router.post("/audio-meta/artwork")
def update_audio_artwork(
    payload: AudioArtworkUpdateRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Simpan / hapus custom album art untuk file audio server (override cache + opsional embed ffmpeg)."""
    import base64 as _b64

    storage_root = _storage_dir()
    canonical_rel, abs_path = _resolve_storage_or_400(storage_root, payload.path)
    if not canonical_rel:
        raise HTTPException(status_code=400, detail="Path berkas audio wajib diisi.")
    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(current_user, None, None)
    if _is_protected_trash_meta_rel(canonical_rel) or (not is_admin and _is_trash_rel(canonical_rel)):
        raise HTTPException(status_code=403, detail="Tidak diizinkan mengubah album art item di dalam Trash.")
    user_rec = _resolve_caller_user_record(current_user, eff_user)
    db_path = _db_path()
    perm = resolve_effective_path_permission(canonical_rel, user_rec, allowed_list, is_admin, db_path=db_path)
    if not is_admin and perm["level"] not in ("system_admin", "owner", "administrator", "editor", "write", "admin"):
        raise HTTPException(status_code=403, detail="Tidak diizinkan mengubah album art berkas ini.")
    if perm["level"] == "editor":
        caller_uid = user_rec.get("id") if user_rec else None
        up_owner = get_internal_upload_owner(canonical_rel, db_path=db_path)
        if caller_uid is None or not up_owner or int(up_owner["uploaded_by_user_id"]) != int(caller_uid):
            raise HTTPException(status_code=403, detail="Editor hanya diizinkan mengubah album art berkas yang diunggah sendiri.")
    if not os.path.isfile(abs_path):
        raise HTTPException(status_code=404, detail="Berkas audio tidak ditemukan.")

    ovr_path = _audio_cover_override_path(canonical_rel)
    if payload.remove_artwork:
        if os.path.isfile(ovr_path):
            try:
                os.unlink(ovr_path)
            except OSError:
                pass
        return {"status": "ok", "path": canonical_rel, "removed": True, "cover_version": int(time.time() * 1000)}

    raw_bytes = b""
    if payload.artwork_base64:
        b64_str = str(payload.artwork_base64).strip()
        if "," in b64_str and b64_str.startswith("data:"):
            b64_str = b64_str.split(",", 1)[1]
        try:
            raw_bytes = _b64.b64decode(b64_str, validate=False)
        except Exception:
            raise HTTPException(status_code=400, detail="Data gambar album art tidak valid.")
        if len(raw_bytes) > _MAX_ARTWORK_BYTES:
            raise HTTPException(status_code=413, detail="Ukuran gambar maksimal 4 MB.")
    elif payload.artwork_url:
        if not _is_allowed_artwork_url(payload.artwork_url):
            raise HTTPException(status_code=400, detail="Host URL album art tidak diizinkan.")
        code, raw_bytes = _http_get_bytes_safe(
            payload.artwork_url,
            timeout=8.0,
            max_bytes=_MAX_ARTWORK_BYTES,
            restrict_artwork_hosts=True,
        )
        if code != 200 or not raw_bytes:
            raise HTTPException(status_code=400, detail="Gagal mengunduh album art dari provider.")
    else:
        raise HTTPException(status_code=400, detail="Gambar album art wajib diisi.")

    mime = _validate_image_magic(raw_bytes)
    if not mime:
        raise HTTPException(status_code=400, detail="Format gambar tidak didukung (gunakan JPEG, PNG, atau WebP).")

    os.makedirs(_audio_cover_override_dir(), exist_ok=True)
    tmp_img = ovr_path + ".tmp"
    try:
        try:
            from PIL import Image
            import io as _io
            with Image.open(_io.BytesIO(raw_bytes)) as im:
                im = im.convert("RGB")
                im.thumbnail((800, 800))
                im.save(tmp_img, format="JPEG", quality=88)
        except Exception:
            with open(tmp_img, "wb") as f:
                f.write(raw_bytes)
        os.replace(tmp_img, ovr_path)
    finally:
        if os.path.exists(tmp_img):
            try:
                os.unlink(tmp_img)
            except OSError:
                pass

    embedded = False
    if payload.embed_into_file:
        embedded = _embed_cover_via_ffmpeg(abs_path, ovr_path)

    return {
        "status": "ok",
        "path": canonical_rel,
        "embedded": embedded,
        "cover_version": int(time.time() * 1000),
    }


@router.post("/audio-meta/update")
def update_audio_metadata(
    payload: AudioMetaUpdateRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Memperbarui metadata audio (SQLite override + opsional menulis tag langsung ke file via ffmpeg)."""
    storage_root = _storage_dir()
    canonical_rel, abs_path = _resolve_storage_or_400(storage_root, payload.path)
    if not canonical_rel:
        raise HTTPException(status_code=400, detail="Path berkas audio wajib diisi.")
    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(current_user, None, None)
    if _is_protected_trash_meta_rel(canonical_rel) or (not is_admin and _is_trash_rel(canonical_rel)):
        raise HTTPException(status_code=403, detail="Tidak diizinkan mengubah metadata item di dalam Trash.")
    user_rec = _resolve_caller_user_record(current_user, eff_user)
    db_path = _db_path()
    perm = resolve_effective_path_permission(canonical_rel, user_rec, allowed_list, is_admin, db_path=db_path)
    if not is_admin and perm["level"] not in ("system_admin", "owner", "administrator", "editor", "write", "admin"):
        raise HTTPException(status_code=403, detail="Tidak diizinkan mengubah metadata berkas ini.")
    if perm["level"] == "editor":
        caller_uid = user_rec.get("id") if user_rec else None
        up_owner = get_internal_upload_owner(canonical_rel, db_path=db_path)
        if caller_uid is None or not up_owner or int(up_owner["uploaded_by_user_id"]) != int(caller_uid):
            raise HTTPException(status_code=403, detail="Editor hanya diizinkan mengubah metadata berkas yang diunggah sendiri.")
    if not os.path.isfile(abs_path):
        raise HTTPException(status_code=404, detail="Berkas audio tidak ditemukan.")
    ext = os.path.splitext(abs_path)[1].lower()
    if ext not in _WRITABLE_AUDIO_EXTS:
        raise HTTPException(status_code=400, detail="Format berkas audio tidak didukung.")

    _ensure_audio_tags_table(db_path)
    now_ms = int(time.time() * 1000)

    if payload.reset_to_file:
        tags = _extract_audio_text_tags(abs_path)
        st = os.stat(abs_path)
        fsize, mtime_ms = int(st.st_size), int(st.st_mtime * 1000)
        with get_db(db_path) as conn:
            conn.execute(
                """
                INSERT INTO audio_track_tags
                    (rel_path, file_size, mtime_ms, title, artist, album, album_artist,
                     track_no, disc_no, year, genre, composer, comment, lyrics, is_override, is_auto_tagged, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?)
                ON CONFLICT(rel_path) DO UPDATE SET
                    file_size=excluded.file_size,
                    mtime_ms=excluded.mtime_ms,
                    title=excluded.title,
                    artist=excluded.artist,
                    album=excluded.album,
                    album_artist=excluded.album_artist,
                    track_no=excluded.track_no,
                    disc_no=excluded.disc_no,
                    year=excluded.year,
                    genre=excluded.genre,
                    composer=excluded.composer,
                    comment=excluded.comment,
                    lyrics=excluded.lyrics,
                    is_override=0,
                    is_auto_tagged=0,
                    updated_at=excluded.updated_at
                """,
                (
                    canonical_rel, fsize, mtime_ms,
                    tags["title"], tags["artist"], tags["album"], tags["album_artist"],
                    int(tags["track_no"] or 0), int(tags["disc_no"] or 0), int(tags["year"] or 0),
                    tags.get("genre", ""), tags.get("composer", ""), tags.get("comment", ""), tags.get("lyrics", ""),
                    now_ms,
                ),
            )
            conn.commit()
        tags["is_override"] = False
        tags["is_auto_tagged"] = False
        return {
            "status": "ok",
            "path": canonical_rel,
            "tags": tags,
            "file_tags_written": False,
            "file_write_note": "reset",
            "file_size": fsize,
            "mtime_ms": mtime_ms,
        }

    tags = _sanitize_audio_meta_payload(payload)
    file_tags_written = False
    file_write_note = "db_only"
    if payload.write_file_tags:
        file_tags_written, file_write_note = _write_audio_tags_via_ffmpeg(abs_path, tags)

    st = os.stat(abs_path)
    fsize, mtime_ms = int(st.st_size), int(st.st_mtime * 1000)
    is_override_flag = 0 if file_tags_written else 1
    with get_db(db_path) as conn:
        conn.execute(
            """
            INSERT INTO audio_track_tags
                (rel_path, file_size, mtime_ms, title, artist, album, album_artist,
                 track_no, disc_no, year, genre, composer, comment, lyrics, is_override, is_auto_tagged, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
            ON CONFLICT(rel_path) DO UPDATE SET
                file_size=excluded.file_size,
                mtime_ms=excluded.mtime_ms,
                title=excluded.title,
                artist=excluded.artist,
                album=excluded.album,
                album_artist=excluded.album_artist,
                track_no=excluded.track_no,
                disc_no=excluded.disc_no,
                year=excluded.year,
                genre=excluded.genre,
                composer=excluded.composer,
                comment=excluded.comment,
                lyrics=excluded.lyrics,
                is_override=excluded.is_override,
                is_auto_tagged=0,
                updated_at=excluded.updated_at
            """,
            (
                canonical_rel, fsize, mtime_ms,
                tags["title"], tags["artist"], tags["album"], tags["album_artist"],
                int(tags["track_no"] or 0), int(tags["disc_no"] or 0), int(tags["year"] or 0),
                tags["genre"], tags["composer"], tags["comment"], tags["lyrics"],
                is_override_flag, now_ms,
            ),
        )
        conn.commit()

    tags["is_override"] = bool(is_override_flag)
    tags["is_auto_tagged"] = False
    return {
        "status": "ok",
        "path": canonical_rel,
        "tags": tags,
        "file_tags_written": file_tags_written,
        "file_write_note": file_write_note,
        "file_size": fsize,
        "mtime_ms": mtime_ms,
    }









