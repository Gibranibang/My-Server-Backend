"""
Independent Share to Mobile Router (My-Server Backend)
Dedicated staging storage in STORAGE_DIR/.myserver_mobile_share (fallback DATA_DIR/mobile_share)
with multi-GB chunked/resumable uploads, direct streaming upload, persistent index.json,
48h TTL cleanup, orphan sweep, and strict per-user isolation.
"""

import asyncio
import hashlib
import json
import mimetypes
import os
import re
import shutil
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse

from app.auth import get_current_user, publish_realtime_event, verify_active_jwt_user
from app.config import DATA_DIR, STORAGE_DIR

router = APIRouter(prefix="/api/v1/mobile-share", tags=["mobile-share"])

_LOCK = threading.Lock()
_TRANSFER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,48}$")
_STREAM_CHUNK_BYTES = 256 * 1024
_DEFAULT_UPLOAD_CHUNK_BYTES = 4 * 1024 * 1024
_TTL_SECONDS = 48 * 3600  # 48 hours
_ORPHAN_SWEEP_INTERVAL = 1800.0
_LAST_ORPHAN_SWEEP = 0.0
_MAX_INDEX_ITEMS_PER_USER = 100


def _resolve_stage_dir() -> str:
    primary = os.path.join(STORAGE_DIR, ".myserver_mobile_share")
    try:
        os.makedirs(primary, exist_ok=True)
        probe = os.path.join(primary, ".write_probe")
        with open(probe, "wb") as f:
            f.write(b"1")
        os.remove(probe)
        return primary
    except OSError:
        fallback = os.path.join(DATA_DIR, "mobile_share")
        os.makedirs(fallback, exist_ok=True)
        return fallback


_STAGE_DIR = _resolve_stage_dir()
_CHUNKS_DIR = os.path.join(_STAGE_DIR, ".chunks")
_INDEX_PATH = os.path.join(_STAGE_DIR, "index.json")
os.makedirs(_CHUNKS_DIR, exist_ok=True)

_STORE: Dict[str, List[Dict[str, Any]]] = {}
_SESSIONS: Dict[str, Dict[str, Any]] = {}


def _user_key(current_user: Dict[str, Any]) -> str:
    return str(current_user.get("username") or current_user.get("sub") or "default").strip().lower()


def migrate_mobile_share_username(old_username: str, new_username: str) -> None:
    """Migrasikan antrean inbox dan sesi chunk mobile_share ketika username diubah."""
    old_u = str(old_username or "").strip().lower()
    new_u = str(new_username or "").strip().lower()
    if not old_u or not new_u or old_u == new_u:
        return
    changed = False
    with _LOCK:
        old_items = _STORE.pop(old_u, None)
        if old_items:
            existing = _STORE.get(new_u)
            if isinstance(existing, list) and existing:
                seen_ids = {str(it.get("id")) for it in existing if isinstance(it, dict) and it.get("id")}
                for it in old_items:
                    if isinstance(it, dict):
                        item_id = str(it.get("id") or "")
                        if not item_id or item_id not in seen_ids:
                            existing.append(it)
                            if item_id:
                                seen_ids.add(item_id)
            else:
                _STORE[new_u] = list(old_items)
            changed = True
        for sess in _SESSIONS.values():
            if isinstance(sess, dict) and str(sess.get("user") or "").strip().lower() == old_u:
                sess["user"] = new_u
                changed = True
        if changed:
            _save_index_locked()


def _safe_filename(raw: Optional[str], fallback: str) -> str:
    name = os.path.basename(str(raw or "").replace("\\", "/").strip())
    if not name or name in (".", ".."):
        return fallback
    return name[:240]


def _validate_transfer_id(transfer_id: str) -> str:
    clean = str(transfer_id or "").strip()
    if not _TRANSFER_ID_RE.match(clean):
        raise HTTPException(status_code=400, detail="Invalid transfer_id.")
    return clean


def _remove_file_safe(fp: Optional[str]) -> None:
    if fp and os.path.isfile(fp):
        try:
            os.remove(fp)
        except OSError:
            pass


def _remove_dir_safe(dp: Optional[str]) -> None:
    if dp and os.path.isdir(dp):
        shutil.rmtree(dp, ignore_errors=True)


