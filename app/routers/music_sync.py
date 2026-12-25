"""
Multi-Device Music Playback & Listen Together WebSocket Router.
- Own-account devices: automatic presence list, 1-tap Handoff, remote playback control.
- Cross-account rooms: 6-char room code, Host-only default with Allow Guests Control toggle,
  room-scoped temporary signed stream tokens (reuse create_stream_token) so guests stream
  only the room's active track without browse access to the Host's disks.
- Server tracks only; local Phone tracks are rejected with explicit 'server_only' errors.
"""

from __future__ import annotations

import asyncio
import os
import secrets
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.auth import create_stream_token, verify_access_token, verify_active_jwt_user
from app.config import STORAGE_DIR
from app.database import (
    delete_music_saved_room,
    list_music_saved_rooms,
    update_music_saved_room_device_offset,
    upsert_music_saved_room,
)
from app.services.smb_manager import is_storage_path_forbidden

router = APIRouter(prefix="/api/v1/music-sync", tags=["music-sync"])

_ROOM_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_STREAM_TOKEN_TTL_SEC = 1800
_STREAM_TOKEN_REFRESH_MARGIN_SEC = 300
_HOST_GRACE_SEC = 60.0
_PLAY_LEAD_SEC = 0.85
_READY_BARRIER_MAX_SEC = 10.0
_MAX_QUEUE_ITEMS = 50


@dataclass
class _DeviceConn:
    device_id: str
    user_id: int
    username: str
    display_name: str
    device_name: str
    platform: str
    token_version: int
    ws: WebSocket
    role: str = "user"
    allowed_disks: List[str] = field(default_factory=list)
    connected_at: float = field(default_factory=time.time)
    room_code: str = ""
    audio_ready: bool = False
    is_playing: bool = False
    position_sec: float = 0.0
    duration_sec: float = 0.0
    volume: float = 1.0
    track: Optional[Dict[str, Any]] = None


@dataclass
class _RoomState:
    code: str
    host_user_id: int
    host_username: str
    host_display_name: str
    host_token_version: int
    host_device_id: str
    host_role: str = "user"
    host_allowed_disks: List[str] = field(default_factory=list)
    room_name: str = ""
    allow_guest_control: bool = False
    state_rev: int = 1
    track: Optional[Dict[str, Any]] = None
    stream_token: str = ""
    stream_token_path: str = ""
    stream_token_exp: float = 0.0
    is_playing: bool = False
    position_sec: float = 0.0
    server_ts: float = field(default_factory=time.time)
    play_at_ts: float = 0.0
    awaiting_ready: bool = False
    ready_rev: int = 0
    ready_devices: Set[str] = field(default_factory=set)
    ready_task: Optional[asyncio.Task] = None
    queue: List[Dict[str, Any]] = field(default_factory=list)
    members: Set[str] = field(default_factory=set)
    host_grace_task: Optional[asyncio.Task] = None


_LOCK = asyncio.Lock()
_DEVICES: Dict[str, _DeviceConn] = {}
_ROOMS: Dict[str, _RoomState] = {}


def _clean_text(raw: Any, limit: int = 120) -> str:
    txt = str(raw or "").strip()
    return txt[:limit]


def _clean_device_id(raw: Any) -> str:
    cleaned = "".join(ch for ch in str(raw or "").strip() if ch.isalnum() or ch in ("_", "-"))
    return cleaned[:64]


def _clean_room_code(raw: Any) -> str:
    cleaned = "".join(ch for ch in str(raw or "").upper().strip() if ch.isalnum())
    return cleaned[:8]


