"""
MyServer Native Backend - FastAPI Application Entrypoint
100% Native & Proprietary Backup Daemon Engine for Project Algitha
"""

import asyncio
import json
import logging
import os
import re
import threading
import time
import uuid
from contextlib import asynccontextmanager
from typing import Tuple
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, Response, StreamingResponse

from app.auth import (
    disconnect_realtime_subscribers,
    get_current_user,
    subscribe_realtime_events,
    unsubscribe_realtime_events,
    verify_active_jwt_user,
)
from app.config import SERVER_VERSION, DB_PATH
from app.database import init_db, cleanup_database_retention, backup_sqlite_database, get_db
from app.routers import system, auth, devices, tasks, backup, storage, vms, smb, share, clipboard, mobile_share, ssh, remote, notifications, music_sync, music_library, lyrics, music_autotag, music_automove, doc_scanner, video_player, screen_stream
from app.services.dashboard_service import (
    build_pwa_manifest,
    build_service_worker_js,
)
from app.services.vm_scheduler import start_vm_scheduler, stop_vm_scheduler
from app.services.smb_manager import (
    initialize_smb_on_startup,
    stop_backend_smbd,
    ensure_smb_watchdog_and_mount_sync,
    shutdown_smb_on_exit,
    resolve_static_bundle_asset,
)

# Konfigurasi Logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] [%(name)s]: %(message)s"
)
logger = logging.getLogger("myserver.main")

_STOP_MAINTENANCE = threading.Event()
_METRICS_LOCK = threading.Lock()
_HTTP_METRICS = {
    "requests_total": 0,
    "errors_5xx_total": 0,
    "started_at": time.time(),
}


