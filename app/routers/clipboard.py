"""
Universal Clipboard & Screenshot Sync Router (MyServer Backend v2.5.9)
Allows instant text and screenshot/image sync across Android, Desktop, and Web
using per-user isolated ring buffers, 24h auto-expiry, and real-time SSE broadcasts.
"""

import hashlib
import os
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response

from app.auth import get_current_user, publish_realtime_event, verify_active_jwt_user
from app.config import DATA_DIR

router = APIRouter(prefix="/api/v1/clipboard", tags=["clipboard"])

_CLIP_LOCK = threading.Lock()
_CLIP_STORE: Dict[str, List[Dict[str, Any]]] = {}
_MAX_ITEMS_PER_USER = 20
_MAX_IMAGE_BYTES = 15 * 1024 * 1024
_MAX_MOBILE_SHARE_BYTES = 512 * 1024 * 1024
_STREAM_CHUNK_BYTES = 256 * 1024
_CLIP_TTL_SECONDS = 86400  # 24 hours
_ORPHAN_SWEEP_INTERVAL = 900  # 15 minutes
_LAST_ORPHAN_SWEEP = 0.0
_CLIP_MEDIA_DIR = os.path.join(DATA_DIR, "clipboard_media")
os.makedirs(_CLIP_MEDIA_DIR, exist_ok=True)


def _remove_file_safe(fp: Optional[str]) -> None:
    if fp and os.path.isfile(fp):
        try:
            os.remove(fp)
        except OSError:
            pass


def _prune_expired_locked(user_k: str, now_ts: Optional[int] = None) -> None:
    now = int(time.time()) if now_ts is None else now_ts
    bucket = _CLIP_STORE.get(user_k)
    if not bucket:
        return
    cutoff = now - _CLIP_TTL_SECONDS
    kept: List[Dict[str, Any]] = []
    for it in bucket:
        if int(it.get("created_at") or 0) < cutoff:
            _remove_file_safe(it.get("file_path"))
        else:
            kept.append(it)
    _CLIP_STORE[user_k] = kept


def _sweep_orphan_media(force: bool = False) -> int:
    global _LAST_ORPHAN_SWEEP
    now = time.time()
    if not force and (now - _LAST_ORPHAN_SWEEP) < _ORPHAN_SWEEP_INTERVAL:
        return 0
    _LAST_ORPHAN_SWEEP = now
    removed = 0
    with _CLIP_LOCK:
        active_paths = {
            os.path.abspath(it["file_path"])
            for bucket in _CLIP_STORE.values()
            for it in bucket
            if it.get("file_path")
        }
    try:
        for entry in os.scandir(_CLIP_MEDIA_DIR):
            if not entry.is_file():
                continue
            full_path = os.path.abspath(entry.path)
            if full_path not in active_paths:
                try:
                    age = now - entry.stat().st_mtime
                    if force or age > 60:
                        os.remove(full_path)
                        removed += 1
                except OSError:
                    pass
    except OSError:
        pass
    return removed


_sweep_orphan_media(force=True)


def _user_key(current_user: Dict[str, Any]) -> str:
    return str(current_user.get("username") or current_user.get("sub") or "default").strip().lower()


def _public_item(item: Dict[str, Any]) -> Dict[str, Any]:
    out = {
        "id": item["id"],
        "kind": item["kind"],
        "device_name": item.get("device_name") or "Device",
        "device_id": item.get("device_id") or "",
        "content_hash": item.get("content_hash") or "",
        "created_at": item["created_at"],
    }
    if item["kind"] == "text":
        out["text"] = item.get("text", "")
    elif item["kind"] == "file":
        out["mime_type"] = item.get("mime_type", "application/octet-stream")
        out["filename"] = item.get("filename", "shared_file")
        out["original_name"] = item.get("original_name") or out["filename"]
        out["is_folder_archive"] = bool(item.get("is_folder_archive", False))
        out["size_bytes"] = item.get("size_bytes", 0)
        out["download_url"] = f"/api/v1/clipboard/file/{item['id']}"
    else:
        out["mime_type"] = item.get("mime_type", "image/png")
        out["filename"] = item.get("filename", "screenshot.png")
        out["size_bytes"] = item.get("size_bytes", 0)
        out["image_url"] = f"/api/v1/clipboard/image/{item['id']}"
    return out


def _append_item(user_k: str, item: Dict[str, Any]) -> None:
    with _CLIP_LOCK:
        _prune_expired_locked(user_k)
        bucket = _CLIP_STORE.setdefault(user_k, [])
        bucket.insert(0, item)
        while len(bucket) > _MAX_ITEMS_PER_USER:
            evicted = bucket.pop()
            _remove_file_safe(evicted.get("file_path"))
    _sweep_orphan_media(force=False)


