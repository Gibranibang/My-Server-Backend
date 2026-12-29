"""
Persistent Cross-Device Notifications Router & Service Helpers.
Provides SQLite-backed notifications, user category preferences, and SSE fan-out.
"""

import json
import logging
import time
import uuid
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from app.auth import get_control_plane_user, publish_realtime_event
from app.database import DB_PATH, get_db

logger = logging.getLogger("myserver.notifications")

router = APIRouter(prefix="/api/v1/notifications", tags=["Notifications"])

NOTIF_CATEGORIES = ("share", "transfer", "backup", "system", "storage", "security")
NOTIF_VARIANTS = ("ok", "info", "warn", "err")
DEFAULT_PREFS: Dict[str, bool] = {cat: True for cat in NOTIF_CATEGORIES}
MAX_NOTIFS_PER_USER = 80
RETENTION_INFO_SECONDS = 7 * 86400
RETENTION_ALERT_SECONDS = 30 * 86400


def _current_db_path() -> str:
    return DB_PATH


def _normalize_variant(raw: Optional[str]) -> str:
    v = str(raw or "info").strip().lower()
    if v in ("err", "error"):
        return "err"
    if v in ("warn", "warning"):
        return "warn"
    if v in ("ok", "success"):
        return "ok"
    return "info"


def _normalize_category(raw: Optional[str]) -> str:
    c = str(raw or "system").strip().lower()
    return c if c in NOTIF_CATEGORIES else "system"


def _normalize_prefs(raw: Optional[Dict[str, Any]]) -> Dict[str, bool]:
    out = dict(DEFAULT_PREFS)
    if isinstance(raw, dict):
        for cat in NOTIF_CATEGORIES:
            if cat in raw:
                out[cat] = bool(raw[cat])
    return out


def _row_to_dict(row: Any) -> Dict[str, Any]:
    action_obj = None
    raw_action = row["action_json"] or ""
    if raw_action:
        try:
            parsed = json.loads(raw_action)
            if isinstance(parsed, dict):
                action_obj = parsed
        except Exception:
            action_obj = None
    return {
        "id": str(row["id"]),
        "title": str(row["title"] or ""),
        "message": str(row["message"] or ""),
        "variant": _normalize_variant(row["variant"]),
        "category": _normalize_category(row["category"]),
        "dedupeKey": str(row["dedupe_key"] or ""),
        "action": action_obj,
        "count": int(row["occurrence_count"] or 1),
        "read": bool(row["is_read"]),
        "ts": int(row["updated_at"] or row["created_at"] or 0) * 1000,
        "createdAt": int(row["created_at"] or 0) * 1000,
        "source": "server",
    }


def get_notification_preferences(user_id: int, db_path: Optional[str] = None) -> Dict[str, bool]:
    with get_db(db_path or _current_db_path()) as conn:
        row = conn.execute(
            "SELECT prefs_json FROM notification_preferences WHERE user_id = ?",
            (int(user_id),),
        ).fetchone()
    if not row:
        return dict(DEFAULT_PREFS)
    try:
        parsed = json.loads(row["prefs_json"] or "{}")
    except Exception:
        parsed = {}
    return _normalize_prefs(parsed)


def save_notification_preferences(
    user_id: int,
    prefs: Dict[str, Any],
    db_path: Optional[str] = None,
) -> Dict[str, bool]:
    clean = _normalize_prefs(prefs)
    now_ts = int(time.time())
    with get_db(db_path or _current_db_path()) as conn:
        conn.execute(
            """
            INSERT INTO notification_preferences (user_id, prefs_json, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET prefs_json = excluded.prefs_json, updated_at = excluded.updated_at
            """,
            (int(user_id), json.dumps(clean), now_ts),
        )
    return clean


def prune_old_notifications(db_path: Optional[str] = None, user_id: Optional[int] = None) -> int:
    now_ts = int(time.time())
    info_cutoff = now_ts - RETENTION_INFO_SECONDS
    alert_cutoff = now_ts - RETENTION_ALERT_SECONDS
    deleted = 0
    with get_db(db_path or _current_db_path()) as conn:
        if user_id is not None:
            cur = conn.execute(
                """
                DELETE FROM notifications
                WHERE user_id = ? AND (
                    (variant IN ('info', 'ok') AND updated_at < ?)
                    OR (variant IN ('warn', 'err') AND updated_at < ?)
                )
                """,
                (int(user_id), info_cutoff, alert_cutoff),
            )
            deleted += int(cur.rowcount or 0)
            target_users = [int(user_id)]
        else:
            cur = conn.execute(
                """
                DELETE FROM notifications
                WHERE (variant IN ('info', 'ok') AND updated_at < ?)
                   OR (variant IN ('warn', 'err') AND updated_at < ?)
                """,
                (info_cutoff, alert_cutoff),
            )
            deleted += int(cur.rowcount or 0)
            rows = conn.execute("SELECT DISTINCT user_id FROM notifications").fetchall()
            target_users = [int(r["user_id"]) for r in rows]

        for uid in target_users:
            overflow = conn.execute(
                """
                DELETE FROM notifications
                WHERE user_id = ? AND id NOT IN (
                    SELECT id FROM notifications
                    WHERE user_id = ?
                    ORDER BY updated_at DESC
                    LIMIT ?
                )
                """,
                (uid, uid, MAX_NOTIFS_PER_USER),
            )
            deleted += int(overflow.rowcount or 0)
    return deleted


