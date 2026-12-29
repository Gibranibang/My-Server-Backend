"""
Account-Level Music Library Sync Router.
Persists Favorites, Playlists, Play Counts (Most Played), Recently Played,
Last Played (Resume), Server Scan Folders, and Audio Preferences per user_id.
"""

from __future__ import annotations

import json
import os
import re
from collections import deque
from typing import Any, Dict, List, Optional, Set, Tuple

from app import config as app_config
from app.auth import HTTPException, get_current_user, status, verify_active_jwt_user
from app.services.smb_manager import (
    is_storage_path_forbidden,
    resolve_safe_storage_target,
)
from app.database import (
    _MUSIC_STATE_UNSET,
    delete_music_playlist,
    get_music_library_state,
    merge_music_library_legacy,
    record_music_play_event,
    set_music_favorite,
    update_music_user_state,
    upsert_music_playlist,
)
from app.models import (
    MusicFavoriteToggleRequest,
    MusicLibraryMergeRequest,
    MusicPlayEventRequest,
    MusicPlaylistUpsertRequest,
    MusicUserStateUpdateRequest,
)

try:
    from fastapi import APIRouter, Depends
    from pydantic import BaseModel
except ImportError:
    Depends = lambda fn=None: fn

    class BaseModel:
        def __init__(self, **kw: Any):
            for k, v in kw.items():
                setattr(self, k, v)

    class APIRouter:
        def __init__(self, **kw): pass
        def get(self, *a, **kw): return lambda f: f
        def post(self, *a, **kw): return lambda f: f
        def put(self, *a, **kw): return lambda f: f
        def delete(self, *a, **kw): return lambda f: f

router = APIRouter(prefix="/api/v1/music-library", tags=["music-library"])

_SCAN_AUDIO_EXTS = {
    ".mp3", ".flac", ".wav", ".ogg", ".oga", ".opus", ".m4a", ".m4b", ".m4p",
    ".aac", ".wma", ".alac", ".aif", ".aiff", ".ape", ".amr", ".ac3", ".dts",
    ".wv", ".mka", ".mid", ".midi", ".caf", ".dsf",
}
_SCAN_COVER_RE = re.compile(r"^(cover|folder|album|front|artwork|thumb)\.(jpe?g|png|webp)$", re.IGNORECASE)
_SCAN_AUTO_MUSIC_RE = re.compile(
    r"^(music|musik|audio|songs|lagu|flac|mp3|soundtrack|ost|albums|podcasts|audiobooks|downloads|download|downtify)$",
    re.IGNORECASE,
)
_SCAN_AUTO_SKIP_RE = re.compile(
    r"^(\.trash|backup|backups|phone backup|dcim|camera|photos|pictures|screenshots|thumbnails|android|node_modules)$",
    re.IGNORECASE,
)
_SCAN_SYSTEM_SKIP_NAMES = {".trash", ".myserver-backup", ".myserver_thumbs", ".trash_meta.json"}
_SCAN_MAX_DIRS = 12000
_SCAN_MAX_TRACKS = 50000
_SCAN_MAX_DEPTH = 14


class MusicLibraryScanRequest(BaseModel):
    folders: Optional[List[str]] = None


def _parse_allowed_disks(raw: Any) -> Optional[List[str]]:
    if raw is None:
        return None
    if isinstance(raw, list):
        vals = [str(x).strip() for x in raw if str(x).strip()]
        return vals or None
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return None
        try:
            parsed = json.loads(s)
            if isinstance(parsed, list):
                vals = [str(x).strip() for x in parsed if str(x).strip()]
                return vals or None
        except Exception:
            vals = [x.strip() for x in s.split(",") if x.strip()]
            return vals or None
    return None