@router.post("/push")
async def push_clipboard(
    request: Request,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Push text (application/json) or image/screenshot (multipart/form-data) to Universal Clipboard."""
    verify_active_jwt_user(current_user, allow_stream_scope=False)
    user_k = _user_key(current_user)
    ctype = (request.headers.get("content-type") or "").lower()

    if "multipart/form-data" in ctype:
        form = await request.form()
        upload = form.get("file")
        mode = str(form.get("mode") or "").strip().lower()
        device_name = str(form.get("device_name") or "Android").strip()[:64]
        device_id = str(form.get("device_id") or "").strip()[:64]
        if upload is None or not hasattr(upload, "read"):
            raise HTTPException(status_code=400, detail="Missing file.")

        if mode == "mobile_share":
            clip_id = uuid.uuid4().hex[:16]
            mime = getattr(upload, "content_type", None) or "application/octet-stream"
            fname = os.path.basename(getattr(upload, "filename", None) or f"shared_{clip_id}.bin")
            orig_name = os.path.basename(str(form.get("original_name") or fname).strip()) or fname
            is_folder_archive = str(form.get("is_folder_archive") or "").strip().lower() in ("1", "true", "yes")
            file_path = os.path.join(_CLIP_MEDIA_DIR, f"{user_k}_mob_{clip_id}.bin")
            hasher = hashlib.sha256()
            written = 0
            try:
                with open(file_path, "wb") as f:
                    while True:
                        chunk = await upload.read(_STREAM_CHUNK_BYTES)
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > _MAX_MOBILE_SHARE_BYTES:
                            raise HTTPException(status_code=413, detail="File exceeds 512 MB limit.")
                        hasher.update(chunk)
                        f.write(chunk)
            except HTTPException:
                _remove_file_safe(file_path)
                raise
            except Exception as exc:
                _remove_file_safe(file_path)
                raise HTTPException(status_code=500, detail=str(exc))

            if written <= 0:
                _remove_file_safe(file_path)
                raise HTTPException(status_code=400, detail="Shared file is empty.")

            item = {
                "id": clip_id,
                "kind": "file",
                "mime_type": mime,
                "filename": fname,
                "original_name": orig_name,
                "is_folder_archive": is_folder_archive,
                "size_bytes": written,
                "file_path": file_path,
                "device_name": device_name,
                "device_id": device_id,
                "content_hash": hasher.hexdigest(),
                "created_at": int(time.time()),
            }
            _append_item(user_k, item)
            pub = _public_item(item)
            publish_realtime_event("mobile_file_shared", {"user": user_k, "item": pub}, target_username=user_k)
            return {"status": "ok", "item": pub}

        raw = await upload.read()
        if not raw:
            raise HTTPException(status_code=400, detail="Image file is empty.")
        if len(raw) > _MAX_IMAGE_BYTES:
            raise HTTPException(status_code=413, detail="Image exceeds 15 MB limit.")

        clip_id = uuid.uuid4().hex[:16]
        mime = getattr(upload, "content_type", None) or "image/png"
        fname = os.path.basename(getattr(upload, "filename", None) or f"clip_{clip_id}.png")
        file_path = os.path.join(_CLIP_MEDIA_DIR, f"{user_k}_{clip_id}.bin")
        with open(file_path, "wb") as f:
            f.write(raw)

        item = {
            "id": clip_id,
            "kind": "image",
            "mime_type": mime,
            "filename": fname,
            "size_bytes": len(raw),
            "file_path": file_path,
            "device_name": device_name,
            "device_id": device_id,
            "content_hash": hashlib.sha256(raw).hexdigest(),
            "created_at": int(time.time()),
        }
        _append_item(user_k, item)
        pub = _public_item(item)
        publish_realtime_event("clipboard_updated", {"user": user_k, "item": pub}, target_username=user_k)
        return {"status": "ok", "item": pub}

    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON payload.")

    text = str(body.get("text") or "")
    if not text.strip():
        raise HTTPException(status_code=400, detail="Clipboard text cannot be empty.")
    device_name = str(body.get("device_name") or "Device").strip()[:64]
    device_id = str(body.get("device_id") or "").strip()[:64]
    bounded_text = text[:200000]
    clip_id = uuid.uuid4().hex[:16]
    item = {
        "id": clip_id,
        "kind": "text",
        "text": bounded_text,
        "device_name": device_name,
        "device_id": device_id,
        "content_hash": hashlib.sha256(bounded_text.encode("utf-8")).hexdigest(),
        "created_at": int(time.time()),
    }
    _append_item(user_k, item)
    pub = _public_item(item)
    publish_realtime_event("clipboard_updated", {"user": user_k, "item": pub}, target_username=user_k)
    return {"status": "ok", "item": pub}


@router.get("/latest")
async def get_latest_clipboard(current_user: Dict[str, Any] = Depends(get_current_user)):
    verify_active_jwt_user(current_user, allow_stream_scope=False)
    user_k = _user_key(current_user)
    with _CLIP_LOCK:
        _prune_expired_locked(user_k)
        bucket = _CLIP_STORE.get(user_k) or []
        latest = _public_item(bucket[0]) if bucket else None
    return {"status": "ok", "item": latest}


@router.get("/history")
async def get_clipboard_history(current_user: Dict[str, Any] = Depends(get_current_user)):
    verify_active_jwt_user(current_user, allow_stream_scope=False)
    user_k = _user_key(current_user)
    with _CLIP_LOCK:
        _prune_expired_locked(user_k)
        bucket = _CLIP_STORE.get(user_k) or []
        items = [_public_item(it) for it in bucket]
    _sweep_orphan_media(force=False)
    return {"status": "ok", "items": items}


@router.get("/mobile-inbox")
async def get_mobile_share_inbox(current_user: Dict[str, Any] = Depends(get_current_user)):
    """Return pending files/folder archives shared to mobile for the authenticated user."""
    verify_active_jwt_user(current_user, allow_stream_scope=False)
    user_k = _user_key(current_user)
    with _CLIP_LOCK:
        _prune_expired_locked(user_k)
        bucket = _CLIP_STORE.get(user_k) or []
        items = [_public_item(it) for it in bucket if it.get("kind") == "file"]
    return {"status": "ok", "items": items}


@router.get("/file/{clip_id}")
async def get_shared_mobile_file(
    clip_id: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Stream a file or zipped folder shared via Desktop 'Share to Mobile' with Content-Length."""
    verify_active_jwt_user(current_user, allow_stream_scope=True)
    user_k = _user_key(current_user)
    with _CLIP_LOCK:
        _prune_expired_locked(user_k)
        bucket = _CLIP_STORE.get(user_k) or []
        found = next((it for it in bucket if it["id"] == clip_id and it.get("kind") == "file"), None)
    if not found or not os.path.isfile(found.get("file_path", "")):
        raise HTTPException(status_code=404, detail="Shared file not found.")
    return FileResponse(
        path=found["file_path"],
        media_type=found.get("mime_type") or "application/octet-stream",
        filename=found.get("filename") or "shared_file",
    )


@router.get("/image/{clip_id}")
async def get_clipboard_image(
    clip_id: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    verify_active_jwt_user(current_user, allow_stream_scope=True)
    user_k = _user_key(current_user)
    with _CLIP_LOCK:
        _prune_expired_locked(user_k)
        bucket = _CLIP_STORE.get(user_k) or []
        found = next((it for it in bucket if it["id"] == clip_id and it["kind"] == "image"), None)
    if not found or not os.path.isfile(found.get("file_path", "")):
        raise HTTPException(status_code=404, detail="Clipboard image not found.")
    with open(found["file_path"], "rb") as f:
        data = f.read()
    return Response(content=data, media_type=found.get("mime_type", "image/png"))


@router.delete("/history")
async def clear_clipboard_history(current_user: Dict[str, Any] = Depends(get_current_user)):
    verify_active_jwt_user(current_user, allow_stream_scope=False)
    user_k = _user_key(current_user)
    removed_items: List[Dict[str, Any]] = []
    with _CLIP_LOCK:
        removed_items = _CLIP_STORE.pop(user_k, [])
    for it in removed_items:
        _remove_file_safe(it.get("file_path"))
    publish_realtime_event("clipboard_updated", {"user": user_k, "cleared": True}, target_username=user_k)
    return {"status": "ok", "deleted_count": len(removed_items)}


@router.delete("/{clip_id}")
async def delete_clipboard_item(
    clip_id: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    verify_active_jwt_user(current_user, allow_stream_scope=False)
    user_k = _user_key(current_user)
    removed = None
    with _CLIP_LOCK:
        _prune_expired_locked(user_k)
        bucket = _CLIP_STORE.get(user_k) or []
        for idx, it in enumerate(bucket):
            if it["id"] == clip_id:
                removed = bucket.pop(idx)
                break
    if not removed:
        raise HTTPException(status_code=404, detail="Clipboard item not found.")
    _remove_file_safe(removed.get("file_path"))
    return {"status": "ok", "deleted": clip_id}
