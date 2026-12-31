"""
Screen Stream Signaling & Security Router (MyServer Backend — Fase 0)

Provides:
- SQLite schema for trusted paired devices (`screen_trusted_peers`) and per-host settings (`screen_host_settings`).
- Isolated WebSocket signaling (`/api/v1/screen-stream/ws`) for P2P WebRTC (`Remote PC` & `Remote Phone`).
- Same-account target discovery (`GET /targets`), Trusted Device pairing (Ed25519/X25519 pubkey exchange),
  optional strict PIN per session, and 1-click revoke.
- Cross-account zero-enumeration one-time PIN (6-8 chars, 3m TTL, SHA-256 hash-only, 5 fails / 300s rate limit)
  with explicit Host Accept/Reject confirmation (`45s` timeout) before any SDP/ICE relay.
- Self-Mirror Loop Guard blocking `A -> A` and reverse `B -> A` while `A -> B` is active.
- Auto-route ICE server config (STUN + optional coturn HMAC-SHA1 ephemeral TURN or static external TURN).
- Instant revocation hook `disconnect_screen_stream_user(username, device_id=None, reason=...)`.

Completely decoupled from `app/routers/remote.py`.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import secrets
import time
import uuid
from collections import deque
from typing import Any, Deque, Dict, List, Optional, Tuple

try:
    from fastapi import APIRouter, Body, Depends, Query, Request, Response, WebSocket, WebSocketDisconnect
except ImportError:  # pragma: no cover - pure-Python test environment without FastAPI
    Depends = lambda fn=None: fn
    Body = lambda default=..., **kw: default
    Query = lambda default=None, **kw: default
    Request = Any  # type: ignore
    Response = object  # type: ignore
    WebSocket = object  # type: ignore
    WebSocketDisconnect = Exception  # type: ignore

    class APIRouter:  # type: ignore
        def __init__(self, **kw: Any):
            pass

        def _reg(self, *args: Any, **kwargs: Any):
            return lambda fn: fn

        get = post = put = delete = patch = websocket = _reg

import app.config as _app_config
from app.auth import HTTPException, get_control_plane_user, verify_access_token, verify_active_jwt_user
from app.database import get_db

router = APIRouter(prefix="/api/v1/screen-stream", tags=["screen-stream"])

# Constants
PROTOCOL_VERSION = 1
PIN_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
PIN_MIN_LEN = 6
PIN_MAX_LEN = 8
DEFAULT_PIN_TTL_SEC = 180
MAX_PIN_TTL_SEC = 180
HOST_CONFIRM_TIMEOUT_SEC = 45.0
GUEST_FAIL_LIMIT = 5
GUEST_FAIL_WINDOW_SEC = 300.0
WS_PING_INTERVAL_SEC = 15.0
WS_DEAD_TIMEOUT_SEC = 35.0
MAX_SIGNALING_MSG_BYTES = 65536

_ALLOWED_PLATFORMS = {"windows", "android", "web", "linux"}
_ALLOWED_ROLES = {"host", "client", "both"}
_ALLOWED_TARGET_KINDS = {"pc_host", "android_host"}
_ALLOWED_MODES = {"view_only", "control"}
_ACTIVE_GUARD_STATES = {"host_confirm", "negotiating", "streaming"}
_RELAY_ALLOWED_STATES = {"negotiating", "streaming"}

# In-memory runtime state
# Peers keyed by (owner_user_id, device_id)
_PEERS: Dict[Tuple[int, str], Dict[str, Any]] = {}
# Active & pending sessions keyed by session_id
_SESSIONS: Dict[str, Dict[str, Any]] = {}
# Same-account pairing PINs keyed by sha256_hex (NO plaintext PIN stored)
_PAIR_PINS: Dict[str, Dict[str, Any]] = {}
# Cross-account guest PINs keyed by sha256_hex (NO plaintext PIN stored)
_GUEST_PINS: Dict[str, Dict[str, Any]] = {}
# Guest tickets issued after matching guest PIN, keyed by sha256_hex
_GUEST_TICKETS: Dict[str, Dict[str, Any]] = {}
# Rate limit failure timestamps keyed by (user_id, client_ip)
_GUEST_PIN_FAILS: Dict[Tuple[int, str], Deque[float]] = {}


def _now_ts() -> float:
    return time.time()


def _resolve_db_path(db_path: Optional[str] = None) -> str:
    return db_path or _app_config.DB_PATH


def _db_conn(db_path: Optional[str] = None):
    return get_db(_resolve_db_path(db_path))


def reset_runtime_state() -> None:
    """Clear in-memory signaling state (for deterministic unit tests)."""
    _PEERS.clear()
    _SESSIONS.clear()
    _PAIR_PINS.clear()
    _GUEST_PINS.clear()
    _GUEST_TICKETS.clear()
    _GUEST_PIN_FAILS.clear()


def init_screen_stream_tables(db_path: Optional[str] = None) -> None:
    """Create SQLite tables required for Screen Stream trusted devices & host settings."""
    with _db_conn(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS screen_trusted_peers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_user_id INTEGER NOT NULL,
                host_device_id TEXT NOT NULL,
                client_device_id TEXT NOT NULL,
                client_name TEXT NOT NULL DEFAULT '',
                client_pubkey_b64 TEXT NOT NULL,
                host_pubkey_b64 TEXT NOT NULL DEFAULT '',
                created_at INTEGER NOT NULL,
                last_used_at INTEGER NOT NULL,
                UNIQUE(owner_user_id, host_device_id, client_device_id)
            )
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_screen_trusted_peers_owner_host
            ON screen_trusted_peers(owner_user_id, host_device_id)
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS screen_host_settings (
                owner_user_id INTEGER NOT NULL,
                host_device_id TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                require_pin_every_session INTEGER NOT NULL DEFAULT 0,
                allow_guest_pin INTEGER NOT NULL DEFAULT 1,
                default_guest_mode TEXT NOT NULL DEFAULT 'view_only',
                updated_at INTEGER NOT NULL,
                PRIMARY KEY(owner_user_id, host_device_id)
            )
            """
        )