def _sanitize_server_track(raw: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    src = str(raw.get("source") or "server").strip().lower()
    if src != "server":
        return None
    rel_path = str(raw.get("path") or "").replace("\\", "/").strip().lstrip("/")
    if not rel_path or ".." in rel_path.split("/"):
        return None
    return {
        "key": _clean_text(raw.get("key") or ("server:" + rel_path), 260),
        "title": _clean_text(raw.get("title") or os.path.basename(rel_path), 180),
        "artist": _clean_text(raw.get("artist") or "Server Library", 140),
        "format": _clean_text(raw.get("format") or "", 16).upper(),
        "folder": _clean_text(raw.get("folder") or "Server", 120),
        "path": rel_path,
        "mtime": int(raw.get("mtime") or 0) if str(raw.get("mtime") or "0").isdigit() else 0,
        "duration": max(0.0, min(86400.0, float(raw.get("duration") or 0.0))),
        "size": max(0, int(raw.get("size") or 0)),
        "source": "server",
    }


def _track_exists_in_storage(rel_path: str) -> bool:
    try:
        root = os.path.realpath(STORAGE_DIR)
        candidate = os.path.realpath(os.path.join(root, rel_path))
        if os.path.commonpath([root, candidate]) != root:
            return False
        return os.path.isfile(candidate)
    except Exception:
        return False


def _authenticate_music_ws(ws: WebSocket, token_query: str = "") -> Optional[Dict[str, Any]]:
    tok = (token_query or "").strip()
    if not tok:
        auth_hdr = str(ws.headers.get("authorization") or "").strip()
        if auth_hdr.lower().startswith("bearer "):
            tok = auth_hdr[7:].strip()
    if not tok:
        return None
    payload = verify_access_token(tok)
    if not payload:
        return None
    try:
        return verify_active_jwt_user(payload, allow_stream_scope=False)
    except Exception:
        return None


def _generate_room_code() -> str:
    for _ in range(40):
        code = "".join(secrets.choice(_ROOM_ALPHABET) for _ in range(6))
        if code not in _ROOMS:
            return code
    return secrets.token_hex(3).upper()


def _ensure_room_stream_token(room: _RoomState) -> None:
    if not room.track or not room.track.get("path"):
        room.stream_token = ""
        room.stream_token_path = ""
        room.stream_token_exp = 0.0
        return
    now = time.time()
    rel = room.track["path"]
    if (
        room.stream_token
        and room.stream_token_path == rel
        and room.stream_token_exp > now + _STREAM_TOKEN_REFRESH_MARGIN_SEC
    ):
        return
    room.stream_token = create_stream_token(
        username=room.host_username,
        user_id=room.host_user_id,
        path=rel,
        ttl_seconds=_STREAM_TOKEN_TTL_SEC,
        token_version=room.host_token_version,
    )
    room.stream_token_path = rel
    room.stream_token_exp = now + _STREAM_TOKEN_TTL_SEC


def _current_room_pos(room: _RoomState) -> float:
    pos = max(0.0, float(room.position_sec or 0.0))
    now = time.time()
    if room.is_playing and not room.awaiting_ready:
        anchor_ts = max(float(room.server_ts or 0.0), float(room.play_at_ts or 0.0))
        if anchor_ts > 0 and now > anchor_ts:
            pos += now - anchor_ts
    if room.track and room.track.get("duration", 0) > 0:
        pos = min(pos, float(room.track["duration"]))
    return pos


def _serialize_room_state(room: _RoomState, meta_only: bool = False, actor_device_id: str = "") -> Dict[str, Any]:
    _ensure_room_stream_token(room)
    members_out = []
    for dev_id in sorted(room.members):
        d = _DEVICES.get(dev_id)
        if not d:
            continue
        members_out.append(
            {
                "device_id": d.device_id,
                "username": d.username,
                "display_name": d.display_name,
                "device_name": d.device_name,
                "platform": d.platform,
                "is_host": d.device_id == room.host_device_id,
                "audio_ready": d.audio_ready,
            }
        )
    return {
        "type": "room_state",
        "code": room.code,
        "room_name": room.room_name,
        "host_username": room.host_username,
        "host_display_name": room.host_display_name,
        "host_device_id": room.host_device_id,
        "allow_guest_control": room.allow_guest_control,
        "state_rev": room.state_rev,
        "meta_only": bool(meta_only),
        "actor_device_id": actor_device_id,
        "track": room.track,
        "stream_token": room.stream_token,
        "is_playing": room.is_playing,
        "position_sec": round(_current_room_pos(room), 3),
        "server_ts": time.time(),
        "play_at_ts": room.play_at_ts,
        "awaiting_ready": room.awaiting_ready,
        "ready_rev": room.ready_rev,
        "queue": room.queue[:_MAX_QUEUE_ITEMS],
        "members": members_out,
    }


def _serialize_own_devices(username: str) -> List[Dict[str, Any]]:
    target = username.lower()
    out = []
    for d in _DEVICES.values():
        if d.username.lower() != target:
            continue
        out.append(
            {
                "device_id": d.device_id,
                "device_name": d.device_name,
                "platform": d.platform,
                "is_playing": d.is_playing,
                "position_sec": round(d.position_sec, 2),
                "duration_sec": round(d.duration_sec, 2),
                "volume": round(d.volume, 2),
                "track": d.track,
                "room_code": d.room_code,
            }
        )
    out.sort(key=lambda x: x["device_name"].lower())
    return out


async def _safe_send(ws: WebSocket, payload: Dict[str, Any]) -> bool:
    try:
        await ws.send_json(payload)
        return True
    except Exception:
        return False


async def _broadcast_own_devices(username: str) -> None:
    target_u = username.lower()
    devs = [d for d in list(_DEVICES.values()) if d.username.lower() == target_u]
    if not devs:
        return
    msg = {"type": "devices_update", "devices": _serialize_own_devices(username)}
    for d in devs:
        await _safe_send(d.ws, msg)


def _serialize_saved_rooms(user_id: int, device_id: str) -> List[Dict[str, Any]]:
    try:
        rows = list_music_saved_rooms(int(user_id))
    except Exception:
        return []
    out: List[Dict[str, Any]] = []
    for r in rows:
        code = r["room_code"]
        live_room = _ROOMS.get(code)
        offsets = r.get("device_offsets") or {}
        my_off = offsets.get(device_id) if device_id in offsets else None
        out.append(
            {
                "id": r["id"],
                "name": r["name"],
                "code": code,
                "allow_guest_control": bool(r["allow_guest_control"]),
                "is_live": bool(live_room),
                "member_count": len(live_room.members) if live_room else 0,
                "my_offset_ms": int(my_off) if my_off is not None else None,
                "updated_at": int(r["updated_at"] or 0),
            }
        )
    return out


async def _broadcast_saved_rooms(user_id: int, username: str) -> None:
    target_uid = int(user_id or 0)
    target_u = str(username or "").lower()
    devs = [
        d for d in list(_DEVICES.values())
        if (target_uid and d.user_id == target_uid) or (target_u and d.username.lower() == target_u)
    ]
    for d in devs:
        await _safe_send(
            d.ws,
            {
                "type": "saved_rooms_update",
                "saved_rooms": _serialize_saved_rooms(d.user_id, d.device_id),
            },
        )


async def _broadcast_room_state(
    room: _RoomState,
    meta_only: bool = False,
    actor_device_id: str = "",
    exclude_device_id: str = "",
) -> None:
    payload = _serialize_room_state(room, meta_only=meta_only, actor_device_id=actor_device_id)
    for dev_id in list(room.members):
        if exclude_device_id and dev_id == exclude_device_id:
            continue
        d = _DEVICES.get(dev_id)
        if d:
            await _safe_send(d.ws, payload)


def _cancel_ready_task(room: _RoomState) -> None:
    if room.ready_task and not room.ready_task.done():
        room.ready_task.cancel()
    room.ready_task = None


async def _release_room_start_locked(room: _RoomState) -> None:
    if not room.awaiting_ready:
        return
    _cancel_ready_task(room)
    room.awaiting_ready = False
    if not room.is_playing or not room.track:
        return
    now = time.time()
    room.server_ts = now
    room.play_at_ts = now + _PLAY_LEAD_SEC
    room.state_rev += 1
    go_payload = {
        "type": "room_go",
        "code": room.code,
        "state_rev": room.state_rev,
        "ready_rev": room.ready_rev,
        "is_playing": True,
        "position_sec": round(room.position_sec, 3),
        "server_ts": now,
        "play_at_ts": room.play_at_ts,
    }
    for dev_id in list(room.members):
        d = _DEVICES.get(dev_id)
        if d:
            await _safe_send(d.ws, go_payload)


async def _ready_barrier_timeout(room_code: str, target_rev: int) -> None:
    try:
        await asyncio.sleep(_READY_BARRIER_MAX_SEC)
    except asyncio.CancelledError:
        return
    async with _LOCK:
        room = _ROOMS.get(room_code)
        if not room or not room.awaiting_ready or room.ready_rev != target_rev:
            return
        await _release_room_start_locked(room)


async def _end_room(room_code: str, reason: str = "Host ended the room") -> None:
    room = _ROOMS.pop(room_code, None)
    if not room:
        return
    host_uid = room.host_user_id
    host_uname = room.host_username
    _cancel_ready_task(room)
    if room.host_grace_task and not room.host_grace_task.done():
        room.host_grace_task.cancel()
    msg = {"type": "room_ended", "code": room_code, "reason": reason}
    for dev_id in list(room.members):
        d = _DEVICES.get(dev_id)
        if d:
            if d.room_code == room_code:
                d.room_code = ""
            await _safe_send(d.ws, msg)
    await _broadcast_saved_rooms(host_uid, host_uname)


async def _host_disconnect_grace(room_code: str, old_host_device_id: str) -> None:
    try:
        await asyncio.sleep(_HOST_GRACE_SEC)
    except asyncio.CancelledError:
        return
    async with _LOCK:
        room = _ROOMS.get(room_code)
        if not room:
            return
        if room.host_device_id == old_host_device_id and old_host_device_id not in _DEVICES:
            await _end_room(room_code, reason="Host disconnected")


async def _remove_device_from_room(dev: _DeviceConn, explicit_leave: bool = False) -> None:
    code = dev.room_code
    if not code:
        return
    dev.room_code = ""
    room = _ROOMS.get(code)
    if not room:
        return
    room.members.discard(dev.device_id)
    room.ready_devices.discard(dev.device_id)
    if not room.members:
        await _end_room(code, reason="Room is empty")
        return
    if dev.device_id == room.host_device_id:
        if explicit_leave:
            await _end_room(code, reason="Host left the room")
            return
        _cancel_ready_task(room)
        room.awaiting_ready = False
        room.is_playing = False
        room.position_sec = _current_room_pos(room)
        room.server_ts = time.time()
        room.play_at_ts = 0.0
        room.state_rev += 1
        if room.host_grace_task and not room.host_grace_task.done():
            room.host_grace_task.cancel()
        room.host_grace_task = asyncio.create_task(_host_disconnect_grace(code, dev.device_id))
        await _broadcast_room_state(room, meta_only=False)
        return
    elif room.awaiting_ready and room.members.issubset(room.ready_devices):
        await _release_room_start_locked(room)
    await _broadcast_room_state(room, meta_only=True)


@router.websocket("/ws")
async def music_sync_ws(ws: WebSocket) -> None:
    token_q = ws.query_params.get("token", "")
    user_rec = _authenticate_music_ws(ws, token_q)
    if not user_rec:
        await ws.close(code=4001)
        return

    device_id = _clean_device_id(ws.query_params.get("device_id") or "")
    if not device_id:
        device_id = "dev_" + secrets.token_hex(6)
    username = str(user_rec.get("username") or "").strip().lower()
    display_name = _clean_text(user_rec.get("display_name") or username, 60)
    user_id = int(user_rec.get("id") or 0)
    token_version = int(user_rec.get("token_version") or 1)
    user_role = str(user_rec.get("role") or "user").strip().lower()
    raw_allowed = user_rec.get("allowed_disks") or []
    if isinstance(raw_allowed, list):
        user_allowed_disks = [str(d).strip() for d in raw_allowed if str(d).strip()]
    else:
        user_allowed_disks = []
    platform = _clean_text(ws.query_params.get("platform") or "web", 24).lower()
    device_name = _clean_text(
        ws.query_params.get("device_name") or ("Android Phone" if platform == "android" else "Browser Device"),
        60,
    )

    await ws.accept()
    dev = _DeviceConn(
        device_id=device_id,
        user_id=user_id,
        username=username,
        display_name=display_name,
        device_name=device_name,
        platform=platform,
        token_version=token_version,
        ws=ws,
        role=user_role,
        allowed_disks=user_allowed_disks,
    )

    async with _LOCK:
        old = _DEVICES.get(device_id)
        if old and old.ws is not ws:
            if old.room_code:
                dev.room_code = old.room_code
                room = _ROOMS.get(old.room_code)
                if room and room.host_device_id == device_id and room.host_grace_task and not room.host_grace_task.done():
                    room.host_grace_task.cancel()
            try:
                await old.ws.close(code=4000)
            except Exception:
                pass
        _DEVICES[device_id] = dev

    await _safe_send(
        ws,
        {
            "type": "hello_ack",
            "device_id": device_id,
            "username": username,
            "display_name": display_name,
            "server_ms": int(time.time() * 1000),
            "devices": _serialize_own_devices(username),
            "saved_rooms": _serialize_saved_rooms(user_id, device_id),
        },
    )
    async with _LOCK:
        await _broadcast_own_devices(username)
        if dev.room_code and dev.room_code in _ROOMS:
            await _safe_send(ws, _serialize_room_state(_ROOMS[dev.room_code], meta_only=False))

    try:
        while True:
            msg = await ws.receive_json()
            if not isinstance(msg, dict):
                continue
            mtype = str(msg.get("type") or "").strip().lower()

            if mtype == "ping":
                await _safe_send(
                    ws,
                    {
                        "type": "pong",
                        "t0": msg.get("t0", 0),
                        "server_ms": int(time.time() * 1000),
                    },
                )
                continue

            if mtype == "device_meta":
                async with _LOCK:
                    if "device_name" in msg:
                        dev.device_name = _clean_text(msg.get("device_name") or dev.device_name, 60)
                    if "platform" in msg:
                        dev.platform = _clean_text(msg.get("platform") or dev.platform, 24).lower()
                    if "audio_ready" in msg:
                        dev.audio_ready = bool(msg.get("audio_ready"))
                    await _broadcast_own_devices(username)
                    if dev.room_code and dev.room_code in _ROOMS:
                        await _broadcast_room_state(_ROOMS[dev.room_code], meta_only=True, actor_device_id=dev.device_id)
                continue

            if mtype == "playback_status":
                async with _LOCK:
                    st_track = _sanitize_server_track(msg.get("track"))
                    dev.track = st_track
                    dev.is_playing = bool(msg.get("is_playing"))
                    dev.position_sec = max(0.0, float(msg.get("position_sec") or 0.0))
                    dev.duration_sec = max(0.0, float(msg.get("duration") or 0.0))
                    if "volume" in msg:
                        try:
                            dev.volume = max(0.0, min(1.0, float(msg.get("volume"))))
                        except (TypeError, ValueError):
                            pass
                    await _broadcast_own_devices(username)
                continue

            if mtype == "handoff":
                target_id = _clean_device_id(msg.get("target_device_id"))
                raw_track = msg.get("track")
                clean_track = _sanitize_server_track(raw_track)
                if raw_track is not None and clean_track is None:
                    await _safe_send(ws, {"type": "error", "code": "server_only", "message": "Server tracks only"})
                    continue
                if clean_track and not _track_exists_in_storage(clean_track["path"]):
                    await _safe_send(ws, {"type": "error", "code": "not_found", "message": "Track not found on server"})
                    continue
                async with _LOCK:
                    target = _DEVICES.get(target_id)
                    if not target or target.username.lower() != username:
                        await _safe_send(ws, {"type": "error", "code": "forbidden", "message": "Target device unavailable"})
                        continue
                    pos = max(0.0, float(msg.get("position_sec") or 0.0))
                    playing = bool(msg.get("is_playing", True))
                    vol = max(0.0, min(1.0, float(msg.get("volume", 1.0))))
                    await _safe_send(
                        target.ws,
                        {
                            "type": "handoff_receive",
                            "from_device_id": dev.device_id,
                            "from_device_name": dev.device_name,
                            "track": clean_track,
                            "is_playing": playing,
                            "position_sec": round(pos, 3),
                            "volume": round(vol, 2),
                        },
                    )
                    await _safe_send(
                        ws,
                        {
                            "type": "handoff_sent",
                            "target_device_id": target.device_id,
                            "target_device_name": target.device_name,
                        },
                    )
                continue

            if mtype == "remote_cmd":
                target_id = _clean_device_id(msg.get("target_device_id"))
                action = str(msg.get("action") or "").strip().lower()
                if action not in ("play", "pause", "seek", "next", "prev", "volume"):
                    continue
                async with _LOCK:
                    target = _DEVICES.get(target_id)
                    if not target or target.username.lower() != username:
                        await _safe_send(ws, {"type": "error", "code": "forbidden", "message": "Target device unavailable"})
                        continue
                    await _safe_send(
                        target.ws,
                        {
                            "type": "remote_cmd",
                            "from_device_id": dev.device_id,
                            "action": action,
                            "value": msg.get("value"),
                        },
                    )
                continue

            if mtype == "room_create":
                preferred_code = _clean_room_code(msg.get("code"))
                room_name = _clean_text(msg.get("room_name"), 48)
                raw_track = msg.get("track")
                clean_track = _sanitize_server_track(raw_track) if raw_track is not None else None
                if raw_track is not None and clean_track is None:
                    await _safe_send(ws, {"type": "error", "code": "server_only", "message": "Server tracks only"})
                    continue
                if clean_track and not _track_exists_in_storage(clean_track["path"]):
                    await _safe_send(ws, {"type": "error", "code": "not_found", "message": "Track not found on server"})
                    continue
                async with _LOCK:
                    if len(preferred_code) == 6 and preferred_code in _ROOMS:
                        live_room = _ROOMS[preferred_code]
                        if dev.room_code and dev.room_code != preferred_code:
                            await _remove_device_from_room(dev, explicit_leave=True)
                        if live_room.host_username == username and live_room.host_device_id not in _DEVICES:
                            live_room.host_device_id = dev.device_id
                            if live_room.host_grace_task and not live_room.host_grace_task.done():
                                live_room.host_grace_task.cancel()
                        live_room.members.add(dev.device_id)
                        dev.room_code = preferred_code
                        await _safe_send(ws, _serialize_room_state(live_room, meta_only=False, actor_device_id=dev.device_id))
                        await _broadcast_room_state(live_room, meta_only=True, actor_device_id=dev.device_id, exclude_device_id=dev.device_id)
                        if live_room.is_playing and not live_room.awaiting_ready:
                            host_dev = _DEVICES.get(live_room.host_device_id)
                            if host_dev and host_dev.device_id != dev.device_id:
                                await _safe_send(host_dev.ws, {"type": "room_ping_host", "code": live_room.code})
                        await _broadcast_own_devices(username)
                        await _broadcast_saved_rooms(user_id, username)
                        continue
                    if dev.room_code:
                        await _remove_device_from_room(dev, explicit_leave=True)
                    saved_match = None
                    if len(preferred_code) == 6:
                        try:
                            for sr in list_music_saved_rooms(user_id):
                                if sr["room_code"] == preferred_code:
                                    saved_match = sr
                                    break
                        except Exception:
                            saved_match = None
                    code = preferred_code if len(preferred_code) == 6 else _generate_room_code()
                    final_name = room_name or (saved_match["name"] if saved_match else "")
                    final_agc = (
                        bool(msg.get("allow_guest_control"))
                        if "allow_guest_control" in msg
                        else (bool(saved_match["allow_guest_control"]) if saved_match else False)
                    )
                    now = time.time()
                    playing = bool(msg.get("is_playing")) and clean_track is not None
                    room = _RoomState(
                        code=code,
                        host_user_id=user_id,
                        host_username=username,
                        host_display_name=display_name,
                        host_token_version=token_version,
                        host_device_id=dev.device_id,
                        host_role=user_role,
                        host_allowed_disks=list(user_allowed_disks),
                        room_name=final_name,
                        allow_guest_control=final_agc,
                        track=clean_track,
                        is_playing=playing,
                        position_sec=max(0.0, float(msg.get("position_sec") or 0.0)),
                        server_ts=now,
                        play_at_ts=0.0,
                        members={dev.device_id},
                    )
                    _ROOMS[code] = room
                    dev.room_code = code
                    await _broadcast_room_state(room)
                    await _broadcast_own_devices(username)
                    await _broadcast_saved_rooms(user_id, username)
                continue

            if mtype == "room_join":
                code = _clean_room_code(msg.get("code"))
                if not code:
                    await _safe_send(ws, {"type": "error", "code": "bad_code", "message": "Enter a valid room code"})
                    continue
                async with _LOCK:
                    room = _ROOMS.get(code)
                    if not room:
                        await _safe_send(ws, {"type": "error", "code": "room_not_found", "message": "Room not found"})
                        continue
                    if dev.room_code and dev.room_code != code:
                        await _remove_device_from_room(dev, explicit_leave=True)
                    if room.host_username == username and room.host_device_id not in _DEVICES:
                        room.host_device_id = dev.device_id
                        if room.host_grace_task and not room.host_grace_task.done():
                            room.host_grace_task.cancel()
                    room.members.add(dev.device_id)
                    dev.room_code = code
                    await _safe_send(ws, _serialize_room_state(room, meta_only=False, actor_device_id=dev.device_id))
                    await _broadcast_room_state(room, meta_only=True, actor_device_id=dev.device_id, exclude_device_id=dev.device_id)
                    if room.is_playing and not room.awaiting_ready:
                        host_dev = _DEVICES.get(room.host_device_id)
                        if host_dev and host_dev.device_id != dev.device_id:
                            await _safe_send(host_dev.ws, {"type": "room_ping_host", "code": room.code})
                    await _broadcast_own_devices(username)
                continue

            if mtype == "room_leave":
                async with _LOCK:
                    await _remove_device_from_room(dev, explicit_leave=True)
                    await _broadcast_own_devices(username)
                continue

            if mtype == "room_end":
                async with _LOCK:
                    code = dev.room_code
                    room = _ROOMS.get(code) if code else None
                    if not room:
                        continue
                    if dev.device_id != room.host_device_id:
                        await _safe_send(ws, {"type": "error", "code": "forbidden", "message": "Only host can end the room"})
                        continue
                    await _end_room(code, reason="Host ended the room")
                    await _broadcast_own_devices(username)
                continue

            if mtype == "room_settings":
                async with _LOCK:
                    room = _ROOMS.get(dev.room_code) if dev.room_code else None
                    if not room:
                        continue
                    if dev.device_id != room.host_device_id:
                        await _safe_send(ws, {"type": "error", "code": "forbidden", "message": "Only host can change room settings"})
                        continue
                    if "allow_guest_control" in msg:
                        room.allow_guest_control = bool(msg.get("allow_guest_control"))
                        try:
                            for sr in list_music_saved_rooms(user_id):
                                if sr["room_code"] == room.code:
                                    upsert_music_saved_room(
                                        user_id=user_id,
                                        username=username,
                                        room_code=room.code,
                                        name=sr["name"],
                                        allow_guest_control=room.allow_guest_control,
                                    )
                                    await _broadcast_saved_rooms(user_id, username)
                                    break
                        except Exception:
                            pass
                    room.state_rev += 1
                    await _broadcast_room_state(room, meta_only=True, actor_device_id=dev.device_id)
                continue

            if mtype == "room_save":
                name = _clean_text(msg.get("name"), 48)
                if not name:
                    await _safe_send(ws, {"type": "error", "code": "bad_name", "message": "Enter a room name"})
                    continue
                create_new = bool(msg.get("create_new"))
                code = _clean_room_code(msg.get("code"))
                raw_offset = msg.get("offset_ms")
                offset_val: Optional[int] = None
                if raw_offset is not None:
                    try:
                        offset_val = max(-500, min(500, int(round(float(raw_offset)))))
                    except (TypeError, ValueError):
                        offset_val = None
                agc_val: Optional[bool] = (
                    bool(msg.get("allow_guest_control")) if "allow_guest_control" in msg else None
                )
                async with _LOCK:
                    if create_new or len(code) != 6:
                        used_codes = set(_ROOMS.keys())
                        try:
                            for sr in list_music_saved_rooms(user_id):
                                used_codes.add(sr["room_code"])
                        except Exception:
                            pass
                        code = _generate_room_code()
                        for _ in range(40):
                            if code not in used_codes:
                                break
                            code = "".join(secrets.choice(_ROOM_ALPHABET) for _ in range(6))
                    try:
                        upsert_music_saved_room(
                            user_id=user_id,
                            username=username,
                            room_code=code,
                            name=name,
                            allow_guest_control=agc_val,
                            device_id=dev.device_id,
                            offset_ms=offset_val,
                        )
                    except Exception:
                        await _safe_send(ws, {"type": "error", "code": "save_failed", "message": "Could not save room"})
                        continue
                    live_room = _ROOMS.get(code)
                    if live_room and live_room.host_user_id == user_id:
                        live_room.room_name = name
                        live_room.state_rev += 1
                        await _broadcast_room_state(live_room, meta_only=True, actor_device_id=dev.device_id)
                    await _broadcast_saved_rooms(user_id, username)
                    await _safe_send(ws, {"type": "room_saved_ack", "code": code, "name": name})
                continue

            if mtype == "room_saved_delete":
                code = _clean_room_code(msg.get("code"))
                if len(code) == 6:
                    async with _LOCK:
                        try:
                            delete_music_saved_room(user_id, code)
                        except Exception:
                            pass
                        await _broadcast_saved_rooms(user_id, username)
                continue

            if mtype == "room_set_device_offset":
                code = _clean_room_code(msg.get("code") or dev.room_code)
                if len(code) == 6:
                    try:
                        off = max(-500, min(500, int(round(float(msg.get("offset_ms") or 0)))))
                    except (TypeError, ValueError):
                        off = 0
                    async with _LOCK:
                        try:
                            update_music_saved_room_device_offset(user_id, code, dev.device_id, off)
                        except Exception:
                            pass
                        await _safe_send(
                            ws,
                            {
                                "type": "saved_rooms_update",
                                "saved_rooms": _serialize_saved_rooms(user_id, dev.device_id),
                            },
                        )
                continue

            if mtype == "room_ready":
                async with _LOCK:
                    room = _ROOMS.get(dev.room_code) if dev.room_code else None
                    if not room or not room.awaiting_ready:
                        continue
                    try:
                        rrev = int(msg.get("ready_rev") or 0)
                    except (TypeError, ValueError):
                        continue
                    if rrev != room.ready_rev:
                        continue
                    dev.audio_ready = True
                    room.ready_devices.add(dev.device_id)
                    if room.members.issubset(room.ready_devices):
                        await _release_room_start_locked(room)
                continue

            if mtype == "room_sync":
                async with _LOCK:
                    room = _ROOMS.get(dev.room_code) if dev.room_code else None
                    if not room:
                        continue
                    is_host = dev.device_id == room.host_device_id
                    if not is_host and not room.allow_guest_control:
                        await _safe_send(ws, {"type": "error", "code": "forbidden", "message": "Only host can control playback"})
                        continue
                    was_playing = room.is_playing
                    track_changed = False
                    raw_track = msg.get("track")
                    if raw_track is not None:
                        clean_track = _sanitize_server_track(raw_track)
                        if clean_track is None:
                            await _safe_send(ws, {"type": "error", "code": "server_only", "message": "Server tracks only"})
                            continue
                        is_same_path = bool(room.track and room.track.get("path") == clean_track["path"])
                        if not is_same_path:
                            if not is_host:
                                same_owner = dev.user_id == room.host_user_id
                                if not same_owner:
                                    guest_forbidden = is_storage_path_forbidden(
                                        clean_track["path"],
                                        dev.username,
                                        dev.allowed_disks,
                                        is_admin=(dev.role in ("admin", "root")),
                                    )
                                    host_forbidden = is_storage_path_forbidden(
                                        clean_track["path"],
                                        room.host_username,
                                        room.host_allowed_disks,
                                        is_admin=(room.host_role in ("admin", "root")),
                                    )
                                    if guest_forbidden or host_forbidden:
                                        await _safe_send(ws, {"type": "error", "code": "forbidden", "message": "Track not allowed on this room"})
                                        continue
                            if not _track_exists_in_storage(clean_track["path"]):
                                await _safe_send(ws, {"type": "error", "code": "not_found", "message": "Track not found on server"})
                                continue
                            room.track = clean_track
                            track_changed = True
                    now = time.time()
                    old_pos = _current_room_pos(room)
                    if "is_playing" in msg:
                        room.is_playing = bool(msg.get("is_playing")) and room.track is not None
                    if "position_sec" in msg:
                        room.position_sec = max(0.0, float(msg.get("position_sec") or 0.0))
                    else:
                        room.position_sec = old_pos
                    action_name = str(msg.get("action") or "").strip().lower()
                    is_seek = (action_name == "seek") or (abs(room.position_sec - old_pos) > 1.5)
                    room.server_ts = now
                    use_barrier = bool(
                        room.is_playing
                        and len(room.members) > 1
                        and (track_changed or not was_playing or is_seek)
                    )
                    _cancel_ready_task(room)
                    if use_barrier:
                        room.awaiting_ready = True
                        room.ready_rev += 1
                        room.ready_devices.clear()
                        room.play_at_ts = 0.0
                        for mid in list(room.members):
                            md = _DEVICES.get(mid)
                            if md:
                                md.audio_ready = False
                        room.ready_task = asyncio.create_task(_ready_barrier_timeout(room.code, room.ready_rev))
                    else:
                        room.awaiting_ready = False
                        room.ready_devices.clear()
                        room.play_at_ts = (now + _PLAY_LEAD_SEC) if room.is_playing else 0.0
                    room.state_rev += 1
                    await _broadcast_room_state(room, meta_only=False, actor_device_id=dev.device_id)
                continue

            if mtype == "room_heartbeat":
                async with _LOCK:
                    room = _ROOMS.get(dev.room_code) if dev.room_code else None
                    now = time.time()
                    if (
                        not room
                        or dev.device_id != room.host_device_id
                        or room.awaiting_ready
                        or (room.play_at_ts > 0 and now < room.play_at_ts + 0.35)
                    ):
                        continue
                    if "is_playing" in msg:
                        room.is_playing = bool(msg.get("is_playing")) and room.track is not None
                    if "position_sec" in msg:
                        raw_pos = max(0.0, float(msg.get("position_sec") or 0.0))
                        transit = 0.0
                        if room.is_playing and msg.get("client_server_ts") is not None:
                            try:
                                c_ts = float(msg.get("client_server_ts"))
                                transit = max(0.0, min(0.6, now - c_ts))
                            except (TypeError, ValueError):
                                transit = 0.0
                        room.position_sec = raw_pos + transit
                    room.server_ts = now
                    room.play_at_ts = 0.0
                    anchor = {
                        "type": "room_anchor",
                        "code": room.code,
                        "is_playing": room.is_playing,
                        "position_sec": round(room.position_sec, 3),
                        "server_ts": now,
                        "state_rev": room.state_rev,
                    }
                    for mid in list(room.members):
                        if mid == dev.device_id:
                            continue
                        md = _DEVICES.get(mid)
                        if md:
                            await _safe_send(md.ws, anchor)
                continue

    except (WebSocketDisconnect, RuntimeError):
        pass
    except Exception:
        pass
    finally:
        async with _LOCK:
            cur = _DEVICES.get(device_id)
            if cur is dev:
                _DEVICES.pop(device_id, None)
                await _remove_device_from_room(dev, explicit_leave=False)
                await _broadcast_own_devices(username)
