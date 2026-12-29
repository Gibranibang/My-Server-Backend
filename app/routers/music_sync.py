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
import json
import math
import os
import secrets
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.auth import create_stream_token, verify_access_token, verify_active_jwt_user
from app.config import STORAGE_DIR, is_admin_username
from app.database import (
    delete_music_saved_room,
    list_music_saved_rooms,
    update_music_saved_room_device_offset,
    update_music_saved_room_volumes,
    upsert_music_saved_room,
)
from app.services.smb_manager import is_storage_path_forbidden

router = APIRouter(prefix="/api/v1/music-sync", tags=["music-sync"])

_ROOM_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_STREAM_TOKEN_TTL_SEC = 1800
_STREAM_TOKEN_REFRESH_MARGIN_SEC = 300
_HOST_GRACE_SEC = 60.0
_PLAY_LEAD_SEC = 1.25
_READY_BARRIER_MAX_SEC = 4.5
_WS_PING_INTERVAL_SEC = 15.0
_WS_DEAD_TIMEOUT_SEC = 30.0
_BARRIER_STALE_SEC = 18.0
_MAX_QUEUE_ITEMS = 200
_CAL_SLOT_SPACING_SEC = 1.05
_CAL_PREP_SEC = 1.8
_CAL_TAIL_SEC = 0.65
_CAL_TIMEOUT_SEC = 24.0
_CAL_MAX_DEVICES = 6
_MUSIC_SYNC_AUDIO_EXTS = {
    ".mp3", ".flac", ".wav", ".ogg", ".oga", ".opus", ".m4a", ".m4b", ".m4p",
    ".mp4a", ".aac", ".wma", ".alac", ".aif", ".aiff", ".ape", ".amr", ".ac3",
    ".dts", ".wv", ".mka", ".mid", ".midi", ".caf", ".dsf",
}


def _is_admin_account(role: str, username: str) -> bool:
    return bool(str(role or "").strip().lower() in ("admin", "root") or is_admin_username(username))


def _is_trash_path(rel_path: str) -> bool:
    norm = str(rel_path or "").replace("\\", "/").strip().strip("/").lower()
    return norm == ".trash" or norm.startswith(".trash/")


def _is_allowed_audio_path(rel_path: str) -> bool:
    clean = str(rel_path or "").replace("\\", "/").strip().lstrip("/")
    if not clean or _is_trash_path(clean):
        return False
    ext = os.path.splitext(clean)[1].lower()
    return ext in _MUSIC_SYNC_AUDIO_EXTS


def _safe_float(
    raw: Any,
    default: float = 0.0,
    lo: Optional[float] = None,
    hi: Optional[float] = None,
) -> float:
    try:
        val = float(raw)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(val):
        return default
    if lo is not None and val < lo:
        val = lo
    if hi is not None and val > hi:
        val = hi
    return val


def _safe_int(
    raw: Any,
    default: int = 0,
    lo: Optional[int] = None,
    hi: Optional[int] = None,
) -> int:
    try:
        fval = float(raw)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(fval):
        return default
    ival = int(round(fval))
    if lo is not None and ival < lo:
        ival = lo
    if hi is not None and ival > hi:
        ival = hi
    return ival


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
    last_seen: float = field(default_factory=time.time)
    asleep: bool = False
    room_code: str = ""
    audio_ready: bool = False
    is_playing: bool = False
    position_sec: float = 0.0
    duration_sec: float = 0.0
    volume: float = 1.0
    track: Optional[Dict[str, Any]] = None
    status_updated_at: float = field(default_factory=time.time)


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
    expected_ready_devices: Set[str] = field(default_factory=set)
    ready_task: Optional[asyncio.Task] = None
    queue: List[Dict[str, Any]] = field(default_factory=list)
    repeat_mode: int = 0
    is_shuffle: bool = False
    queue_title: str = ""
    members: Set[str] = field(default_factory=set)
    host_grace_task: Optional[asyncio.Task] = None
    cal_id: str = ""
    cal_listener_id: str = ""
    cal_started_at: float = 0.0
    cal_was_playing: bool = False
    cal_resume_pos: float = 0.0
    cal_slots: List[Dict[str, Any]] = field(default_factory=list)
    cal_timeout_task: Optional[asyncio.Task] = None
    master_volume: int = 100
    master_muted: bool = False
    device_volumes: Dict[str, int] = field(default_factory=dict)
    device_mutes: Dict[str, bool] = field(default_factory=dict)


def _clamp_repeat_mode(raw: Any) -> int:
    try:
        fval = float(raw)
        if not math.isfinite(fval):
            return 0
        v = int(fval)
    except (TypeError, ValueError, OverflowError):
        return 0
    return v if v in (0, 1, 2) else 0


def _sanitize_room_queue(
    raw_queue: Any,
    dev: _DeviceConn,
    host_user_id: int,
    host_username: str,
    host_allowed_disks: List[str],
    host_role: str,
    check_cross_account: bool = False,
) -> List[Dict[str, Any]]:
    if not isinstance(raw_queue, list):
        return []
    out: List[Dict[str, Any]] = []
    seen_paths: Set[str] = set()
    same_owner = dev.user_id == host_user_id
    for item in raw_queue:
        if len(out) >= _MAX_QUEUE_ITEMS:
            break
        clean = _sanitize_server_track(item)
        if not clean:
            continue
        path = clean["path"]
        if path in seen_paths:
            continue
        if not _is_allowed_audio_path(path):
            continue
        dev_forbidden = is_storage_path_forbidden(
            path, dev.username, dev.allowed_disks, is_admin=_is_admin_account(dev.role, dev.username)
        )
        host_forbidden = is_storage_path_forbidden(
            path, host_username, host_allowed_disks, is_admin=_is_admin_account(host_role, host_username)
        )
        if dev_forbidden or host_forbidden:
            continue
        if not _track_exists_in_storage(path):
            continue
        seen_paths.add(path)
        out.append(clean)
    return out