def _hash_secret(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _normalize_pin(raw: Any) -> str:
    text = str(raw or "")
    cleaned = "".join(ch for ch in text if not ch.isspace() and ch != "-").upper()
    return cleaned


def _validate_pin(raw: Any) -> Optional[str]:
    norm = _normalize_pin(raw)
    if len(norm) < PIN_MIN_LEN or len(norm) > PIN_MAX_LEN:
        return None
    if any(ch not in PIN_ALPHABET for ch in norm):
        return None
    return norm


def _generate_pin(length: int = 6) -> str:
    eff_len = max(PIN_MIN_LEN, min(PIN_MAX_LEN, int(length)))
    return "".join(secrets.choice(PIN_ALPHABET) for _ in range(eff_len))


def _clean_device_id(raw: Any) -> str:
    val = str(raw or "").strip()[:80]
    return val


def _clean_device_name(raw: Any, fallback: str = "Device") -> str:
    val = str(raw or "").strip()[:120]
    return val or fallback


def _caller_identity(current_user: Dict[str, Any]) -> Tuple[int, str]:
    uid = current_user.get("id")
    if uid is None:
        uid = current_user.get("uid")
    try:
        uid_int = int(uid)
    except (TypeError, ValueError):
        raise HTTPException(status_code=401, detail="Identitas akun tidak valid.")
    uname = str(current_user.get("username") or current_user.get("sub") or "").strip().lower()
    if uid_int <= 0 or not uname:
        raise HTTPException(status_code=401, detail="Autentikasi diperlukan.")
    return uid_int, uname


def _extract_client_ip(request: Any) -> str:
    if request is None:
        return "local"
    client = getattr(request, "client", None)
    host = getattr(client, "host", None) if client is not None else None
    if host:
        return str(host)[:64]
    return "local"


def _prune_expired_pins(now: Optional[float] = None) -> None:
    ts = now if now is not None else _now_ts()
    for store in (_PAIR_PINS, _GUEST_PINS, _GUEST_TICKETS):
        for key in list(store.keys()):
            entry = store.get(key)
            if not entry or float(entry.get("expires_at", 0.0)) <= ts:
                store.pop(key, None)


def _prune_expired_sessions(now: Optional[float] = None) -> List[Dict[str, Any]]:
    ts = now if now is not None else _now_ts()
    expired: List[Dict[str, Any]] = []
    for sid in list(_SESSIONS.keys()):
        sess = _SESSIONS.get(sid)
        if not sess:
            continue
        if sess.get("state") == "host_confirm" and float(sess.get("confirm_deadline", 0.0)) <= ts:
            removed = _SESSIONS.pop(sid, None)
            if removed:
                expired.append(removed)
    return expired


def _record_guest_pin_failure(user_id: int, client_ip: str, now: Optional[float] = None) -> None:
    ts = now if now is not None else _now_ts()
    key = (int(user_id), str(client_ip or "local"))
    bucket = _GUEST_PIN_FAILS.setdefault(key, deque())
    cutoff = ts - GUEST_FAIL_WINDOW_SEC
    while bucket and bucket[0] <= cutoff:
        bucket.popleft()
    bucket.append(ts)


def _is_guest_pin_rate_limited(user_id: int, client_ip: str, now: Optional[float] = None) -> bool:
    ts = now if now is not None else _now_ts()
    key = (int(user_id), str(client_ip or "local"))
    bucket = _GUEST_PIN_FAILS.get(key)
    if not bucket:
        return False
    cutoff = ts - GUEST_FAIL_WINDOW_SEC
    while bucket and bucket[0] <= cutoff:
        bucket.popleft()
    return len(bucket) >= GUEST_FAIL_LIMIT


def _get_host_settings_row(owner_user_id: int, host_device_id: str, db_path: Optional[str] = None) -> Dict[str, Any]:
    with _db_conn(db_path) as conn:
        init_screen_stream_tables(db_path)
        row = conn.execute(
            """
            SELECT owner_user_id, host_device_id, enabled, require_pin_every_session,
                   allow_guest_pin, default_guest_mode, updated_at
            FROM screen_host_settings
            WHERE owner_user_id = ? AND host_device_id = ?
            """,
            (int(owner_user_id), host_device_id),
        ).fetchone()
    if not row:
        return {
            "owner_user_id": int(owner_user_id),
            "host_device_id": host_device_id,
            "enabled": True,
            "require_pin_every_session": False,
            "allow_guest_pin": True,
            "default_guest_mode": "view_only",
            "updated_at": 0,
        }
    return {
        "owner_user_id": int(row["owner_user_id"]),
        "host_device_id": str(row["host_device_id"]),
        "enabled": bool(row["enabled"]),
        "require_pin_every_session": bool(row["require_pin_every_session"]),
        "allow_guest_pin": bool(row["allow_guest_pin"]),
        "default_guest_mode": str(row["default_guest_mode"] or "view_only"),
        "updated_at": int(row["updated_at"] or 0),
    }


def _get_trusted_peer_record(
    owner_user_id: int,
    host_device_id: str,
    client_device_id: str,
    db_path: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    with _db_conn(db_path) as conn:
        init_screen_stream_tables(db_path)
        row = conn.execute(
            """
            SELECT id, owner_user_id, host_device_id, client_device_id, client_name,
                   client_pubkey_b64, host_pubkey_b64, created_at, last_used_at
            FROM screen_trusted_peers
            WHERE owner_user_id = ? AND host_device_id = ? AND client_device_id = ?
            LIMIT 1
            """,
            (int(owner_user_id), host_device_id, client_device_id),
        ).fetchone()
    if not row:
        return None
    return {
        "id": int(row["id"]),
        "owner_user_id": int(row["owner_user_id"]),
        "host_device_id": str(row["host_device_id"]),
        "client_device_id": str(row["client_device_id"]),
        "client_name": str(row["client_name"] or ""),
        "client_pubkey_b64": str(row["client_pubkey_b64"] or ""),
        "host_pubkey_b64": str(row["host_pubkey_b64"] or ""),
        "created_at": int(row["created_at"] or 0),
        "last_used_at": int(row["last_used_at"] or 0),
    }


def _touch_trusted_peer(peer_id: int, db_path: Optional[str] = None) -> None:
    with _db_conn(db_path) as conn:
        init_screen_stream_tables(db_path)
        conn.execute(
            "UPDATE screen_trusted_peers SET last_used_at = ? WHERE id = ?",
            (int(_now_ts()), int(peer_id)),
        )


def check_self_mirror_loop(
    host_user_id: int,
    host_device_id: str,
    client_user_id: int,
    client_device_id: str,
) -> Optional[str]:
    """
    Returns an error code if starting `host -> client` would create a self-mirror loop,
    or None when allowed.
    """
    h_key = (int(host_user_id), str(host_device_id))
    c_key = (int(client_user_id), str(client_device_id))
    if h_key == c_key:
        return "self_mirror_blocked"
    _prune_expired_sessions()
    for sess in _SESSIONS.values():
        if sess.get("state") not in _ACTIVE_GUARD_STATES:
            continue
        active_host = (int(sess["host_user_id"]), str(sess["host_device_id"]))
        active_client = (int(sess["client_user_id"]), str(sess["client_device_id"]))
        if active_host == c_key and active_client == h_key:
            return "self_mirror_blocked"
    return None


async def _send_ws_json(ws: Any, payload: Dict[str, Any]) -> bool:
    if ws is None:
        return False
    try:
        await ws.send_text(json.dumps(payload))
        return True
    except Exception:
        return False


def _schedule_ws_send_and_close(ws: Any, payload: Optional[Dict[str, Any]] = None, code: int = 4001) -> None:
    if ws is None:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    async def _run() -> None:
        if payload is not None:
            try:
                await ws.send_text(json.dumps(payload))
            except Exception:
                pass
        try:
            await ws.close(code=code)
        except Exception:
            pass

    loop.create_task(_run())


def _schedule_ws_send(ws: Any, payload: Dict[str, Any]) -> None:
    if ws is None:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    loop.create_task(_send_ws_json(ws, payload))


def disconnect_screen_stream_user(
    username: str,
    device_id: Optional[str] = None,
    reason: str = "session_revoked",
) -> int:
    """
    Immediately revoke active Screen Stream WebSocket peers and sessions owned by
    `username` (optionally scoped to `device_id`). Notifies both affected sockets
    and any connected remote peer before closing affected sockets with code 4001.
    """
    want_user = str(username or "").strip().lower()
    want_dev = _clean_device_id(device_id) if device_id else None
    if not want_user:
        return 0

    affected_keys: List[Tuple[int, str]] = []
    affected_ws: Dict[Tuple[int, str], Any] = {}
    for key, peer in list(_PEERS.items()):
        if str(peer.get("username") or "").strip().lower() != want_user:
            continue
        if want_dev and key[1] != want_dev and str(peer.get("parent_host_device_id") or "") != want_dev:
            continue
        affected_keys.append(key)
        affected_ws[key] = peer.get("ws")
        _PEERS.pop(key, None)

    affected_key_set = set(affected_keys)
    # Remove pending PINs / tickets owned by affected user/device
    for store in (_PAIR_PINS, _GUEST_PINS, _GUEST_TICKETS):
        for token_hash, entry in list(store.items()):
            owner_match = str(entry.get("owner_username") or "").strip().lower() == want_user
            client_match = str(entry.get("client_username") or "").strip().lower() == want_user
            if owner_match and (not want_dev or entry.get("host_device_id") == want_dev):
                store.pop(token_hash, None)
            elif client_match and (not want_dev or entry.get("client_device_id") == want_dev):
                store.pop(token_hash, None)

    revoked_sessions = 0
    for sid, sess in list(_SESSIONS.items()):
        h_key = (int(sess["host_user_id"]), str(sess["host_device_id"]))
        c_key = (int(sess["client_user_id"]), str(sess["client_device_id"]))
        h_match = (h_key in affected_key_set) or (
            str(sess.get("host_username") or "").strip().lower() == want_user
            and (not want_dev or h_key[1] == want_dev)
        )
        c_match = (c_key in affected_key_set) or (
            str(sess.get("client_username") or "").strip().lower() == want_user
            and (not want_dev or c_key[1] == want_dev)
        )
        if not (h_match or c_match):
            continue
        _SESSIONS.pop(sid, None)
        revoked_sessions += 1
        revoke_msg = {"type": "session_revoked", "reason": reason, "session_id": sid}
        if not h_match:
            host_peer = _PEERS.get(h_key)
            if host_peer:
                _schedule_ws_send(host_peer.get("ws"), revoke_msg)
        if not c_match:
            client_peer = _PEERS.get(c_key)
            if client_peer:
                _schedule_ws_send(client_peer.get("ws"), revoke_msg)

    for key, ws in affected_ws.items():
        _schedule_ws_send_and_close(
            ws,
            payload={"type": "session_revoked", "reason": reason, "session_id": None},
            code=4001,
        )

    return len(affected_keys) + (revoked_sessions if not affected_keys else 0)


def _kick_sessions_for_pair(
    owner_user_id: int,
    host_device_id: str,
    client_device_id: str,
    reason: str = "trusted_peer_revoked",
) -> int:
    kicked = 0
    for sid, sess in list(_SESSIONS.items()):
        if (
            int(sess["host_user_id"]) == int(owner_user_id)
            and str(sess["host_device_id"]) == str(host_device_id)
            and int(sess["client_user_id"]) == int(owner_user_id)
            and str(sess["client_device_id"]) == str(client_device_id)
        ):
            _SESSIONS.pop(sid, None)
            kicked += 1
            msg = {"type": "session_revoked", "reason": reason, "session_id": sid}
            host_peer = _PEERS.get((int(sess["host_user_id"]), str(sess["host_device_id"])))
            client_peer = _PEERS.get((int(sess["client_user_id"]), str(sess["client_device_id"])))
            if host_peer:
                _schedule_ws_send(host_peer.get("ws"), msg)
            if client_peer:
                _schedule_ws_send(client_peer.get("ws"), msg)
    return kicked


def _strip_device_suffix(raw: str) -> str:
    val = str(raw or "").strip()
    for suf in ("_screen-viewer", "_hub"):
        if val.endswith(suf):
            val = val[: -len(suf)]
    idx = val.find("_s_")
    if idx > 0:
        val = val[:idx]
    return val


def _list_targets_for_user(
    owner_user_id: int,
    client_device_id: str = "",
    db_path: Optional[str] = None,
) -> List[Dict[str, Any]]:
    targets: List[Dict[str, Any]] = []
    client_base = _strip_device_suffix(client_device_id) if client_device_id else ""
    for (uid, dev_id), peer in list(_PEERS.items()):
        if uid != int(owner_user_id):
            continue
        role = str(peer.get("role") or "client")
        if role not in ("host", "both"):
            continue
        if not peer.get("host_ready", True):
            continue
        # Secondary virtual app streams belong to a parent host and must not appear as duplicate phones.
        if str(peer.get("display_mode") or "main").lower() == "virtual" or str(peer.get("parent_host_device_id") or "").strip():
            continue
        # Hide self device when host is active on the requesting client.
        if client_base and _strip_device_suffix(dev_id) == client_base:
            continue
        settings = _get_host_settings_row(uid, dev_id, db_path=db_path)
        if not settings["enabled"]:
            continue
        trusted = False
        if client_device_id:
            trusted = _get_trusted_peer_record(uid, dev_id, client_device_id, db_path=db_path) is not None
        targets.append(
            {
                "device_id": dev_id,
                "device_name": str(peer.get("device_name") or dev_id),
                "platform": str(peer.get("platform") or "windows"),
                "target_kind": str(peer.get("target_kind") or ("android_host" if peer.get("platform") == "android" else "pc_host")),
                "online": True,
                "trusted": trusted,
                "require_pin_every_session": settings["require_pin_every_session"],
                "allow_guest_pin": settings["allow_guest_pin"],
                "default_guest_mode": settings["default_guest_mode"],
                "connected_at": int(peer.get("connected_at") or 0),
                "pubkey_b64": str(peer.get("pubkey_b64") or ""),
                "turbo_mode": bool(peer.get("turbo_mode", False)),
            }
        )
    targets.sort(key=lambda x: x["device_name"].lower())
    return targets


def build_ice_config(user_id: int) -> Dict[str, Any]:
    """Build WebRTC ICE config: STUN defaults + optional coturn HMAC-SHA1 or static external TURN."""
    raw_stun = os.getenv(
        "MYSERVER_SCREEN_STUN_URLS",
        "stun:stun.l.google.com:19302,stun:stun.cloudflare.com:3478",
    )
    stun_urls = [u.strip() for u in raw_stun.split(",") if u.strip()]
    ice_servers: List[Dict[str, Any]] = []
    if stun_urls:
        ice_servers.append({"urls": stun_urls})

    raw_turn = os.getenv("MYSERVER_SCREEN_TURN_URLS", "").strip()
    turn_urls = [u.strip() for u in raw_turn.split(",") if u.strip()]
    turn_configured = False

    if turn_urls:
        turn_secret = os.getenv("MYSERVER_SCREEN_TURN_SECRET", "").strip()
        turn_user = os.getenv("MYSERVER_SCREEN_TURN_USERNAME", "").strip()
        turn_pass = os.getenv("MYSERVER_SCREEN_TURN_PASSWORD", "").strip()
        if turn_secret:
            ttl_raw = os.getenv("MYSERVER_SCREEN_TURN_TTL_SEC", "3600").strip()
            try:
                ttl_sec = max(60, min(86400, int(ttl_raw)))
            except ValueError:
                ttl_sec = 3600
            expiry = int(_now_ts()) + ttl_sec
            username = f"{expiry}:u{int(user_id)}"
            digest = hmac.new(
                turn_secret.encode("utf-8"),
                username.encode("utf-8"),
                hashlib.sha1,
            ).digest()
            credential = base64.b64encode(digest).decode("ascii")
            ice_servers.append(
                {
                    "urls": turn_urls,
                    "username": username,
                    "credential": credential,
                }
            )
            turn_configured = True
        elif turn_user and turn_pass:
            ice_servers.append(
                {
                    "urls": turn_urls,
                    "username": turn_user,
                    "credential": turn_pass,
                }
            )
            turn_configured = True

    return {
        "ice_servers": ice_servers,
        "turn_configured": turn_configured,
        "route_tiers": ["lan", "p2p", "relay"] if turn_configured else ["lan", "p2p"],
    }


def _authenticate_ws(ws: Any, token_query: str = "") -> Optional[Dict[str, Any]]:
    tok = str(token_query or "").strip()
    if not tok:
        headers = getattr(ws, "headers", {}) or {}
        auth_hdr = str(headers.get("authorization") or "").strip()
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


def _verify_and_consume_pin(store: Dict[str, Dict[str, Any]], raw_pin: str, predicate) -> Optional[Dict[str, Any]]:
    _prune_expired_pins()
    norm = _validate_pin(raw_pin)
    if not norm:
        return None
    digest = _hash_secret(norm)
    for key in list(store.keys()):
        if not hmac.compare_digest(key, digest):
            continue
        entry = store.get(key)
        if not entry:
            continue
        if predicate(entry):
            return store.pop(key, None)
    return None


def _build_session_dict(
    *,
    session_id: str,
    host_user_id: int,
    host_username: str,
    host_device_id: str,
    host_device_name: str,
    client_user_id: int,
    client_username: str,
    client_device_id: str,
    client_device_name: str,
    mode: str,
    cross_account: bool,
    state: str,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    ts = now if now is not None else _now_ts()
    return {
        "session_id": session_id,
        "host_user_id": int(host_user_id),
        "host_username": str(host_username).strip().lower(),
        "host_device_id": str(host_device_id),
        "host_device_name": str(host_device_name),
        "client_user_id": int(client_user_id),
        "client_username": str(client_username).strip().lower(),
        "client_device_id": str(client_device_id),
        "client_device_name": str(client_device_name),
        "mode": mode if mode in _ALLOWED_MODES else "view_only",
        "cross_account": bool(cross_account),
        "state": state,
        "created_at": ts,
        "confirm_deadline": ts + HOST_CONFIRM_TIMEOUT_SEC if state == "host_confirm" else 0.0,
    }


# ==============================================================================
# REST Endpoints
# ==============================================================================

@router.get("/ice-config")
def get_ice_config(
    response: Response = None,
    current_user: Dict[str, Any] = Depends(get_control_plane_user),
):
    uid, _ = _caller_identity(current_user)
    if response is not None and hasattr(response, "headers"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    return build_ice_config(uid)


@router.get("/targets")
def get_screen_stream_targets(
    client_device_id: str = Query(default=""),
    response: Response = None,
    current_user: Dict[str, Any] = Depends(get_control_plane_user),
):
    """Return online Screen Stream hosts owned ONLY by the authenticated account."""
    uid, _ = _caller_identity(current_user)
    if response is not None and hasattr(response, "headers"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    targets = _list_targets_for_user(uid, client_device_id=_clean_device_id(client_device_id))
    return {"targets": targets}


@router.get("/host-settings")
def get_host_settings(
    host_device_id: str = Query(...),
    current_user: Dict[str, Any] = Depends(get_control_plane_user),
):
    uid, _ = _caller_identity(current_user)
    dev_id = _clean_device_id(host_device_id)
    if not dev_id:
        raise HTTPException(status_code=400, detail="host_device_id wajib diisi.")
    return {"settings": _get_host_settings_row(uid, dev_id)}


@router.put("/host-settings")
def update_host_settings(
    body: Dict[str, Any] = Body(...),
    current_user: Dict[str, Any] = Depends(get_control_plane_user),
):
    uid, _ = _caller_identity(current_user)
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Body tidak valid.")
    dev_id = _clean_device_id(body.get("host_device_id"))
    if not dev_id:
        raise HTTPException(status_code=400, detail="host_device_id wajib diisi.")

    cur = _get_host_settings_row(uid, dev_id)
    enabled = bool(body.get("enabled", cur["enabled"]))
    require_pin = bool(body.get("require_pin_every_session", cur["require_pin_every_session"]))
    allow_guest = bool(body.get("allow_guest_pin", cur["allow_guest_pin"]))
    default_mode = str(body.get("default_guest_mode", cur["default_guest_mode"]) or "view_only").strip().lower()
    if default_mode not in _ALLOWED_MODES:
        raise HTTPException(status_code=400, detail="default_guest_mode harus 'view_only' atau 'control'.")

    now_int = int(_now_ts())
    with _db_conn() as conn:
        init_screen_stream_tables()
        conn.execute(
            """
            INSERT INTO screen_host_settings (
                owner_user_id, host_device_id, enabled, require_pin_every_session,
                allow_guest_pin, default_guest_mode, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(owner_user_id, host_device_id) DO UPDATE SET
                enabled = excluded.enabled,
                require_pin_every_session = excluded.require_pin_every_session,
                allow_guest_pin = excluded.allow_guest_pin,
                default_guest_mode = excluded.default_guest_mode,
                updated_at = excluded.updated_at
            """,
            (uid, dev_id, int(enabled), int(require_pin), int(allow_guest), default_mode, now_int),
        )

    return {"settings": _get_host_settings_row(uid, dev_id)}


@router.post("/pair-pin")
def create_pair_pin(
    body: Dict[str, Any] = Body(...),
    current_user: Dict[str, Any] = Depends(get_control_plane_user),
):
    """Host creates a single-use same-account pairing PIN (TTL 180s, stored as SHA-256 hash only)."""
    uid, uname = _caller_identity(current_user)
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Body tidak valid.")
    host_dev_id = _clean_device_id(body.get("host_device_id"))
    if not host_dev_id:
        raise HTTPException(status_code=400, detail="host_device_id wajib diisi.")
    host_pubkey = str(body.get("host_pubkey_b64") or "").strip()[:512]
    try:
        pin_len = int(body.get("length", 6))
    except (TypeError, ValueError):
        pin_len = 6
    try:
        ttl_sec = int(body.get("ttl_sec", DEFAULT_PIN_TTL_SEC))
    except (TypeError, ValueError):
        ttl_sec = DEFAULT_PIN_TTL_SEC
    ttl_sec = max(30, min(MAX_PIN_TTL_SEC, ttl_sec))

    _prune_expired_pins()
    pin = _generate_pin(pin_len)
    pin_hash = _hash_secret(pin)
    now = _now_ts()
    expires_at = now + ttl_sec

    _PAIR_PINS[pin_hash] = {
        "owner_user_id": uid,
        "owner_username": uname,
        "host_device_id": host_dev_id,
        "host_pubkey_b64": host_pubkey,
        "created_at": now,
        "expires_at": expires_at,
    }
    return {
        "pin_code": pin,
        "host_device_id": host_dev_id,
        "ttl_sec": ttl_sec,
        "expires_at": int(expires_at),
    }


@router.post("/pair-complete")
def complete_pair_pin(
    body: Dict[str, Any] = Body(...),
    current_user: Dict[str, Any] = Depends(get_control_plane_user),
):
    """Same-account client redeems pairing PIN once and registers its Ed25519/X25519 pubkey."""
    uid, _ = _caller_identity(current_user)
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Body tidak valid.")

    host_dev_id = _clean_device_id(body.get("host_device_id"))
    client_dev_id = _clean_device_id(body.get("client_device_id"))
    client_name = _clean_device_name(body.get("client_name"), fallback=client_dev_id or "Client")
    client_pubkey = str(body.get("client_pubkey_b64") or "").strip()[:512]
    raw_pin = body.get("pin_code")

    if not client_dev_id or not client_pubkey:
        raise HTTPException(status_code=400, detail="client_device_id dan client_pubkey_b64 wajib diisi.")

    if host_dev_id:
        entry = _verify_and_consume_pin(
            _PAIR_PINS,
            raw_pin,
            lambda e: int(e["owner_user_id"]) == uid and str(e["host_device_id"]) == host_dev_id,
        )
    else:
        entry = _verify_and_consume_pin(
            _PAIR_PINS,
            raw_pin,
            lambda e: int(e["owner_user_id"]) == uid,
        )
        if entry:
            host_dev_id = str(entry["host_device_id"])

    if not entry:
        raise HTTPException(status_code=403, detail="PIN pairing tidak valid atau sudah kedaluwarsa.")
    if host_dev_id == client_dev_id:
        raise HTTPException(status_code=409, detail="Perangkat tidak dapat dipasangkan ke dirinya sendiri.")

    now_int = int(_now_ts())
    host_pubkey = str(entry.get("host_pubkey_b64") or "")
    if not host_pubkey:
        peer = _PEERS.get((uid, host_dev_id))
        if peer:
            host_pubkey = str(peer.get("pubkey_b64") or "")

    with _db_conn() as conn:
        init_screen_stream_tables()
        conn.execute(
            """
            INSERT INTO screen_trusted_peers (
                owner_user_id, host_device_id, client_device_id, client_name,
                client_pubkey_b64, host_pubkey_b64, created_at, last_used_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(owner_user_id, host_device_id, client_device_id) DO UPDATE SET
                client_name = excluded.client_name,
                client_pubkey_b64 = excluded.client_pubkey_b64,
                host_pubkey_b64 = excluded.host_pubkey_b64,
                last_used_at = excluded.last_used_at
            """,
            (uid, host_dev_id, client_dev_id, client_name, client_pubkey, host_pubkey, now_int, now_int),
        )
        row = conn.execute(
            """
            SELECT id FROM screen_trusted_peers
            WHERE owner_user_id = ? AND host_device_id = ? AND client_device_id = ?
            """,
            (uid, host_dev_id, client_dev_id),
        ).fetchone()
    peer_id = int(row["id"]) if row else 0
    return {
        "peer_id": peer_id,
        "host_device_id": host_dev_id,
        "client_device_id": client_dev_id,
        "client_name": client_name,
        "host_pubkey_b64": host_pubkey,
        "client_pubkey_b64": client_pubkey,
        "paired_at": now_int,
    }


@router.get("/trusted-peers")
def list_trusted_peers(
    host_device_id: str = Query(default=""),
    current_user: Dict[str, Any] = Depends(get_control_plane_user),
):
    uid, _ = _caller_identity(current_user)
    host_filter = _clean_device_id(host_device_id)
    with _db_conn() as conn:
        init_screen_stream_tables()
        if host_filter:
            rows = conn.execute(
                """
                SELECT id, host_device_id, client_device_id, client_name,
                       client_pubkey_b64, host_pubkey_b64, created_at, last_used_at
                FROM screen_trusted_peers
                WHERE owner_user_id = ? AND host_device_id = ?
                ORDER BY last_used_at DESC
                """,
                (uid, host_filter),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT id, host_device_id, client_device_id, client_name,
                       client_pubkey_b64, host_pubkey_b64, created_at, last_used_at
                FROM screen_trusted_peers
                WHERE owner_user_id = ?
                ORDER BY last_used_at DESC
                """,
                (uid,),
            ).fetchall()
    return {
        "trusted_peers": [
            {
                "id": int(r["id"]),
                "host_device_id": str(r["host_device_id"]),
                "client_device_id": str(r["client_device_id"]),
                "client_name": str(r["client_name"] or ""),
                "client_pubkey_b64": str(r["client_pubkey_b64"] or ""),
                "host_pubkey_b64": str(r["host_pubkey_b64"] or ""),
                "created_at": int(r["created_at"] or 0),
                "last_used_at": int(r["last_used_at"] or 0),
            }
            for r in rows
        ]
    }


@router.delete("/trusted-peers/{peer_id}")
def revoke_trusted_peer(
    peer_id: int,
    current_user: Dict[str, Any] = Depends(get_control_plane_user),
):
    uid, _ = _caller_identity(current_user)
    with _db_conn() as conn:
        init_screen_stream_tables()
        row = conn.execute(
            """
            SELECT id, host_device_id, client_device_id
            FROM screen_trusted_peers
            WHERE id = ? AND owner_user_id = ?
            """,
            (int(peer_id), uid),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Trusted peer tidak ditemukan.")
        host_dev_id = str(row["host_device_id"])
        client_dev_id = str(row["client_device_id"])
        conn.execute("DELETE FROM screen_trusted_peers WHERE id = ? AND owner_user_id = ?", (int(peer_id), uid))

    kicked = _kick_sessions_for_pair(uid, host_dev_id, client_dev_id, reason="trusted_peer_revoked")
    return {"status": "ok", "deleted": 1, "kicked_sessions": kicked}


@router.post("/guest-pin")
def create_guest_pin(
    body: Dict[str, Any] = Body(...),
    current_user: Dict[str, Any] = Depends(get_control_plane_user),
):
    """Host creates a single-use cross-account PIN (6-8 chars, max 180s TTL, SHA-256 hash only)."""
    uid, uname = _caller_identity(current_user)
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Body tidak valid.")
    host_dev_id = _clean_device_id(body.get("host_device_id"))
    if not host_dev_id:
        raise HTTPException(status_code=400, detail="host_device_id wajib diisi.")

    settings = _get_host_settings_row(uid, host_dev_id)
    if not settings["enabled"]:
        raise HTTPException(status_code=403, detail="Screen Stream dinonaktifkan pada host ini.")
    if not settings["allow_guest_pin"]:
        raise HTTPException(status_code=403, detail="PIN tamu cross-account dinonaktifkan pada host ini.")

    mode = str(body.get("mode") or settings["default_guest_mode"] or "view_only").strip().lower()
    if mode not in _ALLOWED_MODES:
        raise HTTPException(status_code=400, detail="mode harus 'view_only' atau 'control'.")
    try:
        pin_len = int(body.get("length", 6))
    except (TypeError, ValueError):
        pin_len = 6
    try:
        ttl_sec = int(body.get("ttl_sec", DEFAULT_PIN_TTL_SEC))
    except (TypeError, ValueError):
        ttl_sec = DEFAULT_PIN_TTL_SEC
    ttl_sec = max(30, min(MAX_PIN_TTL_SEC, ttl_sec))

    peer = _PEERS.get((uid, host_dev_id))
    host_dev_name = _clean_device_name(body.get("host_device_name") or (peer or {}).get("device_name"), fallback=host_dev_id)
    platform = str((peer or {}).get("platform") or body.get("platform") or "windows").strip().lower()
    if platform not in _ALLOWED_PLATFORMS:
        platform = "windows"
    target_kind = str((peer or {}).get("target_kind") or body.get("target_kind") or ("android_host" if platform == "android" else "pc_host")).strip().lower()
    if target_kind not in _ALLOWED_TARGET_KINDS:
        target_kind = "pc_host"

    _prune_expired_pins()
    pin = _generate_pin(pin_len)
    pin_hash = _hash_secret(pin)
    now = _now_ts()
    expires_at = now + ttl_sec

    _GUEST_PINS[pin_hash] = {
        "owner_user_id": uid,
        "owner_username": uname,
        "host_device_id": host_dev_id,
        "host_device_name": host_dev_name,
        "platform": platform,
        "target_kind": target_kind,
        "mode": mode,
        "created_at": now,
        "expires_at": expires_at,
    }
    return {
        "pin_code": pin,
        "host_device_id": host_dev_id,
        "mode": mode,
        "ttl_sec": ttl_sec,
        "expires_at": int(expires_at),
    }


@router.post("/guest-pin/resolve")
def resolve_guest_pin(
    body: Dict[str, Any] = Body(...),
    request: Request = None,
    current_user: Dict[str, Any] = Depends(get_control_plane_user),
):
    """
    Zero-enumeration cross-account PIN lookup.
    Rate-limited at 5 failures / 300s per (user_id, ip).
    Returns session ticket & basic Host metadata ONLY when a valid single-use PIN matches,
    and pushes `host_confirm_request` to the Host before any SDP/ICE relay is permitted.
    """
    uid, uname = _caller_identity(current_user)
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Body tidak valid.")

    client_ip = _extract_client_ip(request)
    if _is_guest_pin_rate_limited(uid, client_ip):
        raise HTTPException(status_code=429, detail="Terlalu banyak percobaan PIN gagal. Coba lagi nanti.")

    raw_pin = body.get("pin_code")
    client_dev_id = _clean_device_id(body.get("client_device_id"))
    client_name = _clean_device_name(body.get("client_name"), fallback=client_dev_id or "Guest")
    if not client_dev_id:
        raise HTTPException(status_code=400, detail="client_device_id wajib diisi.")

    _prune_expired_pins()
    norm = _validate_pin(raw_pin)
    matched_hash: Optional[str] = None
    matched_entry: Optional[Dict[str, Any]] = None
    if norm:
        digest = _hash_secret(norm)
        for key in list(_GUEST_PINS.keys()):
            if hmac.compare_digest(key, digest):
                matched_hash = key
                matched_entry = _GUEST_PINS.get(key)
                break

    if not matched_entry or not matched_hash:
        _record_guest_pin_failure(uid, client_ip)
        raise HTTPException(status_code=403, detail="PIN tidak valid atau sudah kedaluwarsa.")

    host_uid = int(matched_entry["owner_user_id"])
    host_uname = str(matched_entry["owner_username"])
    host_dev_id = str(matched_entry["host_device_id"])

    # Check self-mirror loop before consuming the PIN? Check and refuse cleanly.
    loop_err = check_self_mirror_loop(host_uid, host_dev_id, uid, client_dev_id)
    if loop_err:
        raise HTTPException(status_code=409, detail=loop_err)

    # Single-use consumption
    _GUEST_PINS.pop(matched_hash, None)

    session_id = uuid.uuid4().hex
    guest_ticket = secrets.token_urlsafe(24)
    ticket_hash = _hash_secret(guest_ticket)
    now = _now_ts()

    sess = _build_session_dict(
        session_id=session_id,
        host_user_id=host_uid,
        host_username=host_uname,
        host_device_id=host_dev_id,
        host_device_name=str(matched_entry.get("host_device_name") or host_dev_id),
        client_user_id=uid,
        client_username=uname,
        client_device_id=client_dev_id,
        client_device_name=client_name,
        mode=str(matched_entry.get("mode") or "view_only"),
        cross_account=True,
        state="host_confirm",
        now=now,
    )
    _SESSIONS[session_id] = sess

    _GUEST_TICKETS[ticket_hash] = {
        "session_id": session_id,
        "owner_user_id": host_uid,
        "owner_username": host_uname,
        "host_device_id": host_dev_id,
        "client_user_id": uid,
        "client_username": uname,
        "client_device_id": client_dev_id,
        "mode": sess["mode"],
        "expires_at": sess["confirm_deadline"],
    }

    host_peer = _PEERS.get((host_uid, host_dev_id))
    confirm_payload = {
        "type": "host_confirm_request",
        "session_id": session_id,
        "client_device_id": client_dev_id,
        "client_name": client_name,
        "client_username": uname,
        "mode": sess["mode"],
        "cross_account": True,
        "timeout_sec": int(HOST_CONFIRM_TIMEOUT_SEC),
        "expires_at": int(sess["confirm_deadline"]),
    }
    if host_peer:
        _schedule_ws_send(host_peer.get("ws"), confirm_payload)

    return {
        "session_id": session_id,
        "guest_ticket": guest_ticket,
        "state": "host_confirm",
        "host_device_id": host_dev_id,
        "host_online": host_peer is not None,
        "host": {
            "device_id": host_dev_id,
            "device_name": sess["host_device_name"],
            "platform": str(matched_entry.get("platform") or "windows"),
            "target_kind": str(matched_entry.get("target_kind") or "pc_host"),
        },
        "mode": sess["mode"],
        "confirm_timeout_sec": int(HOST_CONFIRM_TIMEOUT_SEC),
        "expires_at": int(sess["confirm_deadline"]),
    }


# ==============================================================================
# WebSocket Signaling Engine
# ==============================================================================

async def _handle_session_request(
    ws: Any,
    peer: Dict[str, Any],
    msg: Dict[str, Any],
) -> None:
    client_uid = int(peer["user_id"])
    client_uname = str(peer["username"])
    client_dev_id = str(peer["device_id"])
    client_name = _clean_device_name(msg.get("client_name") or peer.get("device_name"), fallback=client_dev_id)
    req_mode = str(msg.get("mode") or "view_only").strip().lower()
    if req_mode not in _ALLOWED_MODES:
        req_mode = "view_only"

    # Case A: Attach existing cross-account host_confirm session via guest_ticket
    guest_ticket = str(msg.get("guest_ticket") or "").strip()
    if guest_ticket:
        _prune_expired_pins()
        _prune_expired_sessions()
        ticket_hash = _hash_secret(guest_ticket)
        ticket = None
        for key in list(_GUEST_TICKETS.keys()):
            if hmac.compare_digest(key, ticket_hash):
                ticket = _GUEST_TICKETS.get(key)
                break
        if not ticket:
            await _send_ws_json(ws, {"type": "error", "code": "invalid_guest_ticket", "message": "Tiket sesi tamu tidak valid atau kedaluwarsa."})
            return
        if int(ticket["client_user_id"]) != client_uid or str(ticket["client_device_id"]) != client_dev_id:
            await _send_ws_json(ws, {"type": "error", "code": "forbidden", "message": "Tiket sesi tidak cocok dengan perangkat ini."})
            return
        sid = str(ticket["session_id"])
        sess = _SESSIONS.get(sid)
        if not sess:
            await _send_ws_json(ws, {"type": "error", "code": "session_expired", "message": "Sesi konfirmasi host sudah berakhir.", "session_id": sid})
            return
        host_peer = _PEERS.get((int(sess["host_user_id"]), str(sess["host_device_id"])))
        await _send_ws_json(
            ws,
            {
                "type": "session_pending",
                "session_id": sid,
                "state": sess["state"],
                "mode": sess["mode"],
                "host_online": host_peer is not None,
            },
        )
        if host_peer and sess["state"] == "host_confirm":
            await _send_ws_json(
                host_peer.get("ws"),
                {
                    "type": "host_confirm_request",
                    "session_id": sid,
                    "client_device_id": client_dev_id,
                    "client_name": sess["client_device_name"],
                    "client_username": sess["client_username"],
                    "mode": sess["mode"],
                    "cross_account": True,
                    "timeout_sec": max(1, int(float(sess["confirm_deadline"]) - _now_ts())),
                    "expires_at": int(sess["confirm_deadline"]),
                },
            )
        return

    # Case B: Same-account direct session request
    host_dev_id = _clean_device_id(msg.get("host_device_id"))
    if not host_dev_id:
        await _send_ws_json(ws, {"type": "error", "code": "invalid_request", "message": "host_device_id wajib diisi."})
        return

    host_peer = _PEERS.get((client_uid, host_dev_id))
    if not host_peer:
        await _send_ws_json(ws, {"type": "error", "code": "host_offline", "message": "Host tujuan sedang offline."})
        return

    loop_err = check_self_mirror_loop(client_uid, host_dev_id, client_uid, client_dev_id)
    if loop_err:
        await _send_ws_json(
            ws,
            {"type": "error", "code": loop_err, "message": "Self-mirror loop tidak diizinkan."},
        )
        return

    settings = _get_host_settings_row(client_uid, host_dev_id)
    if not settings["enabled"]:
        await _send_ws_json(ws, {"type": "error", "code": "host_disabled", "message": "Screen Stream dinonaktifkan pada host ini."})
        return

    trusted_rec = _get_trusted_peer_record(client_uid, host_dev_id, client_dev_id)
    raw_pin = msg.get("pin_code")
    pin_verified = False
    if raw_pin:
        entry = _verify_and_consume_pin(
            _PAIR_PINS,
            raw_pin,
            lambda e: int(e["owner_user_id"]) == client_uid and str(e["host_device_id"]) == host_dev_id,
        )
        if not entry:
            await _send_ws_json(ws, {"type": "error", "code": "invalid_pin", "message": "PIN tidak valid atau sudah kedaluwarsa."})
            return
        pin_verified = True

    if settings["require_pin_every_session"] and not pin_verified:
        await _send_ws_json(ws, {"type": "error", "code": "pin_required", "message": "Host ini mewajibkan PIN untuk setiap sesi."})
        return

    if trusted_rec:
        _touch_trusted_peer(trusted_rec["id"])

    sid = str(msg.get("session_id") or "").strip()[:64] or uuid.uuid4().hex
    if sid in _SESSIONS:
        sid = uuid.uuid4().hex

    sess = _build_session_dict(
        session_id=sid,
        host_user_id=client_uid,
        host_username=client_uname,
        host_device_id=host_dev_id,
        host_device_name=str(host_peer.get("device_name") or host_dev_id),
        client_user_id=client_uid,
        client_username=client_uname,
        client_device_id=client_dev_id,
        client_device_name=client_name,
        mode=req_mode,
        cross_account=False,
        state="negotiating",
    )
    _SESSIONS[sid] = sess

    notify_payload = {
        "type": "session_request",
        "session_id": sid,
        "host_device_id": host_dev_id,
        "client_device_id": client_dev_id,
        "client_name": client_name,
        "mode": req_mode,
        "trusted": trusted_rec is not None,
        "state": "negotiating",
    }
    await _send_ws_json(host_peer.get("ws"), notify_payload)
    await _send_ws_json(
        ws,
        {
            "type": "session_ready",
            "session_id": sid,
            "host_device_id": host_dev_id,
            "mode": req_mode,
            "state": "negotiating",
        },
    )


async def _handle_host_decision(
    ws: Any,
    peer: Dict[str, Any],
    msg: Dict[str, Any],
) -> None:
    sid = str(msg.get("session_id") or "").strip()
    sess = _SESSIONS.get(sid)
    if not sess:
        await _send_ws_json(ws, {"type": "error", "code": "session_not_found", "message": "Sesi tidak ditemukan.", "session_id": sid or None})
        return

    if int(peer["user_id"]) != int(sess["host_user_id"]) or str(peer["device_id"]) != str(sess["host_device_id"]):
        await _send_ws_json(ws, {"type": "error", "code": "forbidden", "message": "Hanya Host yang dapat memutuskan sesi ini.", "session_id": sid})
        return

    now = _now_ts()
    if sess.get("state") == "host_confirm" and float(sess.get("confirm_deadline", 0.0)) <= now:
        _SESSIONS.pop(sid, None)
        client_peer = _PEERS.get((int(sess["client_user_id"]), str(sess["client_device_id"])))
        timeout_msg = {"type": "host_decision", "session_id": sid, "accepted": False, "reason": "confirm_timeout"}
        await _send_ws_json(ws, timeout_msg)
        if client_peer:
            await _send_ws_json(client_peer.get("ws"), timeout_msg)
        return

    accepted = bool(msg.get("accepted", False))
    reason = str(msg.get("reason") or ("accepted" if accepted else "rejected_by_host"))[:120]
    granted_mode = str(msg.get("granted_mode") or sess["mode"]).strip().lower()
    if granted_mode not in _ALLOWED_MODES:
        granted_mode = sess["mode"]

    client_peer = _PEERS.get((int(sess["client_user_id"]), str(sess["client_device_id"])))
    if not accepted:
        _SESSIONS.pop(sid, None)
        for th, te in list(_GUEST_TICKETS.items()):
            if te.get("session_id") == sid:
                _GUEST_TICKETS.pop(th, None)
        decision_msg = {"type": "host_decision", "session_id": sid, "accepted": False, "reason": reason}
        await _send_ws_json(ws, decision_msg)
        if client_peer:
            await _send_ws_json(client_peer.get("ws"), decision_msg)
        return

    # Verify loop guard hasn't been violated while pending
    sess["state"] = "negotiating"
    sess["mode"] = granted_mode
    sess["confirm_deadline"] = 0.0
    for th, te in list(_GUEST_TICKETS.items()):
        if te.get("session_id") == sid:
            _GUEST_TICKETS.pop(th, None)

    decision_msg = {
        "type": "host_decision",
        "session_id": sid,
        "accepted": True,
        "reason": reason,
        "granted_mode": granted_mode,
    }
    await _send_ws_json(ws, decision_msg)
    if client_peer:
        await _send_ws_json(client_peer.get("ws"), decision_msg)


async def _handle_relay_message(
    ws: Any,
    peer: Dict[str, Any],
    msg_type: str,
    msg: Dict[str, Any],
) -> None:
    sid = str(msg.get("session_id") or "").strip()
    if not sid:
        await _send_ws_json(ws, {"type": "error", "code": "invalid_request", "message": "session_id wajib diisi."})
        return

    _prune_expired_sessions()
    sess = _SESSIONS.get(sid)
    if not sess:
        await _send_ws_json(ws, {"type": "error", "code": "session_not_found", "message": "Sesi tidak ditemukan.", "session_id": sid})
        return

    caller_key = (int(peer["user_id"]), str(peer["device_id"]))
    host_key = (int(sess["host_user_id"]), str(sess["host_device_id"]))
    client_key = (int(sess["client_user_id"]), str(sess["client_device_id"]))
    if caller_key == host_key:
        target_key = client_key
    elif caller_key == client_key:
        target_key = host_key
    else:
        await _send_ws_json(ws, {"type": "error", "code": "forbidden", "message": "Bukan peserta sesi ini.", "session_id": sid})
        return

    # Strict gate: zero SDP/ICE/media signaling before Host accepts!
    if sess.get("state") not in _RELAY_ALLOWED_STATES:
        await _send_ws_json(
            ws,
            {
                "type": "error",
                "code": "host_confirm_pending",
                "message": "Menunggu konfirmasi Izinkan/Tolak dari Host.",
                "session_id": sid,
            },
        )
        return

    target_peer = _PEERS.get(target_key)
    if not target_peer:
        await _send_ws_json(ws, {"type": "error", "code": "peer_offline", "message": "Lawan sesi sedang offline.", "session_id": sid})
        return

    out: Dict[str, Any] = {"type": msg_type, "session_id": sid}
    if msg_type in ("sdp_offer", "sdp_answer"):
        sdp = str(msg.get("sdp") or "")
        if not sdp or len(sdp) > MAX_SIGNALING_MSG_BYTES:
            await _send_ws_json(ws, {"type": "error", "code": "invalid_sdp", "message": "Payload SDP tidak valid.", "session_id": sid})
            return
        out["sdp"] = sdp
        if msg_type == "sdp_answer":
            sess["state"] = "streaming"
    elif msg_type == "ice_candidate":
        cand = str(msg.get("candidate") or "")
        if len(cand) > 4096:
            return
        out["candidate"] = cand
        if msg.get("sdp_mid") is not None:
            out["sdp_mid"] = str(msg["sdp_mid"])[:64]
        if msg.get("sdp_mline_index") is not None:
            try:
                out["sdp_mline_index"] = int(msg["sdp_mline_index"])
            except (TypeError, ValueError):
                pass
    elif msg_type == "ice_restart":
        out["reason"] = str(msg.get("reason") or "network_change")[:120]
    elif msg_type == "monitor_list":
        monitors = msg.get("monitors")
        out["monitors"] = monitors[:16] if isinstance(monitors, list) else []
    elif msg_type == "monitor_select":
        out["monitor_id"] = str(msg.get("monitor_id") or "")[:64]
    elif msg_type == "quality_select":
        preset = str(msg.get("preset") or "auto").strip().lower()
        out["preset"] = preset if preset in ("auto", "720p60", "1080p60", "1440p60") else "auto"
    elif msg_type == "privacy_pause":
        out["paused"] = bool(msg.get("paused", False))
    elif msg_type == "display_power":
        out["on"] = bool(msg.get("on", True))
    elif msg_type == "audio_focus":
        out["focused"] = bool(msg.get("focused", True))
        if "muted" in msg:
            out["muted"] = bool(msg.get("muted", False))
        out["stream_id"] = str(msg.get("stream_id") or "")[:64]
    elif msg_type == "display_resize":
        host_peer = _PEERS.get(host_key)
        if str((host_peer or {}).get("display_mode") or "main").lower() != "virtual":
            await _send_ws_json(
                ws,
                {
                    "type": "error",
                    "code": "display_resize_virtual_only",
                    "message": "Dynamic resize hanya tersedia untuk sesi virtual display.",
                    "session_id": sid,
                },
            )
            return
        try:
            raw_w = int(msg.get("width"))
            raw_h = int(msg.get("height"))
        except (TypeError, ValueError):
            await _send_ws_json(
                ws,
                {
                    "type": "error",
                    "code": "invalid_dimensions",
                    "message": "Ukuran width/height display_resize tidak valid.",
                    "session_id": sid,
                },
            )
            return
        if raw_w <= 0 or raw_h <= 0:
            await _send_ws_json(
                ws,
                {
                    "type": "error",
                    "code": "invalid_dimensions",
                    "message": "Ukuran width/height display_resize harus positif.",
                    "session_id": sid,
                },
            )
            return
        out["width"] = max(320, min(1920, raw_w)) & ~1
        out["height"] = max(320, min(1920, raw_h)) & ~1

    await _send_ws_json(target_peer.get("ws"), out)


async def _handle_session_kick(
    ws: Any,
    peer: Dict[str, Any],
    msg: Dict[str, Any],
) -> None:
    sid = str(msg.get("session_id") or "").strip()
    sess = _SESSIONS.get(sid)
    if not sess:
        return
    caller_key = (int(peer["user_id"]), str(peer["device_id"]))
    host_key = (int(sess["host_user_id"]), str(sess["host_device_id"]))
    client_key = (int(sess["client_user_id"]), str(sess["client_device_id"]))
    if caller_key not in (host_key, client_key):
        await _send_ws_json(ws, {"type": "error", "code": "forbidden", "message": "Bukan peserta sesi ini.", "session_id": sid})
        return
    _SESSIONS.pop(sid, None)
    reason = str(msg.get("reason") or "kicked")[:120]
    kick_msg = {"type": "session_kick", "session_id": sid, "reason": reason}
    target_key = client_key if caller_key == host_key else host_key
    target_peer = _PEERS.get(target_key)
    await _send_ws_json(ws, kick_msg)
    if target_peer:
        await _send_ws_json(target_peer.get("ws"), kick_msg)


async def _broadcast_devices_update(owner_user_id: int) -> None:
    """Push fresh same-account host target list to every online socket of this account."""
    uid = int(owner_user_id)
    for (p_uid, p_dev_id), p_entry in list(_PEERS.items()):
        if p_uid != uid:
            continue
        p_ws = p_entry.get("ws")
        if p_ws is None:
            continue
        await _send_ws_json(
            p_ws,
            {
                "type": "devices_update",
                "targets": _list_targets_for_user(uid, client_device_id=p_dev_id),
            },
        )


async def _handle_virtual_display_signal(
    ws: Any,
    peer: Dict[str, Any],
    msg_type: str,
    msg: Dict[str, Any],
) -> None:
    uid = int(peer["user_id"])
    caller_dev_id = str(peer["device_id"])
    to_host = msg_type in (
        "virtual_display_request",
        "virtual_display_close",
        "app_catalog_request",
    )
    target_dev_id = _clean_device_id(
        msg.get("target_device_id")
        or (msg.get("host_device_id") if to_host else msg.get("client_device_id"))
    )
    if not target_dev_id:
        await _send_ws_json(ws, {"type": "error", "code": "invalid_request", "message": "target_device_id wajib diisi."})
        return
    target_peer = _PEERS.get((uid, target_dev_id))
    if not target_peer:
        await _send_ws_json(ws, {"type": "error", "code": "peer_offline", "message": "Perangkat tujuan sedang offline."})
        return

    if msg_type == "virtual_display_request":
        if str(target_peer.get("platform") or "").lower() == "android" and not bool(target_peer.get("turbo_mode", False)):
            await _send_ws_json(
                ws,
                {
                    "type": "virtual_display_error",
                    "from_device_id": target_dev_id,
                    "stream_id": str(msg.get("stream_id") or "")[:64],
                    "app_package": str(msg.get("app_package") or "")[:160],
                    "error": "turbo_required",
                    "reason": "Multi-window virtual display requires Mode Turbo (Shizuku or Root).",
                },
            )
            return

    out: Dict[str, Any] = {
        "type": msg_type,
        "from_device_id": caller_dev_id,
    }
    for key in (
        "stream_id",
        "app_package",
        "app_label",
        "host_device_id",
        "parent_host_device_id",
        "client_device_id",
        "request_id",
        "ime_policy",
        "reason",
        "error",
    ):
        if key in msg and msg.get(key) is not None:
            out[key] = str(msg.get(key))[:160]
    for bool_key in (
        "force_stop",
        "audio_enabled",
        "system_decorations",
        "desktop_mode",
        "include_icons",
        "force_refresh",
        "icons_only",
        "done",
    ):
        if bool_key in msg:
            out[bool_key] = bool(msg.get(bool_key))
    for num_key, lo, hi in (
        ("width", 320, 1920),
        ("height", 320, 1920),
        ("dpi", 120, 640),
        ("offset", 0, 2000),
        ("limit", 1, 200),
        ("total", 0, 2000),
    ):
        if num_key in msg and msg.get(num_key) is not None:
            try:
                out[num_key] = max(lo, min(hi, int(msg.get(num_key))))
            except (TypeError, ValueError):
                pass
    if msg_type == "app_catalog_request" and isinstance(msg.get("packages"), list):
        safe_pkgs = [
            str(p).strip()[:160]
            for p in msg.get("packages", [])[:36]
            if str(p).strip()
        ]
        if safe_pkgs:
            out["packages"] = safe_pkgs
    if msg_type == "app_catalog_response" and isinstance(msg.get("apps"), list):
        safe_apps: List[Dict[str, Any]] = []
        for raw_app in msg.get("apps", [])[:250]:
            if not isinstance(raw_app, dict):
                continue
            pkg = str(raw_app.get("packageName") or "").strip()[:160]
            lbl = str(raw_app.get("label") or "").strip()[:80]
            if not pkg:
                continue
            entry: Dict[str, Any] = {"packageName": pkg, "label": lbl or pkg}
            icon = raw_app.get("iconBase64")
            if isinstance(icon, str) and 1 <= len(icon) <= 8000:
                entry["iconBase64"] = icon
            safe_apps.append(entry)
        out["apps"] = safe_apps

    if len(json.dumps(out).encode("utf-8")) > MAX_SIGNALING_MSG_BYTES:
        await _send_ws_json(ws, {"type": "error", "code": "payload_too_large", "message": "Payload virtual display terlalu besar."})
        return
    await _send_ws_json(target_peer.get("ws"), out)


async def _cleanup_disconnected_peer(peer_key: Tuple[int, str], ws: Any) -> None:
    cur = _PEERS.get(peer_key)
    removed_host = False
    removed_parent_dev = ""
    if cur is not None and cur.get("ws") is ws:
        removed_host = bool(cur.get("host_ready"))
        removed_parent_dev = str(peer_key[1])
        _PEERS.pop(peer_key, None)
    # Cascade-cleanup virtual display streams belonging to a disconnected main host
    if removed_parent_dev:
        child_keys = [
            k for k, p in list(_PEERS.items())
            if k[0] == peer_key[0] and str(p.get("parent_host_device_id") or "") == removed_parent_dev
        ]
        for ck in child_keys:
            child_peer = _PEERS.pop(ck, None)
            if child_peer:
                _schedule_ws_send_and_close(
                    child_peer.get("ws"),
                    payload={"type": "session_revoked", "reason": "parent_host_disconnected", "session_id": None},
                    code=4001,
                )
            for sid, sess in list(_SESSIONS.items()):
                h_key = (int(sess["host_user_id"]), str(sess["host_device_id"]))
                c_key = (int(sess["client_user_id"]), str(sess["client_device_id"]))
                if ck in (h_key, c_key):
                    _SESSIONS.pop(sid, None)
                    other_key = c_key if ck == h_key else h_key
                    other_peer = _PEERS.get(other_key)
                    if other_peer:
                        await _send_ws_json(
                            other_peer.get("ws"),
                            {"type": "session_kick", "session_id": sid, "reason": "parent_host_disconnected"},
                        )
    for sid, sess in list(_SESSIONS.items()):
        host_key = (int(sess["host_user_id"]), str(sess["host_device_id"]))
        client_key = (int(sess["client_user_id"]), str(sess["client_device_id"]))
        if peer_key not in (host_key, client_key):
            continue
        _SESSIONS.pop(sid, None)
        other_key = client_key if peer_key == host_key else host_key
        other_peer = _PEERS.get(other_key)
        if other_peer:
            await _send_ws_json(
                other_peer.get("ws"),
                {"type": "session_kick", "session_id": sid, "reason": "peer_disconnected"},
            )
    if removed_host:
        await _broadcast_devices_update(peer_key[0])


@router.websocket("/ws")
async def screen_stream_ws(
    ws: WebSocket,
    token: str = Query(default=""),
    device_id: str = Query(default=""),
    device_name: str = Query(default=""),
    platform: str = Query(default="web"),
    role: str = Query(default="both"),
    target_kind: str = Query(default=""),
    display_mode: str = Query(default="main"),
    parent_host_device_id: str = Query(default=""),
    app_package: str = Query(default=""),
):
    """Unified Screen Stream WebSocket signaling endpoint (JWT protected)."""
    user_rec = _authenticate_ws(ws, token_query=token)
    if not user_rec:
        await ws.close(code=4001)
        return

    uid = int(user_rec["id"])
    uname = str(user_rec["username"]).strip().lower()
    dev_id = _clean_device_id(device_id)
    if not dev_id:
        await ws.close(code=4001)
        return

    plat = str(platform or "web").strip().lower()
    if plat not in _ALLOWED_PLATFORMS:
        plat = "web"
    eff_role = str(role or "both").strip().lower()
    if eff_role not in _ALLOWED_ROLES:
        eff_role = "both"
    eff_target_kind = str(target_kind or "").strip().lower()
    if eff_target_kind not in _ALLOWED_TARGET_KINDS:
        eff_target_kind = "android_host" if plat == "android" else "pc_host"
    dev_name = _clean_device_name(device_name, fallback=dev_id)

    peer_key = (uid, dev_id)
    prev = _PEERS.get(peer_key)
    if prev and prev.get("ws") is not ws:
        _schedule_ws_send_and_close(
            prev.get("ws"),
            payload={"type": "session_revoked", "reason": "replaced_by_new_connection", "session_id": None},
            code=4001,
        )

    await ws.accept()
    now = _now_ts()
    eff_display_mode = "virtual" if str(display_mode or "").strip().lower() == "virtual" else "main"
    eff_parent_host = _clean_device_id(parent_host_device_id) if parent_host_device_id else ""
    eff_app_pkg = str(app_package or "").strip()[:160]

    peer: Dict[str, Any] = {
        "user_id": uid,
        "username": uname,
        "device_id": dev_id,
        "device_name": dev_name,
        "platform": plat,
        "role": eff_role,
        "target_kind": eff_target_kind,
        "display_mode": eff_display_mode,
        "parent_host_device_id": eff_parent_host,
        "app_package": eff_app_pkg,
        "host_ready": eff_role in ("host", "both"),
        "pubkey_b64": "",
        "turbo_mode": False,
        "ws": ws,
        "connected_at": int(now),
        "last_seen": now,
    }
    _PEERS[peer_key] = peer
    if peer.get("host_ready"):
        await _broadcast_devices_update(uid)
    await _send_ws_json(
        ws,
        {
            "type": "welcome",
            "protocol_version": PROTOCOL_VERSION,
            "device_id": dev_id,
            "role": eff_role,
            "ping_interval_sec": WS_PING_INTERVAL_SEC,
        },
    )
    # Replay any pending cross-account host_confirm_request waiting for this Host
    _prune_expired_sessions()
    for pending_sid, pending_sess in list(_SESSIONS.items()):
        if (
            pending_sess.get("state") == "host_confirm"
            and int(pending_sess.get("host_user_id", 0)) == uid
            and str(pending_sess.get("host_device_id", "")) == dev_id
        ):
            rem = max(1, int(float(pending_sess.get("confirm_deadline", 0.0)) - _now_ts()))
            await _send_ws_json(
                ws,
                {
                    "type": "host_confirm_request",
                    "session_id": pending_sid,
                    "client_device_id": pending_sess.get("client_device_id", ""),
                    "client_name": pending_sess.get("client_device_name", "Guest"),
                    "client_username": pending_sess.get("client_username", ""),
                    "mode": pending_sess.get("mode", "view_only"),
                    "cross_account": True,
                    "timeout_sec": rem,
                    "expires_at": int(pending_sess.get("confirm_deadline", 0.0)),
                },
            )

    try:
        while True:
            try:
                raw_text = await asyncio.wait_for(ws.receive_text(), timeout=WS_PING_INTERVAL_SEC)
            except asyncio.TimeoutError:
                if (_now_ts() - float(peer["last_seen"])) > WS_DEAD_TIMEOUT_SEC:
                    await ws.close(code=4001)
                    break
                await _send_ws_json(ws, {"type": "ping", "ts": int(_now_ts())})
                continue

            if len(raw_text.encode("utf-8")) > MAX_SIGNALING_MSG_BYTES:
                await _send_ws_json(ws, {"type": "error", "code": "payload_too_large", "message": "Pesan signaling terlalu besar."})
                continue

            peer["last_seen"] = _now_ts()
            try:
                msg = json.loads(raw_text)
            except Exception:
                await _send_ws_json(ws, {"type": "error", "code": "invalid_json", "message": "Format JSON tidak valid."})
                continue
            if not isinstance(msg, dict):
                continue

            msg_type = str(msg.get("type") or "").strip().lower()
            if msg_type == "ping":
                await _send_ws_json(ws, {"type": "pong", "ts": int(_now_ts())})
            elif msg_type == "pong":
                continue
            elif msg_type == "hello":
                if "device_name" in msg:
                    peer["device_name"] = _clean_device_name(msg.get("device_name"), fallback=dev_id)
                if "host_ready" in msg:
                    peer["host_ready"] = bool(msg.get("host_ready"))
                if "turbo_mode" in msg:
                    peer["turbo_mode"] = bool(msg.get("turbo_mode"))
                if "pubkey_b64" in msg and msg.get("pubkey_b64"):
                    peer["pubkey_b64"] = str(msg.get("pubkey_b64"))[:512]
                if "target_kind" in msg:
                    tk = str(msg.get("target_kind") or "").strip().lower()
                    if tk in _ALLOWED_TARGET_KINDS:
                        peer["target_kind"] = tk
                await _broadcast_devices_update(uid)
            elif msg_type == "session_request":
                await _handle_session_request(ws, peer, msg)
            elif msg_type == "host_decision":
                await _handle_host_decision(ws, peer, msg)
            elif msg_type in (
                "sdp_offer",
                "sdp_answer",
                "ice_candidate",
                "ice_restart",
                "monitor_list",
                "monitor_select",
                "quality_select",
                "privacy_pause",
                "display_power",
                "display_resize",
                "audio_focus",
            ):
                await _handle_relay_message(ws, peer, msg_type, msg)
            elif msg_type == "session_kick":
                await _handle_session_kick(ws, peer, msg)
            elif msg_type in (
                "virtual_display_request",
                "virtual_display_ready",
                "virtual_display_error",
                "virtual_display_close",
                "virtual_display_closed",
                "app_catalog_request",
                "app_catalog_response",
            ):
                await _handle_virtual_display_signal(ws, peer, msg_type, msg)
            else:
                await _send_ws_json(
                    ws,
                    {"type": "error", "code": "unknown_message_type", "message": f"Tipe pesan tidak dikenal: {msg_type}"},
                )
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        await _cleanup_disconnected_peer(peer_key, ws)
