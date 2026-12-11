"""
Remote Touchpad, Keyboard, and Media Control WebSocket Relay (MyServer Backend)
- Zero cross-account leakage: every Desktop agent is isolated under (username, device_id).
- Strict event allowlist & coordinate clamping.
- 15-minute idle timeout on controller WebSocket.
"""

import asyncio
import ipaddress
import json
import time
from typing import Any, Dict, Optional, Tuple

from fastapi import APIRouter, Depends, Query, WebSocket, WebSocketDisconnect
try:
    from fastapi import Response
except ImportError:
    Response = object

from app.auth import get_current_user, verify_access_token, verify_active_jwt_user

router = APIRouter(prefix="/api/v1/remote", tags=["remote"])

# Keyed by (username_lower, device_id) -> {"ws": WebSocket, "device_name": str, "connected_at": int, "controller_ws": Optional[WebSocket]}
_REMOTE_AGENTS: Dict[Tuple[str, str], Dict[str, Any]] = {}

_ALLOWED_CLICK_BUTTONS = {"left", "right", "middle"}
_ALLOWED_CLICK_ACTIONS = {"click", "dblclick", "down", "up"}
_ALLOWED_MEDIA_ACTIONS = {
    "play_pause",
    "vol_up",
    "vol_down",
    "mute",
    "next",
    "prev",
    "seek_back",
    "seek_fwd",
    "fullscreen",
    "present_start",
    "present_current",
    "blackout",
}
_ALLOWED_KEYS = {
    "enter",
    "backspace",
    "escape",
    "tab",
    "space",
    "up",
    "down",
    "left",
    "right",
    "home",
    "end",
    "pageup",
    "pagedown",
    "f5",
    "f11",
}
_ALLOWED_LASER_ACTIONS = {"start", "move", "stop", "scope_active", "scope_all"}
_IDLE_TIMEOUT_SEC = 900.0
_MAX_MSG_BYTES = 512
_MAX_AGENT_MSG_BYTES = 1024


def sanitize_agent_notification(raw: Any) -> Optional[Dict[str, Any]]:
    """Validate an agent->controller notification (gamepad_status or direct_offer) strictly."""
    if not isinstance(raw, dict):
        return None
    msg_type = str(raw.get("type") or "").strip().lower()
    if msg_type == "gamepad_status":
        return {
            "type": "gamepad_status",
            "backend": str(raw.get("backend") or "unknown")[:32],
            "vigem_installed": bool(raw.get("vigem_installed", False)),
        }
    if msg_type == "direct_offer":
        raw_ips = raw.get("ips")
        if not isinstance(raw_ips, list):
            return None
        safe_ips = []
        for item in raw_ips[:8]:
            try:
                ip_obj = ipaddress.IPv4Address(str(item or "").strip())
            except Exception:
                continue
            if ip_obj.is_loopback or ip_obj.is_unspecified or ip_obj.is_multicast:
                continue
            ip_s = str(ip_obj)
            if ip_s not in safe_ips:
                safe_ips.append(ip_s)
        try:
            port = int(raw.get("port", 0))
        except Exception:
            return None
        key_s = str(raw.get("key") or "").strip()
        if not safe_ips or port <= 0 or port > 65535 or not key_s or len(key_s) > 64:
            return None
        return {
            "type": "direct_offer",
            "ips": safe_ips,
            "port": port,
            "key": key_s,
        }
    return None