def _bg_maintenance_worker():
    """Worker pemeliharaan latar belakang: auto-scan Gallery cache (5m), watchdog SMB/mount (15s), retensi GC (30m), cek update Backend (30m), hot backup SQLite (24h)."""
    last_gc = time.monotonic()
    last_backup = time.monotonic()
    last_update_check = time.monotonic() - 1770.0  # Jalankan cek pertama ~30s setelah startup
    last_thumb_prewarm = None
    while not _STOP_MAINTENANCE.is_set():
        try:
            ensure_smb_watchdog_and_mount_sync(db_path=DB_PATH)
        except Exception as exc:
            logger.debug(f"SMB watchdog step skipped: {exc}")

        now_mono = time.monotonic()
        if last_thumb_prewarm is None or (now_mono - last_thumb_prewarm) >= 300.0:
            last_thumb_prewarm = now_mono
            try:
                from app.routers.storage import trigger_auto_gallery_prewarm, trigger_auto_metadata_prewarm
                queued_thumbs = trigger_auto_gallery_prewarm(db_path=DB_PATH)
                if queued_thumbs > 0:
                    logger.info(f"[thumb-cache] Auto-prewarm mengantrekan {queued_thumbs} thumbnail/preview Gallery.")
                queued_meta = trigger_auto_metadata_prewarm(db_path=DB_PATH)
                if queued_meta > 0:
                    logger.info(f"[meta-index] Auto-prewarm mengantrekan {queued_meta} media untuk indeks lokasi & waktu.")
            except Exception as exc:
                logger.debug(f"Auto-prewarm Gallery dilewati: {exc}")

        if (now_mono - last_gc) >= 1800.0:
            last_gc = now_mono
            try:
                from app.routers.storage import cleanup_temp_storage
                cleanup_temp_storage(max_age_hours=1.0)
            except Exception:
                pass
            try:
                cleanup_database_retention(db_path=DB_PATH)
            except Exception as exc:
                logger.warning(f"Database retention cleanup gagal: {exc}")
            try:
                notifications.prune_old_notifications(db_path=DB_PATH)
            except Exception as exc:
                logger.debug(f"Notification prune skipped: {exc}")
            try:
                import shutil
                from app.config import STORAGE_DIR
                usage = shutil.disk_usage(STORAGE_DIR)
                if usage.total > 0:
                    pct = (usage.used / usage.total) * 100.0
                    if pct >= 90.0:
                        free_gb = usage.free / (1024 ** 3)
                        is_crit = pct >= 97.0
                        notifications.emit_notification_to_admins(
                            title="Storage Nearly Full" if not is_crit else "Storage Critical",
                            message=f"{pct:.0f}% used ({free_gb:.1f} GB free)",
                            variant="err" if is_crit else "warn",
                            category="storage",
                            dedupe_key=f"disk-full:{STORAGE_DIR}",
                            action={"view": "admin"},
                            reset_read_on_dup=False,
                            db_path=DB_PATH,
                        )
            except Exception as exc:
                logger.debug(f"Disk alert check skipped: {exc}")

        if (now_mono - last_update_check) >= 1800.0:
            last_update_check = now_mono
            try:
                from app.routers.system import _fetch_remote_backend_manifest, _parse_semver_tuple
                import app.config as _cfg
                manifest = _fetch_remote_backend_manifest()
                latest_ver = str(manifest.get("version") or "").strip()
                cur_ver = str(getattr(_cfg, "SERVER_VERSION", SERVER_VERSION) or SERVER_VERSION)
                if latest_ver and _parse_semver_tuple(latest_ver) > _parse_semver_tuple(cur_ver):
                    notifications.emit_notification_to_admins(
                        title="Backend Update Available",
                        message=f"v{latest_ver} available (current v{cur_ver})",
                        variant="info",
                        category="system",
                        dedupe_key=f"update:{latest_ver}",
                        action={"view": "settings"},
                        reset_read_on_dup=False,
                        db_path=DB_PATH,
                    )
            except Exception as exc:
                logger.debug(f"Auto backend update check skipped: {exc}")

        if (now_mono - last_backup) >= 86400.0:
            last_backup = now_mono
            try:
                backup_sqlite_database(db_path=DB_PATH)
            except Exception as exc:
                logger.warning(f"Online SQLite backup gagal: {exc}")

        _STOP_MAINTENANCE.wait(timeout=15.0)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Siklus hidup aplikasi: inisialisasi database SQLite, scheduler VM 24/7, SMB engine, dan pemeliharaan."""
    logger.info("Memulai MyServer Native Backend Engine...")
    _STOP_MAINTENANCE.clear()
    init_db(DB_PATH)
    logger.info("Database SQLite backup_meta.db siap digunakan.")
    try:
        initialize_smb_on_startup()
    except Exception as exc:
        logger.warning(f"Inisialisasi layanan SMB saat startup dilewati: {exc}")
    gc_t = threading.Thread(target=_bg_maintenance_worker, daemon=True, name="myserver-maintenance")
    gc_t.start()
    start_vm_scheduler()
    try:
        music_automove.init_automove_tables(DB_PATH)
        music_automove.start_automove_scheduler()
    except Exception as exc:
        logger.warning(f"Inisialisasi Music Auto-Move scheduler dilewati: {exc}")
    try:
        doc_scanner.init_doc_scanner_tables(DB_PATH)
    except Exception as exc:
        logger.warning(f"Inisialisasi Document Scanner tables dilewati: {exc}")
    try:
        video_player.init_video_player_tables(DB_PATH)
    except Exception as exc:
        logger.warning(f"Inisialisasi Video Player tables dilewati: {exc}")
    try:
        screen_stream.init_screen_stream_tables(DB_PATH)
    except Exception as exc:
        logger.warning(f"Inisialisasi Screen Stream tables dilewati: {exc}")
    yield
    _STOP_MAINTENANCE.set()
    music_automove.stop_automove_scheduler()
    stop_vm_scheduler()
    try:
        stop_backend_smbd()
        shutdown_smb_on_exit(DB_PATH)
    except Exception as exc:
        logger.warning(f"Gagal menghentikan smbd backend saat shutdown: {exc}")
    logger.info("Menghentikan MyServer Native Backend Engine.")


app = FastAPI(
    title="MyServer Native Backup API",
    description=(
        "API Service Backend Mandiri untuk Sinkronisasi & Pencadangan Berkas Project Algitha. "
        "Mendukung streaming chunked upload, deduplikasi cerdas berbasis hash SHA-256, "
        "koneksi multi-device (Windows Desktop & Mobile Flutter), serta restorasi data."
    ),
    version=SERVER_VERSION,
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json"
)

# Middleware CORS untuk akses aman dari klien lokal, LAN, maupun origin kustom via env MYSERVER_CORS_ORIGINS
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in os.getenv("MYSERVER_CORS_ORIGINS", "").split(",") if o.strip()],
    allow_origin_regex=os.getenv(
        "MYSERVER_CORS_ORIGIN_REGEX",
        r"(https?://(localhost|127\.0\.0\.1|\[::1\]|192\.168\.\d+\.\d+|10\.\d+\.\d+\.\d+|172\.(1[6-9]|2\d|3[01])\.\d+\.\d+|100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d+\.\d+|[^/:\s]+\.(local|lan|localhost))(:\d+)?|tauri://localhost)",
    ),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class RequestIDMetricsMiddleware:
    """Pure ASGI middleware untuk injeksi X-Request-ID & metrik HTTP tanpa buffering StreamingResponse."""

    def __init__(self, app_asgi):
        self.app = app_asgi

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        req_id = None
        for k, v in scope.get("headers", ()):
            if k.lower() == b"x-request-id":
                try:
                    req_id = v.decode("latin-1").strip()
                except Exception:
                    req_id = None
                break
        if not req_id:
            req_id = uuid.uuid4().hex[:12]

        start_ts = time.monotonic()
        status_code = 200

        async def send_wrapper(message):
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message.get("status", 200))
                headers = list(message.get("headers", ()))
                headers = [(k, v) for k, v in headers if k.lower() != b"x-request-id"]
                headers.append((b"x-request-id", req_id.encode("latin-1")))
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception:
            status_code = 500
            raise
        finally:
            elapsed_ms = round((time.monotonic() - start_ts) * 1000.0, 2)
            with _METRICS_LOCK:
                _HTTP_METRICS["requests_total"] += 1
                if status_code >= 500:
                    _HTTP_METRICS["errors_5xx_total"] += 1
            if os.getenv("MYSERVER_JSON_ACCESS_LOG", "0") == "1":
                logger.info(json.dumps({
                    "request_id": req_id,
                    "method": scope.get("method", "GET"),
                    "path": scope.get("path", ""),
                    "status": status_code,
                    "duration_ms": elapsed_ms,
                }))


app.add_middleware(RequestIDMetricsMiddleware)


@app.get("/metrics", include_in_schema=False)
def get_prometheus_metrics():
    """Endpoint observability Prometheus / plain-text sederhana."""
    with _METRICS_LOCK:
        total_req = _HTTP_METRICS["requests_total"]
        err_5xx = _HTTP_METRICS["errors_5xx_total"]
        uptime_s = max(0, int(time.time() - _HTTP_METRICS["started_at"]))
    lines = [
        f'myserver_info{{version="{SERVER_VERSION}"}} 1',
        f"myserver_uptime_seconds {uptime_s}",
        f"myserver_http_requests_total {total_req}",
        f"myserver_http_errors_5xx_total {err_5xx}",
    ]
    return PlainTextResponse("\n".join(lines) + "\n", media_type="text/plain; version=0.0.4")


@app.get("/api/v1/events/stream", include_in_schema=False)
async def stream_realtime_events(
    request: Request,
    current_user: dict = Depends(get_current_user),
):
    """Kanal real-time Server-Sent Events (SSE) untuk push status SMB, VM, dan job storage."""
    verify_active_jwt_user(current_user, allow_stream_scope=False)
    sub_id = uuid.uuid4().hex[:12]
    q: asyncio.Queue = asyncio.Queue(maxsize=64)
    loop = asyncio.get_running_loop()
    sub_user = str(current_user.get("username") or current_user.get("sub") or "").strip().lower()
    sub_dev_id = str(request.headers.get("X-MyServer-Device-Id") or "").strip()[:80]
    sub_dev_name = str(request.headers.get("X-MyServer-Device-Name") or "").strip()[:120]
    hdr_platform = str(request.headers.get("X-MyServer-Platform") or "").strip().lower()
    hdr_channel = str(request.headers.get("X-MyServer-Channel") or "").strip().lower()
    ua_lc = str(request.headers.get("User-Agent") or "").strip().lower()
    is_mobile_agent = (
        hdr_channel == "mobile_agent"
        or hdr_platform in ("android", "ios")
        or sub_dev_id.lower().startswith(("android-", "and_"))
        or bool(re.fullmatch(r"[0-9a-f]{32}", sub_dev_id.lower()))
        or "myserverandroid" in ua_lc
    )
    if sub_dev_id.startswith("desktop-"):
        sub_channel = "desktop_agent"
        sub_platform = "desktop"
    elif is_mobile_agent:
        sub_channel = "mobile_agent"
        sub_platform = "ios" if hdr_platform == "ios" else "android"
    else:
        sub_channel = "web_session"
        sub_platform = "web"
    allow_cross_open = (
        sub_channel == "desktop_agent"
        and str(request.headers.get("X-MyServer-Cross-Open") or "").strip().lower() in ("1", "true", "yes")
    )
    if sub_channel in ("desktop_agent", "mobile_agent") and not sub_dev_name and sub_dev_id:
        try:
            with get_db(DB_PATH) as conn:
                row = conn.execute(
                    "SELECT device_name FROM devices WHERE device_id = ? LIMIT 1",
                    (sub_dev_id,),
                ).fetchone()
                if row and row["device_name"]:
                    sub_dev_name = str(row["device_name"]).strip()[:120]
        except Exception:
            pass
    subscribe_realtime_events(
        sub_id,
        q,
        loop=loop,
        meta={
            "username": sub_user,
            "device_id": sub_dev_id,
            "device_name": sub_dev_name or sub_dev_id,
            "channel": sub_channel,
            "platform": sub_platform,
            "allow_cross_open": allow_cross_open,
            "connected_at": int(time.time()),
        },
    )

    async def _event_gen():
        try:
            yield f"event: connected\ndata: {json.dumps({'version': SERVER_VERSION, 'ts': int(time.time())})}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    evt = await asyncio.wait_for(q.get(), timeout=15.0)
                    if evt is None:
                        break
                    evt_name = str(evt.get("type") or "update")
                    yield f"event: {evt_name}\ndata: {json.dumps(evt)}\n\n"
                except asyncio.TimeoutError:
                    yield f": keepalive {int(time.time())}\n\n"
        finally:
            unsubscribe_realtime_events(sub_id)

    return StreamingResponse(
        _event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@app.post("/api/v1/events/disconnect", include_in_schema=False)
def disconnect_realtime_event_session(
    request: Request,
    current_user: dict = Depends(get_current_user),
):
    """Memutus sesi SSE dan Remote Input Agent milik akun terautentikasi secara instan saat ganti akun/keluar."""
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    caller_user = str(user_rec.get("username") or current_user.get("sub") or "").strip().lower()
    caller_uid = int(user_rec.get("id") or 0)
    dev_id = str(request.headers.get("X-MyServer-Device-Id") or "").strip()[:80]
    ch = "desktop_agent" if dev_id.startswith("desktop-") else None
    n_sse = disconnect_realtime_subscribers(caller_user, device_id=(dev_id or None), channel=ch)
    n_ws = remote.disconnect_remote_agent(caller_user, device_id=(dev_id or None))
    n_screen = 0
    try:
        n_screen = screen_stream.disconnect_screen_stream_user(caller_user, device_id=(dev_id or None))
    except Exception:
        n_screen = 0
    if dev_id and dev_id.startswith("desktop-") and caller_uid > 0:
        try:
            with get_db(DB_PATH) as conn:
                conn.execute(
                    """
                    DELETE FROM devices
                    WHERE device_id = ?
                      AND user_id = ?
                      AND NOT EXISTS (SELECT 1 FROM backup_tasks bt WHERE bt.device_id = devices.device_id)
                    """,
                    (dev_id, caller_uid),
                )
        except Exception:
            pass
    return {"status": "ok", "disconnected_sse": n_sse, "disconnected_remote": n_ws, "disconnected_screen_stream": n_screen}

# Registrasi Router Endpoints
app.include_router(system.router)
app.include_router(auth.router)
app.include_router(devices.router)
app.include_router(tasks.router)
app.include_router(backup.router)
app.include_router(storage.router)
app.include_router(vms.router)
app.include_router(smb.router)
app.include_router(share.router)
app.include_router(clipboard.router)
app.include_router(mobile_share.router)
app.include_router(ssh.router)
app.include_router(remote.router)
app.include_router(notifications.router)
app.include_router(music_sync.router)
app.include_router(music_library.router)
app.include_router(lyrics.router)
app.include_router(music_autotag.router)
app.include_router(music_automove.router)
app.include_router(doc_scanner.router)
app.include_router(video_player.router)
app.include_router(screen_stream.router)


def serve_static_bundle(subdir: str, asset_path: str) -> FileResponse:
    """Menyajikan aset statis self-hosted dengan MIME JavaScript eksplisit dan header keamanan."""
    try:
        candidate, media_type = resolve_static_bundle_asset(subdir, asset_path)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return FileResponse(
        candidate,
        media_type=media_type,
        headers={
            "Content-Type": media_type,
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "public, max-age=86400",
        },
    )


@app.get("/static/pdfjs/{asset_path:path}", include_in_schema=False)
def get_pdfjs_static_asset(asset_path: str):
    """Menyajikan aset self-hosted Mozilla PDF.js."""
    return serve_static_bundle("pdfjs", asset_path)


@app.get("/static/vendor/{asset_path:path}", include_in_schema=False)
def get_vendor_static_asset(asset_path: str):
    """Menyajikan aset self-hosted vendor JS (uqr.mjs)."""
    return serve_static_bundle("vendor", asset_path)


@app.get("/static/icons/{asset_path:path}", include_in_schema=False)
def get_icons_static_asset(asset_path: str):
    """Menyajikan aset ikon PWA dan branding self-hosted."""
    return serve_static_bundle("icons", asset_path)


@app.get("/static/fonts/{asset_path:path}", include_in_schema=False)
def get_fonts_static_asset(asset_path: str):
    """Menyajikan aset font lokal self-hosted (Doto)."""
    return serve_static_bundle("fonts", asset_path)


@app.get("/manifest.webmanifest", include_in_schema=False)
def get_pwa_manifest():
    """Menyajikan Web App Manifest PWA secara deterministik."""
    return Response(
        content=json.dumps(build_pwa_manifest()),
        media_type="application/manifest+json; charset=utf-8",
        headers={
            "Cache-Control": "no-cache",
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.get("/sw.js", include_in_schema=False)
def get_service_worker():
    """Menyajikan Service Worker shell PWA dengan pembatasan bypass /api/* dan /s/*."""
    return Response(
        content=build_service_worker_js(SERVER_VERSION),
        media_type="application/javascript; charset=utf-8",
        headers={
            "Service-Worker-Allowed": "/",
            "Cache-Control": "no-cache",
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def root_web_ui():
    """Menyajikan portal Web UI Backend (Login, Panel Admin, & Storage Explorer)."""
    return storage.get_storage_explorer_page()


if __name__ == "__main__":
    import uvicorn
    from app.config import HOST, PORT
    uvicorn.run("app.main:app", host=HOST, port=PORT, reload=True)