def _save_index_locked() -> None:
    tmp_path = f"{_INDEX_PATH}.tmp.{os.getpid()}"
    try:
        os.makedirs(_STAGE_DIR, exist_ok=True)
        payload = {"version": 1, "items": _STORE, "sessions": _SESSIONS}
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, _INDEX_PATH)
    except OSError:
        _remove_file_safe(tmp_path)


def _load_index_locked() -> None:
    if not os.path.isfile(_INDEX_PATH):
        return
    try:
        with open(_INDEX_PATH, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            items_map = raw.get("items")
            sessions_map = raw.get("sessions")
            if isinstance(items_map, dict):
                _STORE.clear()
                for uk, arr in items_map.items():
                    if isinstance(arr, list):
                        _STORE[str(uk)] = [it for it in arr if isinstance(it, dict) and it.get("id")]
            if isinstance(sessions_map, dict):
                _SESSIONS.clear()
                for tid, sess in sessions_map.items():
                    if isinstance(sess, dict) and sess.get("transfer_id"):
                        _SESSIONS[str(tid)] = sess
    except Exception:
        pass


def _prune_expired_locked(user_k: Optional[str] = None, now_ts: Optional[int] = None) -> bool:
    now = int(time.time()) if now_ts is None else now_ts
    cutoff = now - _TTL_SECONDS
    changed = False
    keys = [user_k] if user_k is not None else list(_STORE.keys())
    for uk in keys:
        bucket = _STORE.get(uk)
        if not bucket:
            continue
        kept: List[Dict[str, Any]] = []
        for it in bucket:
            fp = it.get("file_path") or ""
            created = int(it.get("created_at") or 0)
            if created < cutoff or (fp and not os.path.isfile(fp)):
                _remove_file_safe(fp)
                changed = True
            else:
                kept.append(it)
        if len(kept) != len(bucket):
            _STORE[uk] = kept
            changed = True

    stale_sids = [
        tid for tid, s in _SESSIONS.items()
        if int(s.get("updated_at") or s.get("created_at") or 0) < cutoff
    ]
    for tid in stale_sids:
        _SESSIONS.pop(tid, None)
        _remove_dir_safe(os.path.join(_CHUNKS_DIR, tid))
        changed = True
    return changed


def _sweep_orphans(force: bool = False) -> int:
    global _LAST_ORPHAN_SWEEP
    now = time.time()
    if not force and (now - _LAST_ORPHAN_SWEEP) < _ORPHAN_SWEEP_INTERVAL:
        return 0
    _LAST_ORPHAN_SWEEP = now
    removed = 0
    with _LOCK:
        if _prune_expired_locked(None, int(now)):
            _save_index_locked()
        active_files = {
            os.path.abspath(it["file_path"])
            for bucket in _STORE.values()
            for it in bucket
            if it.get("file_path")
        }
        active_files.add(os.path.abspath(_INDEX_PATH))
        active_sessions = set(_SESSIONS.keys())

    try:
        for entry in os.scandir(_STAGE_DIR):
            if not entry.is_file():
                continue
            if entry.name.startswith(".write_probe"):
                continue
            full_p = os.path.abspath(entry.path)
            if full_p not in active_files:
                try:
                    age = now - entry.stat().st_mtime
                    if force or age > 300:
                        os.remove(full_p)
                        removed += 1
                except OSError:
                    pass
    except OSError:
        pass

    try:
        for entry in os.scandir(_CHUNKS_DIR):
            if not entry.is_dir():
                continue
            if entry.name not in active_sessions:
                try:
                    age = now - entry.stat().st_mtime
                    if force or age > 3600:
                        shutil.rmtree(entry.path, ignore_errors=True)
                        removed += 1
                except OSError:
                    pass
    except OSError:
        pass
    return removed


def _public_item(item: Dict[str, Any]) -> Dict[str, Any]:
    tid = str(item["id"])
    fname = str(item.get("filename") or "shared_file")
    return {
        "id": tid,
        "transfer_id": tid,
        "kind": "file",
        "mime_type": item.get("mime_type") or "application/octet-stream",
        "filename": fname,
        "original_name": item.get("original_name") or fname,
        "is_folder_archive": bool(item.get("is_folder_archive", False)),
        "size_bytes": int(item.get("size_bytes") or 0),
        "device_name": item.get("device_name") or "Desktop",
        "device_id": item.get("device_id") or "",
        "target_device_id": item.get("target_device_id") or "",
        "content_hash": item.get("content_hash") or "",
        "created_at": int(item.get("created_at") or 0),
        "download_url": f"/api/v1/mobile-share/download/{tid}",
    }


def _append_item_locked(user_k: str, item: Dict[str, Any]) -> None:
    _prune_expired_locked(user_k)
    bucket = _STORE.setdefault(user_k, [])
    bucket.insert(0, item)
    while len(bucket) > _MAX_INDEX_ITEMS_PER_USER:
        evicted = bucket.pop()
        _remove_file_safe(evicted.get("file_path"))
    _save_index_locked()


def reconfigure_stage_dir(stage_dir: str) -> None:
    """Reconfigure staging directory (used by unit tests)."""
    global _STAGE_DIR, _CHUNKS_DIR, _INDEX_PATH
    with _LOCK:
        _STAGE_DIR = os.path.abspath(stage_dir)
        _CHUNKS_DIR = os.path.join(_STAGE_DIR, ".chunks")
        _INDEX_PATH = os.path.join(_STAGE_DIR, "index.json")
        os.makedirs(_CHUNKS_DIR, exist_ok=True)
        _STORE.clear()
        _SESSIONS.clear()
        _load_index_locked()


with _LOCK:
    _load_index_locked()
_sweep_orphans(force=True)


@router.post("/init")
def init_mobile_share(
    payload: Dict[str, Any] = Body(...),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Initialize a chunked multi-GB Share to Mobile upload session."""
    verify_active_jwt_user(current_user, allow_stream_scope=False)
    user_k = _user_key(current_user)
    raw_fname = str(payload.get("filename") or "").strip()
    if not raw_fname:
        raise HTTPException(status_code=400, detail="filename is required.")
    fname = _safe_filename(raw_fname, "shared_file")
    orig_name = _safe_filename(payload.get("original_name") or fname, fname)
    is_folder = bool(payload.get("is_folder_archive", False))
    try:
        size_bytes = max(0, int(payload.get("size_bytes") or 0))
    except (TypeError, ValueError):
        size_bytes = 0
    try:
        req_chunk = int(payload.get("chunk_size") or _DEFAULT_UPLOAD_CHUNK_BYTES)
    except (TypeError, ValueError):
        req_chunk = _DEFAULT_UPLOAD_CHUNK_BYTES
    chunk_size = max(256 * 1024, min(16 * 1024 * 1024, req_chunk))
    mime = str(payload.get("mime_type") or "").strip() or (
        mimetypes.guess_type(fname)[0] or "application/octet-stream"
    )
    device_name = str(payload.get("device_name") or "Desktop").strip()[:64]
    device_id = str(payload.get("device_id") or "").strip()[:64]
    target_device_id = str(payload.get("target_device_id") or "").strip()[:80]

    tid = uuid.uuid4().hex[:16]
    sess_dir = os.path.join(_CHUNKS_DIR, tid)
    os.makedirs(sess_dir, exist_ok=True)
    now = int(time.time())
    session = {
        "transfer_id": tid,
        "user": user_k,
        "filename": fname,
        "original_name": orig_name,
        "is_folder_archive": is_folder,
        "size_bytes": size_bytes,
        "chunk_size": chunk_size,
        "mime_type": mime,
        "device_name": device_name,
        "device_id": device_id,
        "target_device_id": target_device_id,
        "created_at": now,
        "updated_at": now,
    }
    with _LOCK:
        _SESSIONS[tid] = session
        _save_index_locked()

    return {
        "status": "ok",
        "transfer_id": tid,
        "chunk_size": chunk_size,
        "uploaded_chunks": [],
    }


@router.post("/chunk/{transfer_id}")
async def upload_mobile_share_chunk(
    transfer_id: str,
    chunk_index: int = Form(...),
    file: UploadFile = File(...),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Stream a single chunk of a Share to Mobile upload atomically."""
    verify_active_jwt_user(current_user, allow_stream_scope=False)
    user_k = _user_key(current_user)
    tid = _validate_transfer_id(transfer_id)
    if chunk_index < 0 or chunk_index > 200000:
        raise HTTPException(status_code=400, detail="Invalid chunk_index.")

    with _LOCK:
        sess = _SESSIONS.get(tid)
        if not sess or sess.get("user") != user_k:
            raise HTTPException(status_code=404, detail="Transfer session not found.")
        sess["updated_at"] = int(time.time())

    sess_dir = os.path.join(_CHUNKS_DIR, tid)
    await asyncio.to_thread(os.makedirs, sess_dir, exist_ok=True)
    final_part = os.path.join(sess_dir, f"chunk_{chunk_index:06d}.part")
    tmp_part = f"{final_part}.tmp.{uuid.uuid4().hex[:6]}"
    written = 0
    f_out = None
    try:
        f_out = await asyncio.to_thread(open, tmp_part, "wb")
        while True:
            data = await file.read(_STREAM_CHUNK_BYTES)
            if not data:
                break
            await asyncio.to_thread(f_out.write, data)
            written += len(data)
        await asyncio.to_thread(f_out.close)
        f_out = None
        if written <= 0:
            _remove_file_safe(tmp_part)
            raise HTTPException(status_code=400, detail="Empty chunk.")
        await asyncio.to_thread(os.replace, tmp_part, final_part)
    except HTTPException:
        if f_out is not None:
            await asyncio.to_thread(f_out.close)
        _remove_file_safe(tmp_part)
        raise
    except Exception as exc:
        if f_out is not None:
            await asyncio.to_thread(f_out.close)
        _remove_file_safe(tmp_part)
        raise HTTPException(status_code=500, detail=str(exc))

    return {
        "status": "ok",
        "transfer_id": tid,
        "chunk_index": chunk_index,
        "bytes_written": written,
    }


@router.post("/complete/{transfer_id}")
def complete_mobile_share(
    transfer_id: str,
    payload: Dict[str, Any] = Body(...),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Merge uploaded chunks sequentially into final staged file and notify mobile."""
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    user_k = _user_key(current_user)
    tid = _validate_transfer_id(transfer_id)
    try:
        total_chunks = int(payload.get("total_chunks") or 0)
    except (TypeError, ValueError):
        total_chunks = 0
    if total_chunks <= 0:
        raise HTTPException(status_code=400, detail="total_chunks must be positive.")

    with _LOCK:
        sess = _SESSIONS.get(tid)
        if not sess or sess.get("user") != user_k:
            raise HTTPException(status_code=404, detail="Transfer session not found.")
        if sess.get("completing"):
            raise HTTPException(status_code=409, detail="Transfer completion already in progress.")
        sess["completing"] = True
        sess_copy = dict(sess)

    sess_dir = os.path.join(_CHUNKS_DIR, tid)
    os.makedirs(_STAGE_DIR, exist_ok=True)
    safe_user_tag = re.sub(r"[^a-z0-9_-]", "_", user_k)[:24] or "user"
    final_path = os.path.join(_STAGE_DIR, f"{safe_user_tag}_{tid}.bin")
    tmp_final = f"{final_path}.tmp.{uuid.uuid4().hex[:6]}"
    hasher = hashlib.sha256()
    total_written = 0
    try:
        for idx in range(total_chunks):
            part_p = os.path.join(sess_dir, f"chunk_{idx:06d}.part")
            if not os.path.isfile(part_p):
                raise HTTPException(status_code=400, detail=f"Missing chunk {idx}.")
        with open(tmp_final, "wb") as f_out:
            for idx in range(total_chunks):
                part_p = os.path.join(sess_dir, f"chunk_{idx:06d}.part")
                with open(part_p, "rb") as f_in:
                    while True:
                        buf = f_in.read(_STREAM_CHUNK_BYTES)
                        if not buf:
                            break
                        hasher.update(buf)
                        f_out.write(buf)
                        total_written += len(buf)
            f_out.flush()
            os.fsync(f_out.fileno())
        os.replace(tmp_final, final_path)
    except HTTPException:
        _remove_file_safe(tmp_final)
        with _LOCK:
            if tid in _SESSIONS:
                _SESSIONS[tid]["completing"] = False
        raise
    except Exception as exc:
        _remove_file_safe(tmp_final)
        with _LOCK:
            if tid in _SESSIONS:
                _SESSIONS[tid]["completing"] = False
        raise HTTPException(status_code=500, detail=str(exc))

    item = {
        "id": tid,
        "kind": "file",
        "mime_type": sess_copy.get("mime_type") or "application/octet-stream",
        "filename": sess_copy.get("filename") or f"shared_{tid}",
        "original_name": sess_copy.get("original_name") or sess_copy.get("filename") or f"shared_{tid}",
        "is_folder_archive": bool(sess_copy.get("is_folder_archive", False)),
        "size_bytes": total_written,
        "file_path": final_path,
        "device_name": sess_copy.get("device_name") or "Desktop",
        "device_id": sess_copy.get("device_id") or "",
        "target_device_id": str(sess_copy.get("target_device_id") or "").strip()[:80],
        "content_hash": hasher.hexdigest(),
        "created_at": int(time.time()),
    }
    with _LOCK:
        _SESSIONS.pop(tid, None)
        _append_item_locked(user_k, item)
    _remove_dir_safe(sess_dir)
    _sweep_orphans(force=False)

    pub = _public_item(item)
    target_dev = str(item.get("target_device_id") or "").strip() or None
    publish_realtime_event("mobile_file_shared", {"user": user_k, "item": pub}, target_username=user_k, target_device_id=target_dev)
    try:
        from app.routers.notifications import emit_notification
        src = str(pub.get("device_name") or "Desktop")
        lbl = str(pub.get("original_name") or pub.get("filename") or "file")
        emit_notification(
            int(user_rec["id"]),
            title=f"Shared from {src}",
            message=lbl,
            variant="info",
            category="share",
            dedupe_key=f"share:{pub.get('id') or lbl}",
            action={"modal": "quickShare"},
            target_username=user_k,
        )
    except Exception:
        pass
    return {"status": "ok", "item": pub}


@router.post("/upload")
async def direct_upload_mobile_share(
    request: Request,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Direct streaming multipart upload (no 512 MB cap) for Share to Mobile."""
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    user_k = _user_key(current_user)
    form = await request.form()
    upload = form.get("file")
    if upload is None or not hasattr(upload, "read"):
        raise HTTPException(status_code=400, detail="Missing file.")

    tid = uuid.uuid4().hex[:16]
    fname = _safe_filename(getattr(upload, "filename", None), f"shared_{tid}.bin")
    orig_name = _safe_filename(str(form.get("original_name") or fname), fname)
    is_folder = str(form.get("is_folder_archive") or "").strip().lower() in ("1", "true", "yes")
    mime = getattr(upload, "content_type", None) or (mimetypes.guess_type(fname)[0] or "application/octet-stream")
    device_name = str(form.get("device_name") or "Desktop").strip()[:64]
    device_id = str(form.get("device_id") or "").strip()[:64]
    target_device_id = str(form.get("target_device_id") or "").strip()[:80]

    await asyncio.to_thread(os.makedirs, _STAGE_DIR, exist_ok=True)
    safe_user_tag = re.sub(r"[^a-z0-9_-]", "_", user_k)[:24] or "user"
    final_path = os.path.join(_STAGE_DIR, f"{safe_user_tag}_{tid}.bin")
    tmp_final = f"{final_path}.tmp.{uuid.uuid4().hex[:6]}"
    hasher = hashlib.sha256()
    written = 0
    f_out = None
    try:
        f_out = await asyncio.to_thread(open, tmp_final, "wb")
        while True:
            chunk = await upload.read(_STREAM_CHUNK_BYTES)
            if not chunk:
                break
            hasher.update(chunk)
            await asyncio.to_thread(f_out.write, chunk)
            written += len(chunk)
        await asyncio.to_thread(f_out.close)
        f_out = None
        if written <= 0:
            _remove_file_safe(tmp_final)
            raise HTTPException(status_code=400, detail="Shared file is empty.")
        await asyncio.to_thread(os.replace, tmp_final, final_path)
    except HTTPException:
        if f_out is not None:
            await asyncio.to_thread(f_out.close)
        _remove_file_safe(tmp_final)
        raise
    except Exception as exc:
        if f_out is not None:
            await asyncio.to_thread(f_out.close)
        _remove_file_safe(tmp_final)
        raise HTTPException(status_code=500, detail=str(exc))

    item = {
        "id": tid,
        "kind": "file",
        "mime_type": mime,
        "filename": fname,
        "original_name": orig_name,
        "is_folder_archive": is_folder,
        "size_bytes": written,
        "file_path": final_path,
        "device_name": device_name,
        "device_id": device_id,
        "target_device_id": target_device_id,
        "content_hash": hasher.hexdigest(),
        "created_at": int(time.time()),
    }
    with _LOCK:
        _append_item_locked(user_k, item)
    _sweep_orphans(force=False)

    pub = _public_item(item)
    publish_realtime_event("mobile_file_shared", {"user": user_k, "item": pub}, target_username=user_k, target_device_id=(target_device_id or None))
    try:
        from app.routers.notifications import emit_notification
        src = str(pub.get("device_name") or "Desktop")
        lbl = str(pub.get("original_name") or pub.get("filename") or "file")
        emit_notification(
            int(user_rec["id"]),
            title=f"Shared from {src}",
            message=lbl,
            variant="info",
            category="share",
            dedupe_key=f"share:{pub.get('id') or lbl}",
            action={"modal": "quickShare"},
            target_username=user_k,
        )
    except Exception:
        pass
    return {"status": "ok", "item": pub}


@router.post("/from-storage")
def stage_mobile_share_from_storage(
    payload: Dict[str, Any] = Body(...),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Stage an existing server storage file directly into Mobile Share inbox (for HP->HP / PC->HP / Web->HP)."""
    from app.routers.storage import (
        _resolve_storage_or_400,
        _storage_dir,
        _resolve_authenticated_acl,
        _resolve_caller_user_record,
        _db_path,
        resolve_effective_path_permission,
    )

    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    user_k = _user_key(current_user)
    raw_path = str(payload.get("path") or "").strip()
    if not raw_path:
        raise HTTPException(status_code=400, detail="Path is required.")
    storage_root = _storage_dir()
    eff_user, allowed_list, is_admin = _resolve_authenticated_acl(current_user, None, None)
    caller_rec = _resolve_caller_user_record(current_user, eff_user)
    rel_p, abs_p = _resolve_storage_or_400(storage_root, raw_path)
    if not rel_p:
        raise HTTPException(status_code=400, detail="Invalid path.")
    perm = resolve_effective_path_permission(rel_p, caller_rec, allowed_list, is_admin, db_path=_db_path())
    if perm["level"] == "none":
        raise HTTPException(status_code=403, detail="Access denied for this path.")
    if not os.path.isfile(abs_p):
        raise HTTPException(status_code=404, detail="File not found (only individual files are supported).")

    target_device_id = str(payload.get("target_device_id") or "").strip()[:80]
    sender_device_id = str(payload.get("sender_device_id") or payload.get("device_id") or "").strip()[:64]
    device_name = str(payload.get("device_name") or "Device").strip()[:64]
    tid = uuid.uuid4().hex[:16]
    fname = _safe_filename(os.path.basename(abs_p), f"shared_{tid}.bin")
    mime = mimetypes.guess_type(fname)[0] or "application/octet-stream"

    os.makedirs(_STAGE_DIR, exist_ok=True)
    safe_user_tag = re.sub(r"[^a-z0-9_-]", "_", user_k)[:24] or "user"
    final_path = os.path.join(_STAGE_DIR, f"{safe_user_tag}_{tid}.bin")
    tmp_final = f"{final_path}.tmp.{uuid.uuid4().hex[:6]}"
    hasher = hashlib.sha256()
    written = 0
    try:
        with open(abs_p, "rb") as f_in, open(tmp_final, "wb") as f_out:
            while True:
                buf = f_in.read(_STREAM_CHUNK_BYTES)
                if not buf:
                    break
                hasher.update(buf)
                f_out.write(buf)
                written += len(buf)
            f_out.flush()
            os.fsync(f_out.fileno())
        if written <= 0:
            _remove_file_safe(tmp_final)
            raise HTTPException(status_code=400, detail="File is empty.")
        os.replace(tmp_final, final_path)
    except HTTPException:
        _remove_file_safe(tmp_final)
        raise
    except Exception as exc:
        _remove_file_safe(tmp_final)
        raise HTTPException(status_code=500, detail=str(exc))

    item = {
        "id": tid,
        "kind": "file",
        "mime_type": mime,
        "filename": fname,
        "original_name": fname,
        "is_folder_archive": False,
        "size_bytes": written,
        "file_path": final_path,
        "device_name": device_name,
        "device_id": sender_device_id,
        "target_device_id": target_device_id,
        "content_hash": hasher.hexdigest(),
        "created_at": int(time.time()),
    }
    with _LOCK:
        _append_item_locked(user_k, item)
    _sweep_orphans(force=False)

    pub = _public_item(item)
    publish_realtime_event("mobile_file_shared", {"user": user_k, "item": pub}, target_username=user_k, target_device_id=(target_device_id or None))
    try:
        from app.routers.notifications import emit_notification
        emit_notification(
            int(user_rec["id"]),
            title=f"Shared from {device_name}",
            message=fname,
            variant="info",
            category="share",
            dedupe_key=f"share:{tid}",
            action={"modal": "quickShare"},
            target_username=user_k,
        )
    except Exception:
        pass
    return {"status": "ok", "item": pub}


@router.get("/inbox")
def get_mobile_share_inbox(
    device_id: str = "",
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Return staged Share to Mobile items for the authenticated user (optionally filtered by target_device_id)."""
    verify_active_jwt_user(current_user, allow_stream_scope=False)
    user_k = _user_key(current_user)
    caller_dev = str(device_id or "").strip()
    with _LOCK:
        if _prune_expired_locked(user_k):
            _save_index_locked()
        bucket = _STORE.get(user_k) or []
        filtered = []
        for it in bucket:
            if caller_dev:
                t_dev = str(it.get("target_device_id") or "").strip()
                s_dev = str(it.get("device_id") or "").strip()
                if t_dev and t_dev != caller_dev:
                    continue
                if not t_dev and s_dev and s_dev == caller_dev:
                    continue
            filtered.append(_public_item(it))
        items = filtered
    _sweep_orphans(force=False)
    return {"status": "ok", "items": items}


@router.get("/download/{transfer_id}")
def download_mobile_share_item(
    transfer_id: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Stream a staged Share to Mobile item with Content-Length and range support."""
    verify_active_jwt_user(current_user, allow_stream_scope=False)
    user_k = _user_key(current_user)
    tid = _validate_transfer_id(transfer_id)
    with _LOCK:
        if _prune_expired_locked(user_k):
            _save_index_locked()
        bucket = _STORE.get(user_k) or []
        found = next((it for it in bucket if str(it.get("id")) == tid), None)
    if not found or not os.path.isfile(found.get("file_path") or ""):
        raise HTTPException(status_code=404, detail="Shared file not found.")
    return FileResponse(
        path=found["file_path"],
        media_type=found.get("mime_type") or "application/octet-stream",
        filename=found.get("filename") or "shared_file",
    )


@router.delete("/inbox")
def clear_mobile_share_inbox(current_user: Dict[str, Any] = Depends(get_current_user)):
    """Delete all Share to Mobile staged files for the authenticated user."""
    verify_active_jwt_user(current_user, allow_stream_scope=False)
    user_k = _user_key(current_user)
    with _LOCK:
        removed_items = _STORE.pop(user_k, [])
        _save_index_locked()
    for it in removed_items:
        _remove_file_safe(it.get("file_path"))
    publish_realtime_event(
        "mobile_share_updated",
        {"user": user_k, "cleared": True},
        target_username=user_k,
    )
    return {"status": "ok", "deleted_count": len(removed_items)}


@router.delete("/{transfer_id}")
def delete_mobile_share_item(
    transfer_id: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Delete a single Share to Mobile staged file for the authenticated user."""
    verify_active_jwt_user(current_user, allow_stream_scope=False)
    user_k = _user_key(current_user)
    tid = _validate_transfer_id(transfer_id)
    removed = None
    with _LOCK:
        _prune_expired_locked(user_k)
        bucket = _STORE.get(user_k) or []
        for idx, it in enumerate(bucket):
            if str(it.get("id")) == tid:
                removed = bucket.pop(idx)
                break
        if removed:
            _save_index_locked()
    if not removed:
        raise HTTPException(status_code=404, detail="Shared file not found.")
    _remove_file_safe(removed.get("file_path"))
    publish_realtime_event(
        "mobile_share_updated",
        {"user": user_k, "deleted": tid},
        target_username=user_k,
    )
    return {"status": "ok", "deleted": tid}