def sanitize_remote_event(raw: Any) -> Optional[Dict[str, Any]]:
    """Validate and clamp an incoming remote control event against the strict allowlist."""
    if not isinstance(raw, dict):
        return None
    ev_type = str(raw.get("type") or "").strip().lower()
    if ev_type == "ping":
        return {"type": "ping"}
    if ev_type == "move":
        try:
            dx = max(-200, min(200, int(round(float(raw.get("dx", 0))))))
            dy = max(-200, min(200, int(round(float(raw.get("dy", 0))))))
        except Exception:
            return None
        if dx == 0 and dy == 0:
            return None
        return {"type": "move", "dx": dx, "dy": dy}
    if ev_type == "click":
        btn = str(raw.get("button") or "left").strip().lower()
        act = str(raw.get("action") or "click").strip().lower()
        if btn not in _ALLOWED_CLICK_BUTTONS or act not in _ALLOWED_CLICK_ACTIONS:
            return None
        return {"type": "click", "button": btn, "action": act}
    if ev_type == "scroll":
        try:
            dy = max(-240, min(240, int(round(float(raw.get("dy", 0))))))
            dx = max(-240, min(240, int(round(float(raw.get("dx", 0))))))
        except Exception:
            return None
        if dx == 0 and dy == 0:
            return None
        return {"type": "scroll", "dx": dx, "dy": dy}
    if ev_type == "zoom":
        try:
            delta = max(-240, min(240, int(round(float(raw.get("delta", 0))))))
        except Exception:
            return None
        if delta == 0:
            return None
        return {"type": "zoom", "delta": delta}
    if ev_type == "media":
        act = str(raw.get("action") or "").strip().lower()
        if act not in _ALLOWED_MEDIA_ACTIONS:
            return None
        return {"type": "media", "action": act}
    if ev_type == "key":
        name = str(raw.get("name") or "").strip().lower()
        if name not in _ALLOWED_KEYS:
            return None
        return {"type": "key", "name": name}
    if ev_type == "text":
        txt_raw = str(raw.get("text") or "")
        cleaned = "".join(ch for ch in txt_raw if ord(ch) >= 32 and ch != "\x7f")[:120]
        if not cleaned:
            return None
        return {"type": "text", "text": cleaned}
    if ev_type == "gamepad_state":
        try:
            buttons = int(raw.get("buttons", 0)) & 0xFFFF
            lt = max(0, min(255, int(round(float(raw.get("lt", 0))))))
            rt = max(0, min(255, int(round(float(raw.get("rt", 0))))))
            lx = max(-32768, min(32767, int(round(float(raw.get("lx", 0))))))
            ly = max(-32768, min(32767, int(round(float(raw.get("ly", 0))))))
            rx = max(-32768, min(32767, int(round(float(raw.get("rx", 0))))))
            ry = max(-32768, min(32767, int(round(float(raw.get("ry", 0))))))
        except Exception:
            return None
        return {
            "type": "gamepad_state",
            "buttons": buttons,
            "lt": lt,
            "rt": rt,
            "lx": lx,
            "ly": ly,
            "rx": rx,
            "ry": ry,
        }
    if ev_type == "laser":
        act = str(raw.get("action") or "move").strip().lower()
        if act not in _ALLOWED_LASER_ACTIONS:
            return None
        try:
            dx = max(-250, min(250, int(round(float(raw.get("dx", 0))))))
            dy = max(-250, min(250, int(round(float(raw.get("dy", 0))))))
        except Exception:
            return None
        if act == "move" and dx == 0 and dy == 0:
            return None
        return {"type": "laser", "action": act, "dx": dx, "dy": dy}
    if ev_type in ("gamepad_release", "gamepad_prepare", "gamepad_disconnect"):
        return {"type": ev_type}
    return None


def _authenticate_ws(ws: WebSocket, token_query: str = "") -> Optional[Dict[str, Any]]:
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
        user_rec = verify_active_jwt_user(payload, allow_stream_scope=False)
        return user_rec
    except Exception:
        return None


def list_remote_targets_for_user(username: str) -> list:
    target_u = str(username or "").strip().lower()
    if not target_u:
        return []
    out = []
    for (u, dev_id), info in list(_REMOTE_AGENTS.items()):
        if u != target_u:
            continue
        out.append(
            {
                "device_id": dev_id,
                "device_name": str(info.get("device_name") or dev_id),
                "connected_at": int(info.get("connected_at") or 0),
            }
        )
    out.sort(key=lambda x: x["device_name"].lower())
    return out


def _schedule_ws_close(ws: Any, code: int = 4001) -> None:
    if ws is None:
        return
    try:
        loop = asyncio.get_running_loop()
        loop.create_task(ws.close(code=code))
        return
    except Exception:
        pass


def disconnect_remote_agent(username: str, device_id: Optional[str] = None) -> int:
    """Immediately drop active Remote Input agent/controller WebSockets for username (and optional device_id)."""
    want_user = str(username or "").strip().lower()
    want_dev = str(device_id or "").strip() or None
    if not want_user:
        return 0
    closed = 0
    for key in list(_REMOTE_AGENTS.keys()):
        u, dev_id = key
        if u != want_user:
            continue
        if want_dev and dev_id != want_dev:
            continue
        entry = _REMOTE_AGENTS.pop(key, None)
        if entry:
            closed += 1
            _schedule_ws_close(entry.get("controller_ws"), code=4001)
            _schedule_ws_close(entry.get("ws"), code=4001)
    return closed