def _clamp_vol(raw: Any, default: int = 100) -> int:
    return _safe_int(raw, default=max(0, min(100, int(default))), lo=0, hi=100)


def _snapshot_room_device_volumes(room: _RoomState) -> Dict[str, Dict[str, Any]]:
    ids = set(room.members) | set(room.device_volumes.keys()) | set(room.device_mutes.keys())
    return {
        did: {
            "volume": _clamp_vol(room.device_volumes.get(did, 100), 100),
            "muted": bool(room.device_mutes.get(did, False)),
        }
        for did in ids
        if did
    }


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
        "duration": _safe_float(raw.get("duration"), default=0.0, lo=0.0, hi=86400.0),
        "size": _safe_int(raw.get("size"), default=0, lo=0),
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


def _barrier_eligible_members(room: _RoomState, now: Optional[float] = None) -> Set[str]:
    ts = time.time() if now is None else now
    eligible: Set[str] = set()
    for dev_id in list(room.members):
        d = _DEVICES.get(dev_id)
        if not d or d.asleep:
            continue
        if (ts - d.last_seen) <= _BARRIER_STALE_SEC:
            eligible.add(dev_id)
    return eligible


async def _try_promote_awake_host_locked(room: _RoomState, exclude_id: str = "") -> Optional[_DeviceConn]:
    now = time.time()
    for dev_id in sorted(room.members):
        if exclude_id and dev_id == exclude_id:
            continue
        d = _DEVICES.get(dev_id)
        if not d or d.asleep or d.user_id != room.host_user_id:
            continue
        if (now - d.last_seen) > _BARRIER_STALE_SEC:
            continue
        room.host_device_id = d.device_id
        if room.host_grace_task and not room.host_grace_task.done():
            room.host_grace_task.cancel()
        room.host_grace_task = None
        return d
    return None