def _resolve_folder_case_insensitive(storage_root: str, raw_rel: str) -> Tuple[str, str]:
    clean = str(raw_rel or "").replace("\\", "/").strip().strip("/")
    if not clean:
        return "", os.path.realpath(storage_root)
    canon_rel, abs_dir = resolve_safe_storage_target(storage_root, clean)
    if os.path.isdir(abs_dir):
        return canon_rel, abs_dir
    # Fallback: match path segments case-insensitively (e.g. remounted external HDD casing)
    parts = [p for p in canon_rel.split("/") if p and p != "."]
    cur_abs = storage_root
    matched_parts: List[str] = []
    for seg in parts:
        exact = os.path.join(cur_abs, seg)
        if os.path.isdir(exact):
            cur_abs = exact
            matched_parts.append(seg)
            continue
        found = None
        seg_low = seg.lower()
        try:
            with os.scandir(cur_abs) as it:
                for entry in it:
                    try:
                        if entry.name.lower() == seg_low and entry.is_dir(follow_symlinks=False):
                            found = entry.name
                            break
                    except Exception:
                        continue
        except Exception:
            break
        if found is None:
            return canon_rel, abs_dir
        cur_abs = os.path.join(cur_abs, found)
        matched_parts.append(found)
    if matched_parts:
        return resolve_safe_storage_target(storage_root, "/".join(matched_parts))
    return canon_rel, abs_dir


def _scan_server_audio_tree(
    storage_root: str,
    req_folders: Optional[List[str]],
    uname: str,
    allowed_disks: Optional[List[str]],
    is_admin: bool,
) -> Dict[str, Any]:
    root_abs = os.path.abspath(storage_root)
    os.makedirs(root_abs, exist_ok=True)
    manual_folders = [str(f or "").strip() for f in (req_folders or []) if str(f or "").strip()]
    is_manual_mode = len(manual_folders) > 0

    tracks: List[Dict[str, Any]] = []
    dir_covers: Dict[str, str] = {}
    seen_tracks: Set[str] = set()
    visited_inodes: Set[Tuple[int, int]] = set()
    visited_rels: Set[str] = set()
    dirs_scanned = 0
    truncated = False

    def _allowed(rel: str) -> bool:
        if not rel:
            return True
        return not is_storage_path_forbidden(rel, uname, allowed_disks, is_admin=is_admin)

    def _record_entry(rel_path: str, name: str, size: int, mtime: int, parent_rel: str) -> None:
        nonlocal truncated
        if name.startswith(".") or name in _SCAN_SYSTEM_SKIP_NAMES:
            return
        if _SCAN_COVER_RE.match(name):
            if parent_rel not in dir_covers:
                dir_covers[parent_rel] = rel_path
            return
        ext = os.path.splitext(name)[1].lower()
        if ext not in _SCAN_AUDIO_EXTS:
            return
        norm_key = rel_path.lower()
        if norm_key in seen_tracks:
            return
        if len(tracks) >= _SCAN_MAX_TRACKS:
            truncated = True
            return
        seen_tracks.add(norm_key)
        tracks.append({
            "name": name,
            "relative_path": rel_path,
            "size": int(size),
            "mtime": int(mtime),
        })

    def _list_dir_safe(abs_dir: str, rel_dir: str) -> List[Tuple[str, str, bool, int, int]]:
        rows: List[Tuple[str, str, bool, int, int]] = []
        try:
            with os.scandir(abs_dir) as it:
                for entry in it:
                    nm = entry.name
                    if not nm or nm.startswith(".") or nm in _SCAN_SYSTEM_SKIP_NAMES:
                        continue
                    try:
                        is_dir = entry.is_dir(follow_symlinks=False)
                        st = entry.stat(follow_symlinks=False)
                        sz = 0 if is_dir else int(st.st_size)
                        mt = int(st.st_mtime)
                    except Exception:
                        continue
                    sub_rel = f"{rel_dir}/{nm}" if rel_dir else nm
                    if not _allowed(sub_rel):
                        continue
                    rows.append((nm, sub_rel, is_dir, sz, mt))
        except Exception:
            return []
        rows.sort(key=lambda r: (not r[2], r[0].lower()))
        return rows

    queue: deque[Tuple[str, str, int]] = deque()
    if is_manual_mode:
        for raw_f in manual_folders:
            try:
                canon_rel, abs_dir = _resolve_folder_case_insensitive(root_abs, raw_f)
            except ValueError:
                continue
            if canon_rel and not _allowed(canon_rel):
                continue
            if os.path.isdir(abs_dir) and canon_rel not in visited_rels:
                queue.append((canon_rel, abs_dir, 0))
    else:
        auto_music_dirs: List[Tuple[str, str]] = []
        depth1_candidates: List[Tuple[str, str]] = []
        for nm, sub_rel, is_dir, sz, mt in _list_dir_safe(root_abs, ""):
            if not is_dir:
                _record_entry(sub_rel, nm, sz, mt, "")
                continue
            if _SCAN_AUTO_SKIP_RE.match(nm):
                continue
            sub_abs = os.path.join(root_abs, sub_rel)
            if _SCAN_AUTO_MUSIC_RE.match(nm):
                auto_music_dirs.append((sub_rel, sub_abs))
            else:
                depth1_candidates.append((sub_rel, sub_abs))
        fallback_dirs: List[Tuple[str, str]] = []
        for d1_rel, d1_abs in depth1_candidates:
            visited_rels.add(d1_rel)
            dirs_scanned += 1
            for nm, sub_rel, is_dir, sz, mt in _list_dir_safe(d1_abs, d1_rel):
                if not is_dir:
                    _record_entry(sub_rel, nm, sz, mt, d1_rel)
                    continue
                if _SCAN_AUTO_SKIP_RE.match(nm):
                    continue
                sub_abs = os.path.join(root_abs, sub_rel)
                if _SCAN_AUTO_MUSIC_RE.match(nm):
                    auto_music_dirs.append((sub_rel, sub_abs))
                else:
                    fallback_dirs.append((sub_rel, sub_abs))
        seed_dirs = auto_music_dirs if auto_music_dirs else fallback_dirs
        for s_rel, s_abs in seed_dirs:
            visited_rels.discard(s_rel)
            queue.append((s_rel, s_abs, 0))

    while queue:
        if dirs_scanned >= _SCAN_MAX_DIRS or len(tracks) >= _SCAN_MAX_TRACKS:
            truncated = True
            break
        cur_rel, cur_abs, depth = queue.popleft()
        if cur_rel in visited_rels:
            continue
        try:
            st_dir = os.stat(cur_abs, follow_symlinks=False)
            ino_key = (int(st_dir.st_dev), int(st_dir.st_ino))
            if ino_key in visited_inodes:
                continue
            visited_inodes.add(ino_key)
        except Exception:
            continue
        visited_rels.add(cur_rel)
        dirs_scanned += 1

        for nm, sub_rel, is_dir, sz, mt in _list_dir_safe(cur_abs, cur_rel):
            if is_dir:
                if depth >= _SCAN_MAX_DEPTH:
                    continue
                # Only skip AUTO_SKIP_DIR_RE in Auto mode; manual user folders scan all subfolders
                if not is_manual_mode and _SCAN_AUTO_SKIP_RE.match(nm):
                    continue
                sub_abs = os.path.join(cur_abs, nm)
                if os.path.islink(sub_abs):
                    continue
                if sub_rel not in visited_rels:
                    queue.append((sub_rel, sub_abs, depth + 1))
            else:
                _record_entry(sub_rel, nm, sz, mt, cur_rel)

    return {
        "status": "ok",
        "tracks": tracks,
        "dir_covers": dir_covers,
        "dirs_scanned": dirs_scanned,
        "truncated": truncated,
    }


