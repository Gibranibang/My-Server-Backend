"""
Universal Clipboard & Screenshot Sync Router (MyServer Backend v2.5.2)
Allows instant text and screenshot/image sync across Android, Desktop, and Web
using per-user isolated ring buffers and real-time SSE broadcasts.
"""

import os
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response

from app.auth import get_current_user, publish_realtime_event, verify_active_jwt_user
from app.config import DATA_DIR

router = APIRouter(prefix="/api/v1/clipboard", tags=["clipboard"])

_CLIP_LOCK = threading.Lock()
_CLIP_STORE: Dict[str, List[Dict[str, Any]]] = {}
_MAX_ITEMS_PER_USER = 20
_MAX_IMAGE_BYTES = 15 * 1024 * 1024
_CLIP_MEDIA_DIR = os.path.join(DATA_DIR, "clipboard_media")
os.makedirs(_CLIP_MEDIA_DIR, exist_ok=True)


def _user_key(current_user: Dict[str, Any]) -> str:
    return str(current_user.get("username") or current_user.get("sub") or "default").strip().lower()


def _public_item(item: Dict[str, Any]) -> Dict[str, Any]:
    out = {
        "id": item["id"],
        "kind": item["kind"],
        "device_name": item.get("device_name") or "Device",
        "created_at": item["created_at"],
    }
    if item["kind"] == "text":
        out["text"] = item.get("text", "")
    else:
        out["mime_type"] = item.get("mime_type", "image/png")
        out["filename"] = item.get("filename", "screenshot.png")
        out["size_bytes"] = item.get("size_bytes", 0)
        out["image_url"] = f"/api/v1/clipboard/image/{item['id']}"
    return out


def _append_item(user_k: str, item: Dict[str, Any]) -> None:
    with _CLIP_LOCK:
        bucket = _CLIP_STORE.setdefault(user_k, [])
        bucket.insert(0, item)
        while len(bucket) > _MAX_ITEMS_PER_USER:
            evicted = bucket.pop()
            fp = evicted.get("file_path")
            if fp and os.path.isfile(fp):
                try:
                    os.remove(fp)
                except OSError:
                    pass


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
        device_name = str(form.get("device_name") or "Android").strip()[:64]
        if upload is None or not hasattr(upload, "read"):
            raise HTTPException(status_code=400, detail="Missing image file.")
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
            "created_at": int(time.time()),
        }
        _append_item(user_k, item)
        pub = _public_item(item)
        publish_realtime_event("clipboard_updated", {"user": user_k, "item": pub})
        return {"status": "ok", "item": pub}

    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON payload.")

    text = str(body.get("text") or "")
    if not text.strip():
        raise HTTPException(status_code=400, detail="Clipboard text cannot be empty.")
    device_name = str(body.get("device_name") or "Device").strip()[:64]
    clip_id = uuid.uuid4().hex[:16]
    item = {
        "id": clip_id,
        "kind": "text",
        "text": text[:200000],
        "device_name": device_name,
        "created_at": int(time.time()),
    }
    _append_item(user_k, item)
    pub = _public_item(item)
    publish_realtime_event("clipboard_updated", {"user": user_k, "item": pub})
    return {"status": "ok", "item": pub}


@router.get("/latest")
async def get_latest_clipboard(current_user: Dict[str, Any] = Depends(get_current_user)):
    verify_active_jwt_user(current_user, allow_stream_scope=False)
    user_k = _user_key(current_user)
    with _CLIP_LOCK:
        bucket = _CLIP_STORE.get(user_k) or []
        latest = _public_item(bucket[0]) if bucket else None
    return {"status": "ok", "item": latest}


@router.get("/history")
async def get_clipboard_history(current_user: Dict[str, Any] = Depends(get_current_user)):
    verify_active_jwt_user(current_user, allow_stream_scope=False)
    user_k = _user_key(current_user)
    with _CLIP_LOCK:
        bucket = _CLIP_STORE.get(user_k) or []
        items = [_public_item(it) for it in bucket]
    return {"status": "ok", "items": items}


@router.get("/image/{clip_id}")
async def get_clipboard_image(
    clip_id: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    verify_active_jwt_user(current_user, allow_stream_scope=True)
    user_k = _user_key(current_user)
    with _CLIP_LOCK:
        bucket = _CLIP_STORE.get(user_k) or []
        found = next((it for it in bucket if it["id"] == clip_id and it["kind"] == "image"), None)
    if not found or not os.path.isfile(found.get("file_path", "")):
        raise HTTPException(status_code=404, detail="Clipboard image not found.")
    with open(found["file_path"], "rb") as f:
        data = f.read()
    return Response(content=data, media_type=found.get("mime_type", "image/png"))


@router.delete("/{clip_id}")
async def delete_clipboard_item(
    clip_id: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    verify_active_jwt_user(current_user, allow_stream_scope=False)
    user_k = _user_key(current_user)
    removed = None
    with _CLIP_LOCK:
        bucket = _CLIP_STORE.get(user_k) or []
        for idx, it in enumerate(bucket):
            if it["id"] == clip_id:
                removed = bucket.pop(idx)
                break
    if not removed:
        raise HTTPException(status_code=404, detail="Clipboard item not found.")
    fp = removed.get("file_path")
    if fp and os.path.isfile(fp):
        try:
            os.remove(fp)
        except OSError:
            pass
    return {"status": "ok", "deleted": clip_id}
