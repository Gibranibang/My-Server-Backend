"""
Account-Level Music Library Sync Router.
Persists Favorites, Playlists, Play Counts (Most Played), Recently Played,
Last Played (Resume), Server Scan Folders, and Audio Preferences per user_id.
"""

from __future__ import annotations

from typing import Any, Dict

from app.auth import HTTPException, get_current_user, status, verify_active_jwt_user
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
except ImportError:
    Depends = lambda fn=None: fn

    class APIRouter:
        def __init__(self, **kw): pass
        def get(self, *a, **kw): return lambda f: f
        def post(self, *a, **kw): return lambda f: f
        def put(self, *a, **kw): return lambda f: f
        def delete(self, *a, **kw): return lambda f: f

router = APIRouter(prefix="/api/v1/music-library", tags=["music-library"])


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