@router.get("/state")
def get_my_music_library_state(current_user: Dict[str, Any] = Depends(get_current_user)):
    """Mengambil seluruh state Music Library milik akun aktif."""
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    uid = int(user_rec["id"])
    return {"status": "ok", **get_music_library_state(uid)}


@router.post("/favorites/toggle")
def toggle_my_music_favorite(
    req: MusicFavoriteToggleRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Menambah, menghapus, atau toggle favorit musik server untuk akun aktif."""
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    uid = int(user_rec["id"])
    try:
        key, is_fav = set_music_favorite(
            user_id=uid,
            track_key=getattr(req, "track_key", ""),
            favorite=getattr(req, "favorite", None),
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    return {"status": "ok", "track_key": key, "is_favorite": is_fav}


@router.post("/playlists")
def upsert_my_music_playlist(
    req: MusicPlaylistUpsertRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Membuat atau memperbarui playlist musik milik akun aktif."""
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    uid = int(user_rec["id"])
    try:
        pl = upsert_music_playlist(
            user_id=uid,
            name=getattr(req, "name", None),
            tracks=getattr(req, "tracks", None),
            playlist_id=getattr(req, "id", None),
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    return {"status": "ok", "playlist": pl}


@router.put("/playlists/{playlist_id}")
def update_my_music_playlist(
    playlist_id: str,
    req: MusicPlaylistUpsertRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Memperbarui nama dan/atau daftar lagu playlist milik akun aktif."""
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    uid = int(user_rec["id"])
    try:
        pl = upsert_music_playlist(
            user_id=uid,
            name=getattr(req, "name", None),
            tracks=getattr(req, "tracks", None),
            playlist_id=playlist_id,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    return {"status": "ok", "playlist": pl}


@router.delete("/playlists/{playlist_id}")
def delete_my_music_playlist(
    playlist_id: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Menghapus playlist musik milik akun aktif."""
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    uid = int(user_rec["id"])
    deleted = delete_music_playlist(user_id=uid, playlist_id=playlist_id)
    return {"status": "ok", "deleted": deleted}


@router.post("/play-event")
def record_my_music_play_event(
    req: MusicPlayEventRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Mencatat event pemutaran lagu (increment Most Played + update Recently Played)."""
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    uid = int(user_rec["id"])
    try:
        res = record_music_play_event(
            user_id=uid,
            track_key=getattr(req, "track_key", ""),
            played_at=getattr(req, "played_at", None),
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    return {"status": "ok", **res}


@router.put("/state")
def update_my_music_user_state(
    req: MusicUserStateUpdateRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Memperbarui last_played, server_folders, dan/atau audio_prefs per akun."""
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    uid = int(user_rec["id"])
    fields_set = getattr(req, "model_fields_set", None) or getattr(req, "__fields_set__", None)

    lp_arg: Any = _MUSIC_STATE_UNSET
    if (fields_set is not None and "last_played" in fields_set) or (fields_set is None and getattr(req, "last_played", None) is not None):
        lp_arg = getattr(req, "last_played", None)

    sf_arg: Any = _MUSIC_STATE_UNSET
    if (fields_set is not None and "server_folders" in fields_set) or (fields_set is None and getattr(req, "server_folders", None) is not None):
        sf_arg = getattr(req, "server_folders", None)

    ap_arg: Any = _MUSIC_STATE_UNSET
    if (fields_set is not None and "audio_prefs" in fields_set) or (fields_set is None and getattr(req, "audio_prefs", None) is not None):
        ap_arg = getattr(req, "audio_prefs", None)

    res = update_music_user_state(
        user_id=uid,
        last_played=lp_arg,
        server_folders=sf_arg,
        audio_prefs=ap_arg,
    )
    return {"status": "ok", **res}


@router.post("/merge")
def merge_my_legacy_music_library(
    req: MusicLibraryMergeRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Migrasi idempoten data lokal lama ke penyimpanan akun server."""
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    uid = int(user_rec["id"])
    payload = {
        "favorites": getattr(req, "favorites", None),
        "playlists": getattr(req, "playlists", None),
        "play_counts": getattr(req, "play_counts", None),
        "recently_played": getattr(req, "recently_played", None),
        "last_played": getattr(req, "last_played", None),
        "server_folders": getattr(req, "server_folders", None),
        "audio_prefs": getattr(req, "audio_prefs", None),
    }
    return {"status": "ok", **merge_music_library_legacy(uid, payload)}


@router.post("/scan")
def scan_my_server_music_library(
    req: Optional[MusicLibraryScanRequest] = None,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Memindai seluruh berkas audio server dalam 1 request (tanpa batas sempit 240 folder) sesuai ACL akun."""
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    uname = str(user_rec.get("username") or "").strip().lower()
    role = str(user_rec.get("role") or "").strip().lower()
    is_admin = bool(role in ("admin", "root") or app_config.is_admin_username(uname))
    allowed = _parse_allowed_disks(user_rec.get("allowed_disks"))
    folders = getattr(req, "folders", None) if req is not None else None
    storage_root = str(getattr(app_config, "STORAGE_DIR", app_config.STORAGE_DIR))
    return _scan_server_audio_tree(storage_root, folders, uname, allowed, is_admin)