@router.get("/targets")
def get_remote_targets(
    response: Response = None,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Return active opt-in Remote Input Desktop agents owned by the current authenticated user."""
    if response is not None:
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    caller_user = str(current_user.get("username") or current_user.get("sub") or "").strip().lower()
    return {"targets": list_remote_targets_for_user(caller_user)}


@router.websocket("/ws/agent")
async def remote_agent_ws(
    websocket: WebSocket,
    token: str = Query(default=""),
    device_id: str = Query(default=""),
    device_name: str = Query(default=""),
):
    """WebSocket connection maintained by an opt-in MyServer Desktop Companion."""
    user_rec = _authenticate_ws(websocket, token)
    clean_dev_id = str(device_id or "").strip()[:80]
    if not user_rec or not clean_dev_id:
        await websocket.close(code=4401)
        return
    username = str(user_rec.get("username") or "").strip().lower()
    if not username:
        await websocket.close(code=4401)
        return
    clean_name = str(device_name or clean_dev_id).strip()[:120] or clean_dev_id

    await websocket.accept()
    key = (username, clean_dev_id)
    prev = _REMOTE_AGENTS.get(key)
    if prev and prev.get("ws") is not websocket:
        try:
            await prev["ws"].close(code=4000)
        except Exception:
            pass

    _REMOTE_AGENTS[key] = {
        "ws": websocket,
        "device_name": clean_name,
        "connected_at": int(time.time()),
        "controller_ws": None,
    }
    try:
        while True:
            msg = await websocket.receive_text()
            if msg == "ping":
                await websocket.send_text('{"type":"pong"}')
                continue
            if len(msg) <= _MAX_AGENT_MSG_BYTES:
                try:
                    parsed = json.loads(msg)
                except Exception:
                    parsed = None
                safe_note = sanitize_agent_notification(parsed)
                if safe_note is not None:
                    cur_entry = _REMOTE_AGENTS.get(key)
                    ctrl = cur_entry.get("controller_ws") if cur_entry else None
                    if ctrl is not None:
                        try:
                            await ctrl.send_text(json.dumps(safe_note))
                        except Exception:
                            pass
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        cur = _REMOTE_AGENTS.get(key)
        if cur and cur.get("ws") is websocket:
            ctrl = cur.get("controller_ws")
            if ctrl is not None:
                try:
                    await ctrl.close(code=4001)
                except Exception:
                    pass
            _REMOTE_AGENTS.pop(key, None)


@router.websocket("/ws/control")
async def remote_control_ws(
    websocket: WebSocket,
    token: str = Query(default=""),
    target_device_id: str = Query(default=""),
):
    """WebSocket connection from Android/Web controller targeting 1 specific Desktop owned by same user."""
    user_rec = _authenticate_ws(websocket, token)
    clean_target = str(target_device_id or "").strip()[:80]
    if not user_rec or not clean_target:
        await websocket.close(code=4401)
        return
    username = str(user_rec.get("username") or "").strip().lower()
    key = (username, clean_target)
    agent_entry = _REMOTE_AGENTS.get(key)
    if not agent_entry or agent_entry.get("ws") is None:
        await websocket.close(code=4004)
        return

    await websocket.accept()
    prev_ctrl = agent_entry.get("controller_ws")
    if prev_ctrl is not None and prev_ctrl is not websocket:
        try:
            await prev_ctrl.close(code=4002)
        except Exception:
            pass
    agent_entry["controller_ws"] = websocket

    try:
        await agent_entry["ws"].send_text(
            json.dumps({"type": "session_start", "controller": username})
        )
    except Exception:
        await websocket.close(code=4004)
        return

    try:
        while True:
            raw_txt = await asyncio.wait_for(websocket.receive_text(), timeout=_IDLE_TIMEOUT_SEC)
            if len(raw_txt) > _MAX_MSG_BYTES:
                continue
            try:
                parsed = json.loads(raw_txt)
            except Exception:
                continue
            clean_ev = sanitize_remote_event(parsed)
            if not clean_ev:
                continue
            if clean_ev["type"] == "ping":
                await websocket.send_text('{"type":"pong"}')
                continue
            cur_entry = _REMOTE_AGENTS.get(key)
            if not cur_entry or cur_entry.get("ws") is None or cur_entry.get("controller_ws") is not websocket:
                break
            await cur_entry["ws"].send_text(json.dumps(clean_ev))
    except (WebSocketDisconnect, asyncio.TimeoutError):
        pass
    except Exception:
        pass
    finally:
        cur_entry = _REMOTE_AGENTS.get(key)
        if cur_entry and cur_entry.get("controller_ws") is websocket:
            cur_entry["controller_ws"] = None
            try:
                if cur_entry.get("ws") is not None:
                    await cur_entry["ws"].send_text('{"type":"session_end"}')
            except Exception:
                pass