def emit_notification(
    user_id: int,
    *,
    title: str,
    message: str = "",
    variant: str = "info",
    category: str = "system",
    dedupe_key: str = "",
    action: Optional[Dict[str, Any]] = None,
    reset_read_on_dup: bool = True,
    target_username: Optional[str] = None,
    db_path: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Persist a notification for a user, deduplicate, and fan out via SSE."""
    clean_title = str(title or "").strip()[:160]
    if not clean_title:
        return None
    clean_msg = str(message or "").strip()[:500]
    norm_var = _normalize_variant(variant)
    norm_cat = _normalize_category(category)
    clean_dedupe = str(dedupe_key or "").strip()[:160]
    action_json = json.dumps(action) if isinstance(action, dict) and action else ""
    now_ts = int(time.time())
    resolved_db = db_path or _current_db_path()

    prefs = get_notification_preferences(user_id, db_path=resolved_db)
    if not prefs.get(norm_cat, True):
        return None

    saved_row = None
    username = str(target_username or "").strip()
    is_new_or_updated = True
    with get_db(resolved_db) as conn:
        if not username:
            u_row = conn.execute("SELECT username FROM users WHERE id = ?", (int(user_id),)).fetchone()
            username = str(u_row["username"] or "").strip() if u_row else ""

        existing = None
        if clean_dedupe:
            existing = conn.execute(
                """
                SELECT * FROM notifications
                WHERE user_id = ? AND dedupe_key = ?
                ORDER BY updated_at DESC
                LIMIT 1
                """,
                (int(user_id), clean_dedupe),
            ).fetchone()

        if existing is not None:
            if not reset_read_on_dup and str(existing["title"] or "") == clean_title and str(existing["message"] or "") == clean_msg and str(existing["variant"] or "") == norm_var:
                is_new_or_updated = False
                saved_row = existing
            else:
                new_count = int(existing["occurrence_count"] or 1) + 1
                new_read = 0 if reset_read_on_dup else int(existing["is_read"] or 0)
                conn.execute(
                    """
                    UPDATE notifications
                    SET title = ?, message = ?, variant = ?, category = ?,
                        action_json = ?, occurrence_count = ?, is_read = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (clean_title, clean_msg, norm_var, norm_cat, action_json, new_count, new_read, now_ts, existing["id"]),
                )
                saved_row = conn.execute("SELECT * FROM notifications WHERE id = ?", (existing["id"],)).fetchone()
        else:
            notif_id = f"ntf_{now_ts}_{uuid.uuid4().hex[:8]}"
            conn.execute(
                """
                INSERT INTO notifications
                (id, user_id, title, message, variant, category, dedupe_key, action_json, occurrence_count, is_read, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, 0, ?, ?)
                """,
                (notif_id, int(user_id), clean_title, clean_msg, norm_var, norm_cat, clean_dedupe, action_json, now_ts, now_ts),
            )
            saved_row = conn.execute("SELECT * FROM notifications WHERE id = ?", (notif_id,)).fetchone()

    if saved_row is None:
        return None
    item = _row_to_dict(saved_row)
    try:
        prune_old_notifications(db_path=resolved_db, user_id=int(user_id))
    except Exception:
        pass
    if is_new_or_updated and username:
        try:
            publish_realtime_event("notification", {"notification": item}, target_username=username)
        except Exception:
            pass
    return item


def emit_notification_to_admins(
    *,
    title: str,
    message: str = "",
    variant: str = "info",
    category: str = "system",
    dedupe_key: str = "",
    action: Optional[Dict[str, Any]] = None,
    reset_read_on_dup: bool = True,
    db_path: Optional[str] = None,
) -> int:
    resolved_db = db_path or _current_db_path()
    with get_db(resolved_db) as conn:
        rows = conn.execute(
            "SELECT id, username FROM users WHERE LOWER(role) IN ('admin', 'root')"
        ).fetchall()
    sent = 0
    for r in rows:
        try:
            res = emit_notification(
                int(r["id"]),
                title=title,
                message=message,
                variant=variant,
                category=category,
                dedupe_key=dedupe_key,
                action=action,
                reset_read_on_dup=reset_read_on_dup,
                target_username=str(r["username"] or ""),
                db_path=resolved_db,
            )
            if res is not None:
                sent += 1
        except Exception:
            pass
    return sent


class CreateNotificationRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=160)
    message: str = Field(default="", max_length=500)
    variant: str = Field(default="info", max_length=16)
    category: str = Field(default="system", max_length=24)
    dedupe_key: str = Field(default="", max_length=160)
    action: Optional[Dict[str, Any]] = None


class NotificationPrefsRequest(BaseModel):
    preferences: Dict[str, bool] = Field(default_factory=dict)


@router.get("")
def list_notifications(
    limit: int = Query(default=60, ge=1, le=100),
    current_user: Dict[str, Any] = Depends(get_control_plane_user),
):
    uid = int(current_user["user_id"])
    prune_old_notifications(user_id=uid)
    with get_db(_current_db_path()) as conn:
        rows = conn.execute(
            """
            SELECT * FROM notifications
            WHERE user_id = ?
            ORDER BY updated_at DESC
            LIMIT ?
            """,
            (uid, int(limit)),
        ).fetchall()
    items: List[Dict[str, Any]] = [_row_to_dict(r) for r in rows]
    unread_count = sum(1 for it in items if not it["read"])
    prefs = get_notification_preferences(uid)
    return {
        "notifications": items,
        "unread_count": unread_count,
        "preferences": prefs,
    }


@router.post("")
def create_notification(
    req: CreateNotificationRequest,
    current_user: Dict[str, Any] = Depends(get_control_plane_user),
):
    uid = int(current_user["user_id"])
    uname = str(current_user.get("username") or "")
    item = emit_notification(
        uid,
        title=req.title,
        message=req.message,
        variant=req.variant,
        category=req.category,
        dedupe_key=req.dedupe_key,
        action=req.action,
        target_username=uname,
    )
    if item is None:
        return {"status": "skipped", "notification": None}
    return {"status": "ok", "notification": item}


@router.post("/{notif_id}/read")
def mark_notification_read(
    notif_id: str,
    current_user: Dict[str, Any] = Depends(get_control_plane_user),
):
    uid = int(current_user["user_id"])
    with get_db(_current_db_path()) as conn:
        cur = conn.execute(
            "UPDATE notifications SET is_read = 1 WHERE id = ? AND user_id = ?",
            (notif_id, uid),
        )
        if int(cur.rowcount or 0) == 0:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Notification not found")
    return {"status": "ok", "id": notif_id}


@router.post("/read-all")
def mark_all_notifications_read(
    current_user: Dict[str, Any] = Depends(get_control_plane_user),
):
    uid = int(current_user["user_id"])
    with get_db(_current_db_path()) as conn:
        cur = conn.execute("UPDATE notifications SET is_read = 1 WHERE user_id = ? AND is_read = 0", (uid,))
    return {"status": "ok", "updated": int(cur.rowcount or 0)}


@router.delete("/{notif_id}")
def delete_notification(
    notif_id: str,
    current_user: Dict[str, Any] = Depends(get_control_plane_user),
):
    uid = int(current_user["user_id"])
    with get_db(_current_db_path()) as conn:
        cur = conn.execute("DELETE FROM notifications WHERE id = ? AND user_id = ?", (notif_id, uid))
        if int(cur.rowcount or 0) == 0:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Notification not found")
    return {"status": "ok", "id": notif_id}


@router.delete("")
def clear_notifications(
    current_user: Dict[str, Any] = Depends(get_control_plane_user),
):
    uid = int(current_user["user_id"])
    with get_db(_current_db_path()) as conn:
        cur = conn.execute("DELETE FROM notifications WHERE user_id = ?", (uid,))
    return {"status": "ok", "deleted": int(cur.rowcount or 0)}


@router.get("/preferences")
def get_my_notification_preferences(
    current_user: Dict[str, Any] = Depends(get_control_plane_user),
):
    uid = int(current_user["user_id"])
    return {"preferences": get_notification_preferences(uid)}


@router.put("/preferences")
def update_my_notification_preferences(
    req: NotificationPrefsRequest,
    current_user: Dict[str, Any] = Depends(get_control_plane_user),
):
    uid = int(current_user["user_id"])
    uname = str(current_user.get("username") or "")
    saved = save_notification_preferences(uid, req.preferences)
    if uname:
        try:
            publish_realtime_event("notification_prefs_updated", {"preferences": saved}, target_username=uname)
        except Exception:
            pass
    return {"status": "ok", "preferences": saved}