def _serialize_room_state(
    room: _RoomState,
    meta_only: bool = False,
    actor_device_id: str = "",
    notice: str = "",
    force_apply: bool = False,
) -> Dict[str, Any]:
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
                "asleep": bool(d.asleep),
                "volume": _clamp_vol(room.device_volumes.get(d.device_id, 100), 100),
                "muted": bool(room.device_mutes.get(d.device_id, False)),
            }
        )
    now = time.time()
    active_play_at = (
        room.play_at_ts
        if (room.is_playing and not room.awaiting_ready and room.play_at_ts > now)
        else 0.0
    )
    return {
        "type": "room_state",
        "code": room.code,
        "room_name": room.room_name,
        "host_username": room.host_username,
        "host_display_name": room.host_display_name,
        "host_device_id": room.host_device_id,
        "allow_guest_control": room.allow_guest_control,
        "master_volume": _clamp_vol(room.master_volume, 100),
        "master_muted": bool(room.master_muted),
        "state_rev": room.state_rev,
        "meta_only": bool(meta_only),
        "force_apply": bool(force_apply),
        "actor_device_id": actor_device_id,
        "notice": _clean_text(notice, 120) if notice else "",
        "track": room.track,
        "stream_token": room.stream_token,
        "is_playing": room.is_playing,
        "position_sec": round(_current_room_pos(room), 3),
        "server_ts": now,
        "play_at_ts": active_play_at,
        "awaiting_ready": room.awaiting_ready,
        "ready_rev": room.ready_rev,
        "queue": room.queue[:_MAX_QUEUE_ITEMS],
        "repeat_mode": int(room.repeat_mode),
        "is_shuffle": bool(room.is_shuffle),
        "queue_title": room.queue_title,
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
                "updated_at": round(d.status_updated_at, 3),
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
        d_vols = r.get("device_volumes") or {}
        my_vol_entry = d_vols.get(device_id) if isinstance(d_vols.get(device_id), dict) else {}
        out.append(
            {
                "id": r["id"],
                "name": r["name"],
                "code": code,
                "allow_guest_control": bool(r["allow_guest_control"]),
                "is_live": bool(live_room),
                "member_count": len(live_room.members) if live_room else 0,
                "my_offset_ms": int(my_off) if my_off is not None else None,
                "master_volume": _clamp_vol(live_room.master_volume, 100) if live_room else _clamp_vol(r.get("master_volume", 100), 100),
                "master_muted": bool(live_room.master_muted) if live_room else bool(r.get("master_muted", False)),
                "my_volume": _clamp_vol(my_vol_entry.get("volume", 100), 100) if my_vol_entry else 100,
                "my_muted": bool(my_vol_entry.get("muted", False)) if my_vol_entry else False,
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
    notice: str = "",
    force_apply: bool = False,
) -> None:
    payload = _serialize_room_state(
        room,
        meta_only=meta_only,
        actor_device_id=actor_device_id,
        notice=notice,
        force_apply=force_apply,
    )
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


def _cancel_cal_timeout_task(room: _RoomState) -> None:
    if room.cal_timeout_task and not room.cal_timeout_task.done():
        room.cal_timeout_task.cancel()
    room.cal_timeout_task = None


async def _calibration_timeout(room_code: str, target_cal_id: str) -> None:
    try:
        await asyncio.sleep(_CAL_TIMEOUT_SEC)
    except asyncio.CancelledError:
        return
    async with _LOCK:
        room = _ROOMS.get(room_code)
        if not room or room.cal_id != target_cal_id:
            return
        cancel_msg = {
            "type": "room_calibrate_cancelled",
            "code": room.code,
            "cal_id": room.cal_id,
            "reason": "Calibration timed out",
        }
        for mid in list(room.members):
            md = _DEVICES.get(mid)
            if md:
                await _safe_send(md.ws, cancel_msg)
        await _finish_calibration_resume_locked(room, time.time())


async def _finish_calibration_resume_locked(room: _RoomState, now: float) -> None:
    _cancel_cal_timeout_task(room)
    was_playing = bool(room.cal_was_playing)
    resume_pos = max(0.0, float(room.cal_resume_pos or 0.0))
    room.cal_id = ""
    room.cal_listener_id = ""
    room.cal_started_at = 0.0
    room.cal_was_playing = False
    room.cal_resume_pos = 0.0
    room.cal_slots = []
    if was_playing and room.track:
        room.is_playing = True
        room.position_sec = resume_pos
        room.server_ts = now
        room.play_at_ts = now + _PLAY_LEAD_SEC
        room.awaiting_ready = False
        room.state_rev += 1
        await _broadcast_room_state(room, meta_only=False, force_apply=True)


async def _end_room(room_code: str, reason: str = "Host ended the room", continue_local: bool = False) -> None:
    room = _ROOMS.pop(room_code, None)
    if not room:
        return
    host_uid = room.host_user_id
    host_uname = room.host_username
    _cancel_ready_task(room)
    _cancel_cal_timeout_task(room)
    if room.host_grace_task and not room.host_grace_task.done():
        room.host_grace_task.cancel()
    if room.cal_id:
        cal_msg = {
            "type": "room_calibrate_cancelled",
            "code": room_code,
            "cal_id": room.cal_id,
            "reason": "Room ended",
        }
        for dev_id in list(room.members):
            d = _DEVICES.get(dev_id)
            if d:
                await _safe_send(d.ws, cal_msg)
        room.cal_id = ""
    msg = {
        "type": "room_ended",
        "code": room_code,
        "reason": reason,
        "continue_local": bool(continue_local),
    }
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
            await _end_room(room_code, reason="Host disconnected, continuing locally", continue_local=True)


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
    room.expected_ready_devices.discard(dev.device_id)
    if not room.members:
        await _end_room(code, reason="Room is empty")
        return
    if room.cal_id and dev.device_id == room.cal_listener_id:
        cal_msg = {
            "type": "room_calibrate_cancelled",
            "code": code,
            "cal_id": room.cal_id,
            "reason": f"{dev.device_name} disconnected during calibration",
        }
        for mid in list(room.members):
            md = _DEVICES.get(mid)
            if md:
                await _safe_send(md.ws, cal_msg)
        await _finish_calibration_resume_locked(room, time.time())
    if dev.device_id == room.host_device_id:
        if explicit_leave:
            await _end_room(code, reason="Host left the room", continue_local=False)
            return
        promoted = await _try_promote_awake_host_locked(room, exclude_id=dev.device_id)
        if promoted:
            if room.awaiting_ready:
                target_exp = {m for m in room.expected_ready_devices if m in room.members}
                if not target_exp or target_exp.issubset(room.ready_devices):
                    await _release_room_start_locked(room)
            room.state_rev += 1
            await _broadcast_room_state(room, meta_only=True, notice=f"Host moved to {promoted.device_name}")
            return
        if room.awaiting_ready:
            target_exp = {m for m in room.expected_ready_devices if m in room.members}
            if not target_exp or target_exp.issubset(room.ready_devices):
                await _release_room_start_locked(room)
        if room.host_grace_task and not room.host_grace_task.done():
            room.host_grace_task.cancel()
        room.host_grace_task = asyncio.create_task(_host_disconnect_grace(code, dev.device_id))
        room.state_rev += 1
        await _broadcast_room_state(
            room,
            meta_only=True,
            notice="Host disconnected, waiting to reconnect...",
        )
        return
    if room.awaiting_ready:
        target_exp = {m for m in room.expected_ready_devices if m in room.members}
        if not target_exp or target_exp.issubset(room.ready_devices):
            await _release_room_start_locked(room)
    await _broadcast_room_state(
        room,
        meta_only=True,
        notice="" if explicit_leave else f"{dev.device_name} disconnected",
    )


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
    raw_allowed = user_rec.get("allowed_disks", "[]")
    if isinstance(raw_allowed, list):
        user_allowed_disks = [str(d).strip() for d in raw_allowed if str(d).strip()]
    elif isinstance(raw_allowed, str):
        try:
            parsed_allowed = json.loads(raw_allowed)
            user_allowed_disks = (
                [str(d).strip() for d in parsed_allowed if str(d).strip()]
                if isinstance(parsed_allowed, list)
                else []
            )
        except Exception:
            user_allowed_disks = []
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

    reject_hijack = False
    async with _LOCK:
        old = _DEVICES.get(device_id)
        if old and old.ws is not ws:
            if old.user_id != dev.user_id:
                reject_hijack = True
            else:
                if old.room_code:
                    dev.room_code = old.room_code
                    room = _ROOMS.get(old.room_code)
                    if room and room.host_device_id == device_id and room.host_grace_task and not room.host_grace_task.done():
                        room.host_grace_task.cancel()
                try:
                    await old.ws.close(code=4000)
                except Exception:
                    pass
        if not reject_hijack:
            _DEVICES[device_id] = dev
    if reject_hijack:
        try:
            await ws.close(code=4003)
        except Exception:
            pass
        return

    await _safe_send(
        ws,
        {
            "type": "hello_ack",
            "device_id": device_id,
            "username": username,
            "display_name": display_name,
            "server_ms": round(time.time() * 1000.0, 2),
            "room_code": dev.room_code,
            "devices": _serialize_own_devices(username),
            "saved_rooms": _serialize_saved_rooms(user_id, device_id),
        },
    )
    async with _LOCK:
        await _broadcast_own_devices(username)
        if dev.room_code and dev.room_code in _ROOMS:
            await _safe_send(ws, _serialize_room_state(_ROOMS[dev.room_code], meta_only=False, force_apply=True))

    try:
        while True:
            try:
                msg = await asyncio.wait_for(ws.receive_json(), timeout=_WS_PING_INTERVAL_SEC)
            except asyncio.TimeoutError:
                if time.time() - dev.last_seen >= _WS_DEAD_TIMEOUT_SEC:
                    try:
                        await ws.close(code=4008)
                    except Exception:
                        pass
                    break
                ok_ping = await _safe_send(ws, {"type": "srv_ping", "ts": round(time.time() * 1000.0, 2)})
                if not ok_ping:
                    break
                continue
            if not isinstance(msg, dict):
                continue
            dev.last_seen = time.time()
            mtype = str(msg.get("type") or "").strip().lower()

            if mtype == "srv_pong":
                continue

            if mtype == "device_state":
                async with _LOCK:
                    new_asleep = bool(msg.get("asleep"))
                    dev.asleep = new_asleep
                    room = _ROOMS.get(dev.room_code) if dev.room_code else None
                    if room:
                        if new_asleep:
                            room.expected_ready_devices.discard(dev.device_id)
                            promoted = None
                            if dev.device_id == room.host_device_id:
                                promoted = await _try_promote_awake_host_locked(room, exclude_id=dev.device_id)
                            if room.awaiting_ready:
                                target_exp = {m for m in room.expected_ready_devices if m in room.members}
                                if not target_exp or target_exp.issubset(room.ready_devices):
                                    await _release_room_start_locked(room)
                            room.state_rev += 1
                            await _broadcast_room_state(
                                room,
                                meta_only=True,
                                notice=f"Host moved to {promoted.device_name}" if promoted else "",
                            )
                        else:
                            room.state_rev += 1
                            await _broadcast_room_state(
                                room,
                                meta_only=True,
                                actor_device_id=dev.device_id,
                                exclude_device_id=dev.device_id,
                            )
                            await _safe_send(ws, _serialize_room_state(room, meta_only=False, actor_device_id=dev.device_id, force_apply=True))
                continue

            if mtype == "room_resync":
                async with _LOCK:
                    room = _ROOMS.get(dev.room_code) if dev.room_code else None
                    if room:
                        dev.asleep = False
                        await _safe_send(ws, _serialize_room_state(room, meta_only=False, force_apply=True))
                continue

            if mtype == "ping":
                await _safe_send(
                    ws,
                    {
                        "type": "pong",
                        "t0": msg.get("t0", 0),
                        "server_ms": round(time.time() * 1000.0, 2),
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
                    dev.position_sec = _safe_float(msg.get("position_sec"), default=0.0, lo=0.0)
                    dev.duration_sec = _safe_float(msg.get("duration"), default=0.0, lo=0.0)
                    if "volume" in msg:
                        dev.volume = _safe_float(msg.get("volume"), default=dev.volume, lo=0.0, hi=1.0)
                    dev.status_updated_at = time.time()
                    await _broadcast_own_devices(username)
                continue

            if mtype == "handoff":
                target_id = _clean_device_id(msg.get("target_device_id"))
                raw_track = msg.get("track")
                clean_track = _sanitize_server_track(raw_track)
                if raw_track is not None and clean_track is None:
                    await _safe_send(ws, {"type": "error", "code": "server_only", "message": "Server tracks only"})
                    continue
                if clean_track:
                    if not _is_allowed_audio_path(clean_track["path"]):
                        await _safe_send(ws, {"type": "error", "code": "unsupported_format", "message": "Only audio tracks are allowed"})
                        continue
                    if is_storage_path_forbidden(
                        clean_track["path"],
                        username,
                        user_allowed_disks,
                        is_admin=_is_admin_account(user_role, username),
                    ):
                        await _safe_send(ws, {"type": "error", "code": "forbidden", "message": "Track not allowed for this account"})
                        continue
                    if not _track_exists_in_storage(clean_track["path"]):
                        await _safe_send(ws, {"type": "error", "code": "not_found", "message": "Track not found on server"})
                        continue
                async with _LOCK:
                    target = _DEVICES.get(target_id)
                    if not target or target.username.lower() != username:
                        await _safe_send(ws, {"type": "error", "code": "forbidden", "message": "Target device unavailable"})
                        continue
                    pos = _safe_float(msg.get("position_sec"), default=0.0, lo=0.0)
                    playing = bool(msg.get("is_playing", True))
                    vol = _safe_float(msg.get("volume", 1.0), default=1.0, lo=0.0, hi=1.0)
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
                if action not in ("play", "pause", "seek", "next", "prev", "volume", "play_track"):
                    continue
                clean_track = None
                if action == "play_track":
                    raw_track = msg.get("track")
                    clean_track = _sanitize_server_track(raw_track)
                    if clean_track is None:
                        await _safe_send(ws, {"type": "error", "code": "server_only", "message": "Server tracks only"})
                        continue
                    if not _track_exists_in_storage(clean_track["path"]):
                        await _safe_send(ws, {"type": "error", "code": "not_found", "message": "Track not found on server"})
                        continue
                async with _LOCK:
                    target = _DEVICES.get(target_id)
                    if not target or target.username.lower() != username:
                        await _safe_send(ws, {"type": "error", "code": "forbidden", "message": "Target device unavailable"})
                        continue
                    payload: Dict[str, Any] = {
                        "type": "remote_cmd",
                        "from_device_id": dev.device_id,
                        "action": action,
                        "value": msg.get("value"),
                    }
                    if action == "play_track" and clean_track is not None:
                        payload["track"] = clean_track
                        payload["position_sec"] = round(_safe_float(msg.get("position_sec"), default=0.0, lo=0.0), 3)
                        payload["is_playing"] = bool(msg.get("is_playing", True))
                    await _safe_send(target.ws, payload)
                continue

            if mtype == "room_create":
                preferred_code = _clean_room_code(msg.get("code"))
                room_name = _clean_text(msg.get("room_name"), 48)
                raw_track = msg.get("track")
                clean_track = _sanitize_server_track(raw_track) if raw_track is not None else None
                if raw_track is not None and clean_track is None:
                    await _safe_send(ws, {"type": "error", "code": "server_only", "message": "Server tracks only"})
                    continue
                if clean_track:
                    if not _is_allowed_audio_path(clean_track["path"]):
                        await _safe_send(ws, {"type": "error", "code": "unsupported_format", "message": "Only audio tracks are allowed"})
                        continue
                    if is_storage_path_forbidden(
                        clean_track["path"],
                        username,
                        user_allowed_disks,
                        is_admin=_is_admin_account(user_role, username),
                    ):
                        await _safe_send(ws, {"type": "error", "code": "forbidden", "message": "Track not allowed for this account"})
                        continue
                    if not _track_exists_in_storage(clean_track["path"]):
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
                        dev.asleep = False
                        dev.last_seen = time.time()
                        live_room.state_rev += 1
                        await _safe_send(ws, _serialize_room_state(live_room, meta_only=False, actor_device_id=dev.device_id, force_apply=True))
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
                    saved_m_vol = _clamp_vol(saved_match.get("master_volume", 100), 100) if saved_match else 100
                    saved_m_mute = bool(saved_match.get("master_muted", False)) if saved_match else False
                    saved_d_vols: Dict[str, int] = {}
                    saved_d_mutes: Dict[str, bool] = {}
                    if saved_match and isinstance(saved_match.get("device_volumes"), dict):
                        for did, dentry in saved_match["device_volumes"].items():
                            if isinstance(dentry, dict):
                                saved_d_vols[did] = _clamp_vol(dentry.get("volume", 100), 100)
                                saved_d_mutes[did] = bool(dentry.get("muted", False))
                    init_queue = _sanitize_room_queue(
                        msg.get("queue"), dev, user_id, username, user_allowed_disks, user_role, check_cross_account=False
                    ) if "queue" in msg else []
                    init_repeat = _clamp_repeat_mode(msg.get("repeat_mode"))
                    init_shuffle = bool(msg.get("is_shuffle", False))
                    init_q_title = _clean_text(msg.get("queue_title"), 80)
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
                        position_sec=_safe_float(msg.get("position_sec"), default=0.0, lo=0.0),
                        server_ts=now,
                        play_at_ts=0.0,
                        queue=init_queue,
                        repeat_mode=init_repeat,
                        is_shuffle=init_shuffle,
                        queue_title=init_q_title,
                        members={dev.device_id},
                        master_volume=saved_m_vol,
                        master_muted=saved_m_mute,
                        device_volumes=saved_d_vols,
                        device_mutes=saved_d_mutes,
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
                    dev.asleep = False
                    dev.last_seen = time.time()
                    room.state_rev += 1
                    await _safe_send(ws, _serialize_room_state(room, meta_only=False, actor_device_id=dev.device_id, force_apply=True))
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

            if mtype == "room_queue_sync":
                async with _LOCK:
                    room = _ROOMS.get(dev.room_code) if dev.room_code else None
                    if not room:
                        continue
                    is_host = dev.device_id == room.host_device_id
                    if not is_host and not room.allow_guest_control:
                        await _safe_send(ws, {"type": "error", "code": "forbidden", "message": "Only host can control queue"})
                        continue
                    if "queue" in msg:
                        room.queue = _sanitize_room_queue(
                            msg.get("queue"),
                            dev,
                            room.host_user_id,
                            room.host_username,
                            room.host_allowed_disks,
                            room.host_role,
                            check_cross_account=(not is_host),
                        )
                    if "is_shuffle" in msg:
                        room.is_shuffle = bool(msg.get("is_shuffle"))
                    if "repeat_mode" in msg:
                        room.repeat_mode = _clamp_repeat_mode(msg.get("repeat_mode"))
                    if "queue_title" in msg:
                        room.queue_title = _clean_text(msg.get("queue_title"), 80)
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
                        raw_off_f = float(raw_offset)
                        offset_val = max(-500, min(500, int(round(raw_off_f)))) if math.isfinite(raw_off_f) else None
                    except (TypeError, ValueError, OverflowError):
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
                    live_snap = _ROOMS.get(code)
                    snap_m_vol: Optional[int] = _clamp_vol(msg.get("master_volume"), 100) if "master_volume" in msg else (live_snap.master_volume if live_snap else None)
                    snap_m_mute: Optional[bool] = bool(msg.get("master_muted")) if "master_muted" in msg else (live_snap.master_muted if live_snap else None)
                    snap_d_vols: Optional[Dict[str, Dict[str, Any]]] = _snapshot_room_device_volumes(live_snap) if live_snap else None
                    try:
                        upsert_music_saved_room(
                            user_id=user_id,
                            username=username,
                            room_code=code,
                            name=name,
                            allow_guest_control=agc_val,
                            device_id=dev.device_id,
                            offset_ms=offset_val,
                            master_volume=snap_m_vol,
                            master_muted=snap_m_mute,
                            device_volumes=snap_d_vols,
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
                    off = _safe_int(msg.get("offset_ms"), default=0, lo=-500, hi=500)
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

            if mtype == "room_set_volume":
                async with _LOCK:
                    room = _ROOMS.get(dev.room_code) if dev.room_code else None
                    if not room:
                        continue
                    scope = str(msg.get("scope") or "device").strip().lower()
                    persist = bool(msg.get("persist", False))
                    can_ctrl_all = (dev.device_id == room.host_device_id) or bool(room.allow_guest_control)
                    if scope in ("universal", "master"):
                        if not can_ctrl_all:
                            await _safe_send(ws, {"type": "error", "code": "forbidden", "message": "Only host can change universal volume"})
                            continue
                        if "volume" in msg and msg.get("volume") is not None:
                            room.master_volume = _clamp_vol(msg.get("volume"), room.master_volume)
                        if "muted" in msg and msg.get("muted") is not None:
                            room.master_muted = bool(msg.get("muted"))
                        out_msg = {
                            "type": "room_volume_update",
                            "code": room.code,
                            "scope": "universal",
                            "master_volume": room.master_volume,
                            "master_muted": bool(room.master_muted),
                            "actor_device_id": dev.device_id,
                        }
                        for mid in list(room.members):
                            md = _DEVICES.get(mid)
                            if md:
                                await _safe_send(md.ws, out_msg)
                        if persist:
                            try:
                                updated = update_music_saved_room_volumes(
                                    room.host_user_id,
                                    room.code,
                                    master_volume=room.master_volume,
                                    master_muted=room.master_muted,
                                )
                                if updated:
                                    await _broadcast_saved_rooms(room.host_user_id, room.host_username)
                            except Exception:
                                pass
                    else:
                        target_id = _clean_device_id(msg.get("target_device_id") or dev.device_id)
                        if not target_id or target_id not in room.members:
                            continue
                        if target_id != dev.device_id and not can_ctrl_all:
                            await _safe_send(ws, {"type": "error", "code": "forbidden", "message": "Only host can change other devices volume"})
                            continue
                        cur_v = _clamp_vol(room.device_volumes.get(target_id, 100), 100)
                        cur_m = bool(room.device_mutes.get(target_id, False))
                        if "volume" in msg and msg.get("volume") is not None:
                            cur_v = _clamp_vol(msg.get("volume"), cur_v)
                            room.device_volumes[target_id] = cur_v
                        if "muted" in msg and msg.get("muted") is not None:
                            cur_m = bool(msg.get("muted"))
                            room.device_mutes[target_id] = cur_m
                        out_msg = {
                            "type": "room_volume_update",
                            "code": room.code,
                            "scope": "device",
                            "target_device_id": target_id,
                            "volume": cur_v,
                            "muted": cur_m,
                            "master_volume": room.master_volume,
                            "master_muted": bool(room.master_muted),
                            "actor_device_id": dev.device_id,
                        }
                        for mid in list(room.members):
                            md = _DEVICES.get(mid)
                            if md:
                                await _safe_send(md.ws, out_msg)
                        if persist:
                            try:
                                updated_host = update_music_saved_room_volumes(
                                    room.host_user_id,
                                    room.code,
                                    device_id=target_id,
                                    device_volume=cur_v,
                                    device_muted=cur_m,
                                )
                                if updated_host:
                                    await _broadcast_saved_rooms(room.host_user_id, room.host_username)
                                if dev.user_id != room.host_user_id and target_id == dev.device_id:
                                    updated_dev = update_music_saved_room_volumes(
                                        dev.user_id,
                                        room.code,
                                        device_id=target_id,
                                        device_volume=cur_v,
                                        device_muted=cur_m,
                                    )
                                    if updated_dev:
                                        await _broadcast_saved_rooms(dev.user_id, dev.username)
                            except Exception:
                                pass
                continue

            if mtype == "room_saved_set_volume":
                code = _clean_room_code(msg.get("code"))
                if len(code) != 6:
                    continue
                m_vol_in = _clamp_vol(msg.get("volume"), 100) if ("volume" in msg and msg.get("volume") is not None) else None
                m_mute_in = bool(msg.get("muted")) if ("muted" in msg and msg.get("muted") is not None) else None
                async with _LOCK:
                    try:
                        updated = update_music_saved_room_volumes(
                            user_id,
                            code,
                            master_volume=m_vol_in,
                            master_muted=m_mute_in,
                        )
                    except Exception:
                        updated = False
                    if updated:
                        live_room = _ROOMS.get(code)
                        if live_room and ((dev.device_id == live_room.host_device_id) or live_room.allow_guest_control or live_room.host_user_id == user_id):
                            if m_vol_in is not None:
                                live_room.master_volume = m_vol_in
                            if m_mute_in is not None:
                                live_room.master_muted = m_mute_in
                            out_msg = {
                                "type": "room_volume_update",
                                "code": live_room.code,
                                "scope": "universal",
                                "master_volume": live_room.master_volume,
                                "master_muted": bool(live_room.master_muted),
                                "actor_device_id": dev.device_id,
                            }
                            for mid in list(live_room.members):
                                md = _DEVICES.get(mid)
                                if md:
                                    await _safe_send(md.ws, out_msg)
                        await _broadcast_saved_rooms(user_id, username)
                continue

            if mtype == "room_ready":
                async with _LOCK:
                    room = _ROOMS.get(dev.room_code) if dev.room_code else None
                    if not room or not room.awaiting_ready:
                        continue
                    try:
                        rrev_f = float(msg.get("ready_rev") or 0)
                        if not math.isfinite(rrev_f):
                            continue
                        rrev = int(rrev_f)
                    except (TypeError, ValueError, OverflowError):
                        continue
                    if rrev != room.ready_rev:
                        continue
                    dev.audio_ready = True
                    room.ready_devices.add(dev.device_id)
                    target_exp = {
                        m for m in (room.expected_ready_devices or _barrier_eligible_members(room))
                        if m in room.members
                    }
                    if not target_exp or target_exp.issubset(room.ready_devices):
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
                            if not _is_allowed_audio_path(clean_track["path"]):
                                await _safe_send(ws, {"type": "error", "code": "unsupported_format", "message": "Only audio tracks are allowed"})
                                continue
                            caller_forbidden = is_storage_path_forbidden(
                                clean_track["path"],
                                dev.username,
                                dev.allowed_disks,
                                is_admin=_is_admin_account(dev.role, dev.username),
                            )
                            host_forbidden = is_storage_path_forbidden(
                                clean_track["path"],
                                room.host_username,
                                room.host_allowed_disks,
                                is_admin=_is_admin_account(room.host_role, room.host_username),
                            )
                            if caller_forbidden or host_forbidden:
                                await _safe_send(ws, {"type": "error", "code": "forbidden", "message": "Track not allowed on this room"})
                                continue
                            if not _track_exists_in_storage(clean_track["path"]):
                                await _safe_send(ws, {"type": "error", "code": "not_found", "message": "Track not found on server"})
                                continue
                            room.track = clean_track
                            track_changed = True
                    now = time.time()
                    dev.asleep = False
                    dev.last_seen = now
                    old_pos = _current_room_pos(room)
                    if "is_playing" in msg:
                        room.is_playing = bool(msg.get("is_playing")) and room.track is not None
                    if "position_sec" in msg:
                        room.position_sec = _safe_float(msg.get("position_sec"), default=old_pos, lo=0.0)
                    else:
                        room.position_sec = old_pos
                    if "queue" in msg:
                        room.queue = _sanitize_room_queue(
                            msg.get("queue"),
                            dev,
                            room.host_user_id,
                            room.host_username,
                            room.host_allowed_disks,
                            room.host_role,
                            check_cross_account=(not is_host),
                        )
                    if "is_shuffle" in msg:
                        room.is_shuffle = bool(msg.get("is_shuffle"))
                    if "repeat_mode" in msg:
                        room.repeat_mode = _clamp_repeat_mode(msg.get("repeat_mode"))
                    if "queue_title" in msg:
                        room.queue_title = _clean_text(msg.get("queue_title"), 80)
                    action_name = str(msg.get("action") or "").strip().lower()
                    is_seek = (action_name == "seek") or (abs(room.position_sec - old_pos) > 1.5)
                    room.server_ts = now
                    eligible = _barrier_eligible_members(room, now)
                    if dev.device_id in room.members:
                        eligible.add(dev.device_id)
                    use_barrier = bool(
                        room.is_playing
                        and len(eligible) > 1
                        and (track_changed or not was_playing or is_seek)
                    )
                    _cancel_ready_task(room)
                    if use_barrier:
                        room.awaiting_ready = True
                        room.ready_rev += 1
                        room.ready_devices.clear()
                        room.expected_ready_devices = set(eligible)
                        room.play_at_ts = 0.0
                        for mid in list(room.members):
                            md = _DEVICES.get(mid)
                            if md:
                                md.audio_ready = False
                        room.ready_task = asyncio.create_task(_ready_barrier_timeout(room.code, room.ready_rev))
                    else:
                        room.awaiting_ready = False
                        room.ready_devices.clear()
                        room.expected_ready_devices.clear()
                        room.play_at_ts = (now + (0.08 if len(eligible) <= 1 else _PLAY_LEAD_SEC)) if room.is_playing else 0.0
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
                    engine = str(msg.get("engine") or "").strip().lower()
                    prev_playing = room.is_playing
                    prev_pos = _current_room_pos(room)
                    next_playing = (
                        (bool(msg.get("is_playing")) and room.track is not None)
                        if "is_playing" in msg
                        else prev_playing
                    )
                    next_pos = room.position_sec
                    has_pos = "position_sec" in msg
                    if has_pos:
                        raw_pos = _safe_float(msg.get("position_sec"), default=room.position_sec, lo=0.0)
                        transit = 0.0
                        if next_playing and msg.get("client_server_ts") is not None:
                            try:
                                c_ts = float(msg.get("client_server_ts"))
                                transit = max(-0.25, min(0.6, now - c_ts)) if math.isfinite(c_ts) else 0.0
                            except (TypeError, ValueError, OverflowError):
                                transit = 0.0
                        next_pos = max(0.0, raw_pos + transit)
                    if (
                        engine == "webaudio"
                        and next_playing == prev_playing
                        and (not has_pos or abs(next_pos - prev_pos) < 0.25)
                    ):
                        continue
                    room.is_playing = next_playing
                    if has_pos:
                        room.position_sec = next_pos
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

            if mtype == "room_calibrate_start":
                async with _LOCK:
                    room = _ROOMS.get(dev.room_code) if dev.room_code else None
                    if not room:
                        await _safe_send(ws, {"type": "error", "code": "room_not_found", "message": "Join a room first"})
                        continue
                    now = time.time()
                    if room.cal_id and (now - room.cal_started_at) < _CAL_TIMEOUT_SEC:
                        await _safe_send(ws, {"type": "error", "code": "cal_in_progress", "message": "Calibration already in progress"})
                        continue
                    eligible = {m for m in _barrier_eligible_members(room, now) if m in room.members}
                    if dev.device_id in room.members:
                        eligible.add(dev.device_id)
                    if len(eligible) < 2:
                        await _safe_send(ws, {"type": "error", "code": "need_two_devices", "message": "Need at least 2 awake devices in the room"})
                        continue
                    others = sorted(m for m in eligible if m != dev.device_id)
                    ordered = [dev.device_id] + others[: max(0, _CAL_MAX_DEVICES - 1)]
                    room.cal_was_playing = bool(room.is_playing and room.track)
                    room.cal_resume_pos = _current_room_pos(room)
                    _cancel_ready_task(room)
                    _cancel_cal_timeout_task(room)
                    room.awaiting_ready = False
                    room.cal_id = "cal_" + secrets.token_hex(4)
                    room.cal_listener_id = dev.device_id
                    room.cal_started_at = now
                    room.cal_timeout_task = asyncio.create_task(_calibration_timeout(room.code, room.cal_id))
                    start_ts = round(now + _CAL_PREP_SEC, 4)
                    passes = 2 if len(ordered) <= 4 else 1
                    slots: List[Dict[str, Any]] = []
                    for idx, mid in enumerate(ordered):
                        md = _DEVICES.get(mid)
                        chirp_ts_list = [
                            round(start_ts + (p * len(ordered) + idx) * _CAL_SLOT_SPACING_SEC, 4)
                            for p in range(passes)
                        ]
                        slots.append({
                            "device_id": mid,
                            "device_name": md.device_name if md else "Device",
                            "chirp_ts": chirp_ts_list[0],
                            "chirp_ts_list": chirp_ts_list,
                        })
                    end_ts = round(start_ts + passes * len(ordered) * _CAL_SLOT_SPACING_SEC + _CAL_TAIL_SEC, 4)
                    room.cal_slots = slots
                    plan_msg = {
                        "type": "room_calibrate_plan",
                        "code": room.code,
                        "cal_id": room.cal_id,
                        "listener_device_id": dev.device_id,
                        "listener_device_name": dev.device_name,
                        "was_playing": room.cal_was_playing,
                        "passes": passes,
                        "slots": slots,
                        "start_ts": start_ts,
                        "end_ts": end_ts,
                    }
                    for mid in list(room.members):
                        md = _DEVICES.get(mid)
                        if md:
                            await _safe_send(md.ws, plan_msg)
                continue

            if mtype == "room_calibrate_result":
                async with _LOCK:
                    room = _ROOMS.get(dev.room_code) if dev.room_code else None
                    if not room or not room.cal_id:
                        continue
                    if str(msg.get("cal_id") or "") != room.cal_id:
                        continue
                    if dev.device_id != room.cal_listener_id:
                        continue
                    raw_offsets = msg.get("offsets")
                    clean_offsets: Dict[str, int] = {}
                    if isinstance(raw_offsets, dict):
                        for target_id, raw_val in raw_offsets.items():
                            tid = _clean_device_id(target_id)
                            if tid not in room.members:
                                continue
                            try:
                                raw_val_f = float(raw_val)
                                if not math.isfinite(raw_val_f):
                                    continue
                                clamped = max(-500, min(500, int(round(raw_val_f))))
                            except (TypeError, ValueError, OverflowError):
                                continue
                            clean_offsets[tid] = clamped
                    raw_missing = msg.get("missing")
                    clean_missing: List[str] = []
                    if isinstance(raw_missing, list):
                        clean_missing = [_clean_text(x, 60) for x in raw_missing[:8] if _clean_text(x, 60)]
                    affected_users: Dict[int, str] = {}
                    for tid, off_ms in clean_offsets.items():
                        td = _DEVICES.get(tid)
                        if td:
                            try:
                                update_music_saved_room_device_offset(td.user_id, room.code, tid, off_ms)
                            except Exception:
                                pass
                            affected_users[td.user_id] = td.username
                    applied_msg = {
                        "type": "room_calibrate_applied",
                        "code": room.code,
                        "cal_id": room.cal_id,
                        "offsets": clean_offsets,
                        "missing": clean_missing,
                        "listener_device_name": dev.device_name,
                    }
                    for mid in list(room.members):
                        md = _DEVICES.get(mid)
                        if md:
                            await _safe_send(md.ws, applied_msg)
                    if affected_users:
                        for uid, uname in affected_users.items():
                            await _broadcast_saved_rooms(uid, uname)
                    else:
                        await _broadcast_saved_rooms(room.host_user_id, room.host_username)
                    await _finish_calibration_resume_locked(room, time.time())
                continue

            if mtype == "room_calibrate_cancel":
                async with _LOCK:
                    room = _ROOMS.get(dev.room_code) if dev.room_code else None
                    if not room or not room.cal_id:
                        continue
                    req_cal_id = str(msg.get("cal_id") or "")
                    if req_cal_id and req_cal_id != room.cal_id:
                        continue
                    if dev.device_id not in (room.cal_listener_id, room.host_device_id):
                        continue
                    reason = _clean_text(msg.get("reason") or "Calibration cancelled", 120)
                    cancel_msg = {
                        "type": "room_calibrate_cancelled",
                        "code": room.code,
                        "cal_id": room.cal_id,
                        "reason": reason,
                    }
                    for mid in list(room.members):
                        md = _DEVICES.get(mid)
                        if md:
                            await _safe_send(md.ws, cancel_msg)
                    await _finish_calibration_resume_locked(room, time.time())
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
