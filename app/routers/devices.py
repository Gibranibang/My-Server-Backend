"""
Device Management Router for MyServer Native Backend
"""

from typing import List, Optional, Dict, Any
import hashlib
import re
import shutil
import subprocess
try:
    from fastapi import APIRouter, Depends, Query, Request
except ImportError:
    Depends = lambda fn=None: fn
    Query = lambda default=..., **kw: default
    Request = object

    class APIRouter:
        def __init__(self, **kw):
            pass

        def _reg(self, *args, **kwargs):
            return lambda fn: fn

        get = post = put = delete = patch = _reg

from app.auth import get_control_plane_user, publish_realtime_event, disconnect_realtime_subscribers, _SSE_LOCK, _SSE_SUBSCRIBERS, HTTPException, status
from app.models import DeviceRegisterRequest, DeviceResponse, DeviceHeartbeatRequest
from app.config import is_admin_username, SERVER_VERSION
import app.database as _app_db
from app.database import (
    upsert_device,
    update_device_heartbeat,
    deduplicate_devices_by_ip,
    get_user_by_username,
    get_db,
    log_activity,
    DB_PATH,
    _parse_known_ips,
    _parse_channels,
    _normalize_device_fingerprint,
    _is_generic_web_device_name,
)

_HEADER_DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{4,80}$")
_HEADER_FP_RE = re.compile(r"^[A-Za-z0-9._-]{8,96}$")
_ANDROID_MODEL_RE = re.compile(r"Android\s+[\d.]+;\s*([^;)]+?)(?:\s+Build/|\))", re.IGNORECASE)


def _resolve_header_device_fingerprint(request: Optional[Any]) -> str:
    if request is None:
        return ""
    try:
        headers = getattr(request, "headers", None)
        if headers is not None:
            raw = str(headers.get("x-myserver-device-fp") or headers.get("X-MyServer-Device-FP") or "").strip().lower()
            if raw and _HEADER_FP_RE.fullmatch(raw):
                return raw
    except Exception:
        pass
    return ""


def _resolve_header_device_id(request: Optional[Any]) -> str:
    if request is None:
        return ""
    try:
        headers = getattr(request, "headers", None)
        if headers is not None:
            raw = str(headers.get("x-myserver-device-id") or headers.get("X-MyServer-Device-Id") or "").strip()
            if raw and _HEADER_DEVICE_ID_RE.fullmatch(raw):
                return raw
    except Exception:
        pass
    return ""


def _hydrate_device_response(item: Dict[str, Any]) -> DeviceResponse:
    d = dict(item or {})
    d["known_ips"] = _parse_known_ips(d.get("known_ips"))
    d["channels"] = _parse_channels(d.get("channels"))
    d["username"] = str(d.get("username") or "").strip()
    d["display_name"] = str(d.get("display_name") or d["username"]).strip()
    d["device_fingerprint"] = _normalize_device_fingerprint(d.get("device_fingerprint"))
    return DeviceResponse(**d)

_INITIAL_DB_PATH = DB_PATH


def _current_db_path() -> str:
    if DB_PATH != _INITIAL_DB_PATH:
        return DB_PATH
    return getattr(_app_db, "DB_PATH", DB_PATH)

router = APIRouter(
    prefix="/api/v1/devices",
    tags=["Devices"],
    dependencies=[Depends(get_control_plane_user)],
)


def _lookup_lan_mac_from_arp(ip: str, arp_path: str = "/proc/net/arp") -> str:
    """Mencari alamat MAC perangkat LAN dari tabel ARP kernel berdasarkan IP klien."""
    clean_ip = str(ip or "").strip()
    if clean_ip.startswith("::ffff:"):
        clean_ip = clean_ip[7:]
    if not clean_ip:
        return ""
    try:
        with open(arp_path, "r", encoding="utf-8", errors="ignore") as fh:
            lines = fh.readlines()
        for line in lines[1:]:
            parts = line.split()
            if len(parts) >= 4 and parts[0] == clean_ip:
                mac = parts[3].strip().upper()
                if mac and mac != "00:00:00:00:00:00":
                    return mac
    except Exception:
        pass
    return ""


def _resolve_client_ip(request: Optional[Any], fallback: Optional[str] = "") -> str:
    explicit = str(fallback or "").strip()
    if explicit:
        return explicit[7:] if explicit.startswith("::ffff:") else explicit
    if request is not None:
        try:
            headers = getattr(request, "headers", None)
            if headers is not None:
                for hdr_name in ("cf-connecting-ip", "CF-Connecting-IP", "x-real-ip", "X-Real-IP", "x-forwarded-for", "X-Forwarded-For"):
                    raw_hdr = headers.get(hdr_name) or ""
                    if raw_hdr:
                        first_ip = raw_hdr.split(",")[0].strip()
                        if first_ip:
                            return first_ip[7:] if first_ip.startswith("::ffff:") else first_ip
            client = getattr(request, "client", None)
            if client and getattr(client, "host", None):
                host = str(client.host).strip()
                return host[7:] if host.startswith("::ffff:") else host
        except Exception:
            pass
    return ""


def _resolve_peer_ip(request: Optional[Any]) -> str:
    """Resolve unforgeable direct socket peer IP without trusting forwarding headers."""
    if request is not None:
        try:
            client = getattr(request, "client", None)
            if client and getattr(client, "host", None):
                host = str(client.host).strip()
                return host[7:] if host.startswith("::ffff:") else host
        except Exception:
            pass
    return ""


def _parse_client_ua(ua: str) -> tuple:
    raw = str(ua or "")
    low = raw.lower()
    if "iphone" in low:
        dev_name, dev_type = "iPhone", "ios"
    elif "ipad" in low:
        dev_name, dev_type = "iPad", "ios"
    elif "android" in low:
        dev_type = "android"
        model_name = ""
        m = _ANDROID_MODEL_RE.search(raw)
        if m:
            cand = str(m.group(1) or "").strip()
            if cand and cand.lower() not in ("k", "wv", "mobile", "android", "linux"):
                model_name = cand[:48]
        dev_name = model_name or "Android Device"
    elif "windows" in low:
        dev_name, dev_type = "Windows PC", "windows"
    elif "macintosh" in low or "mac os" in low:
        dev_name, dev_type = "Mac", "macos"
    elif "linux" in low:
        dev_name, dev_type = "Linux PC", "linux"
    else:
        dev_name, dev_type = "Web Device", "web"

    if "edg/" in low:
        browser = "Edge"
    elif "opr/" in low or "opera" in low:
        browser = "Opera"
    elif "chrome/" in low:
        browser = "Chrome"
    elif "firefox/" in low:
        browser = "Firefox"
    elif "safari/" in low:
        browser = "Safari"
    elif "myserver" in low:
        browser = "MyServer App"
    else:
        browser = "Web"
    return dev_name, dev_type, browser


def record_authenticated_client_device(
    user_id: int,
    username: str,
    request: Optional[Any],
    db_path: Optional[str] = None,
) -> None:
    """Mencatat sesi perangkat & akun terautentikasi ke tabel devices dengan dedup lintas browser per akun."""
    if request is None or not user_id:
        return
    try:
        headers = getattr(request, "headers", None)
        ua = ""
        if headers is not None:
            ua = str(headers.get("user-agent") or headers.get("User-Agent") or "").strip()
        client_ip = _resolve_client_ip(request, "")
        mac_addr = _lookup_lan_mac_from_arp(client_ip)
        fp_hdr = _resolve_header_device_fingerprint(request)
        dev_name, dev_type, browser_name = _parse_client_ua(ua)
        header_dev_id = _resolve_header_device_id(request)
        use_header_id = False
        if header_dev_id:
            with get_db(db_path or _current_db_path()) as conn:
                owner_row = conn.execute(
                    """
                    SELECT d.user_id, u.username, u.password_hash
                    FROM devices d
                    LEFT JOIN users u ON d.user_id = u.id
                    WHERE d.device_id = ? LIMIT 1
                    """,
                    (header_dev_id,),
                ).fetchone()
            if owner_row is None:
                use_header_id = True
            else:
                owner_uid = int(owner_row["user_id"] or 0)
                is_phantom_owner = (
                    str(owner_row["username"] or "").strip().lower() == "admin"
                    and str(owner_row["password_hash"] or "").strip() == ""
                )
                use_header_id = (owner_uid == int(user_id)) or is_phantom_owner
        if use_header_id:
            dev_id = header_dev_id
            ch_name = "desktop_agent" if (header_dev_id.startswith("desktop-") and "myserver" in ua.lower()) else "web_session"
        else:
            matched_existing_id = ""
            try:
                with get_db(db_path or _current_db_path()) as conn:
                    dev_cols = {r["name"] for r in conn.execute("PRAGMA table_info(devices)").fetchall()}
                    has_fp_col = "device_fingerprint" in dev_cols
                    if mac_addr:
                        r_mac = conn.execute(
                            "SELECT device_id FROM devices WHERE user_id = ? AND UPPER(TRIM(mac_address)) = ? ORDER BY last_seen DESC LIMIT 1",
                            (int(user_id), mac_addr.upper()),
                        ).fetchone()
                        if r_mac:
                            matched_existing_id = str(r_mac["device_id"])
                    if not matched_existing_id and fp_hdr and has_fp_col:
                        r_fp = conn.execute(
                            "SELECT device_id FROM devices WHERE user_id = ? AND LOWER(TRIM(device_type)) = ? AND LOWER(TRIM(device_fingerprint)) = ? ORDER BY last_seen DESC LIMIT 1",
                            (int(user_id), dev_type.lower(), fp_hdr),
                        ).fetchone()
                        if r_fp:
                            matched_existing_id = str(r_fp["device_id"])
                    if not matched_existing_id and client_ip and client_ip not in ("127.0.0.1", "::1", "localhost"):
                        cand_rows = conn.execute(
                            "SELECT device_id, ip_address, known_ips FROM devices WHERE user_id = ? ORDER BY last_seen DESC",
                            (int(user_id),),
                        ).fetchall()
                        ip_norm = client_ip.lower()
                        for cr in cand_rows:
                            cips = {x.lower() for x in _parse_known_ips([cr["ip_address"], *_parse_known_ips(cr["known_ips"])])}
                            if ip_norm in cips:
                                matched_existing_id = str(cr["device_id"])
                                break
                    if not matched_existing_id and not _is_generic_web_device_name(dev_name):
                        r_name = conn.execute(
                            "SELECT device_id FROM devices WHERE user_id = ? AND LOWER(TRIM(device_type)) = ? AND LOWER(TRIM(device_name)) = ? ORDER BY last_seen DESC LIMIT 1",
                            (int(user_id), str(dev_type).strip().lower(), str(dev_name).strip().lower()),
                        ).fetchone()
                        if r_name:
                            matched_existing_id = str(r_name["device_id"])
            except Exception:
                pass
            if matched_existing_id:
                dev_id = matched_existing_id
            else:
                fp_basis = f"{int(user_id)}|{dev_type}|{fp_hdr or dev_name}"
                fp = hashlib.sha256(fp_basis.encode("utf-8", "ignore")).hexdigest()[:12]
                dev_id = f"sess-{int(user_id)}-{fp}"
            ch_name = "web_session"
        upsert_device(
            device_id=dev_id,
            user_id=int(user_id),
            device_name=dev_name,
            device_type=dev_type,
            app_version=str(SERVER_VERSION or "3.8.12"),
            db_path=db_path or _current_db_path(),
            ip_address=client_ip,
            mac_address=mac_addr,
            device_fingerprint=fp_hdr,
            channel=ch_name,
            channel_meta={"client": f"{browser_name} ({dev_name})", "browser": browser_name, "ip": client_ip},
            known_ips=[client_ip] if client_ip else None,
        )
    except Exception:
        pass


@router.post("/register", response_model=DeviceResponse)
def register_device(
    req: DeviceRegisterRequest,
    request: Request = None,
    caller: Dict[str, Any] = Depends(get_control_plane_user),
):
    """Mendaftarkan atau memperbarui metadata perangkat klien dengan isolasi kepemilikan."""
    caller_name = str(caller["username"]).strip().lower()
    caller_uid = int(caller["user_id"])
    is_admin = bool(caller["is_admin"])

    fields_set = getattr(req, "model_fields_set", None) or getattr(req, "__fields_set__", None)
    raw_req_user = getattr(req, "username", None)
    req_user_clean = str(raw_req_user).strip().lower() if raw_req_user is not None else ""
    username_supplied = ("username" in fields_set) if fields_set is not None else (raw_req_user is not None)

    req_ip = _resolve_client_ip(request, "")
    peer_ip = _resolve_peer_ip(request)
    client_ip = _resolve_client_ip(request, getattr(req, "ip_address", ""))
    mac_addr = str(getattr(req, "mac_address", "") or "").strip() or _lookup_lan_mac_from_arp(client_ip)
    can_reclaim_desktop = False

    if not is_admin:
        if username_supplied and req_user_clean and req_user_clean != caller_name:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Tidak diizinkan mendaftarkan perangkat untuk pengguna lain.",
            )
        with get_db(_current_db_path()) as conn:
            existing_dev = conn.execute(
                "SELECT user_id, ip_address, mac_address, known_ips FROM devices WHERE device_id = ?",
                (req.device_id,),
            ).fetchone()
            has_linked_tasks = False
            if existing_dev is not None and int(existing_dev["user_id"] or -1) != caller_uid:
                t_row = conn.execute(
                    "SELECT 1 FROM backup_tasks WHERE device_id = ? LIMIT 1",
                    (req.device_id,),
                ).fetchone()
                has_linked_tasks = t_row is not None
        if existing_dev is not None and int(existing_dev["user_id"] or -1) != caller_uid:
            if str(req.device_id).startswith("desktop-") and not has_linked_tasks:
                ex_mac = str(existing_dev["mac_address"] or "").strip().upper()
                ex_ips = set(_parse_known_ips([existing_dev["ip_address"], *_parse_known_ips(existing_dev["known_ips"])]))
                observed_mac = _lookup_lan_mac_from_arp(peer_ip)
                is_true_loopback = peer_ip in ("127.0.0.1", "::1", "localhost")
                same_hw = bool(
                    (observed_mac and ex_mac and observed_mac.upper() == ex_mac)
                    or (peer_ip and peer_ip in ex_ips)
                    or is_true_loopback
                )
                other_live_sse = False
                if same_hw:
                    with _SSE_LOCK:
                        for _, entry in _SSE_SUBSCRIBERS.items():
                            meta = entry[2] if len(entry) >= 3 and isinstance(entry[2], dict) else {}
                            if (
                                str(meta.get("channel") or "").strip().lower() == "desktop_agent"
                                and str(meta.get("device_id") or "").strip() == str(req.device_id).strip()
                                and str(meta.get("username") or "").strip().lower() not in ("", caller_name)
                            ):
                                other_live_sse = True
                                break
                can_reclaim_desktop = bool(same_hw and not other_live_sse)
            if not can_reclaim_desktop:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="ID perangkat sudah terdaftar milik pengguna lain.",
                )
        eff_username = caller_name
        user_id = caller_uid
    else:
        # Ignore legacy client default username="admin" when an authenticated non-'admin' admin registers a device.
        if username_supplied and req_user_clean and req_user_clean != caller_name and not (req_user_clean == "admin" and caller_name != "admin"):
            target_rec = get_user_by_username(req_user_clean, db_path=_current_db_path())
            if not target_rec:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Pengguna '{req_user_clean}' tidak ditemukan.",
                )
            eff_username = req_user_clean
            user_id = int(target_rec["id"])
        else:
            eff_username = caller_name
            user_id = caller_uid
            # Reclaim legacy 'admin'-owned device record when this admin registers their own device_id.
            try:
                with get_db(_current_db_path()) as conn:
                    ex_adm = conn.execute(
                        """
                        SELECT d.user_id, u.username
                        FROM devices d
                        LEFT JOIN users u ON d.user_id = u.id
                        WHERE d.device_id = ? LIMIT 1
                        """,
                        (req.device_id,),
                    ).fetchone()
                    if ex_adm is not None and int(ex_adm["user_id"] or -1) != caller_uid and str(ex_adm["username"] or "").strip().lower() == "admin":
                        can_reclaim_desktop = True
            except Exception:
                pass

    all_ips = [ip for ip in [client_ip, req_ip, *(getattr(req, "known_ips", None) or [])] if ip]
    fp_val = _normalize_device_fingerprint(getattr(req, "device_fingerprint", "") or "") or _resolve_header_device_fingerprint(request)
    ua_raw = ""
    if request is not None:
        try:
            headers = getattr(request, "headers", None)
            if headers is not None:
                ua_raw = str(headers.get("user-agent") or headers.get("User-Agent") or "").strip()
        except Exception:
            ua_raw = ""
    _, _, parsed_browser = _parse_client_ua(ua_raw)
    browser_val = str(getattr(req, "browser_name", "") or "").strip()[:24] or (parsed_browser if ua_raw else "")
    ch_name = getattr(req, "channel", None) or (
        "desktop_agent" if str(req.device_id).startswith("desktop-") else ("smb" if req.device_type == "smb" else "web_session")
    )
    ch_meta = {
        "version": req.app_version,
        "client": req.device_name,
        "browser": browser_val if ch_name == "web_session" else "",
        "ip": client_ip,
        "smb_drive": str(getattr(req, "smb_drive", "") or "").strip(),
        "route": str(getattr(req, "route", "") or "").strip(),
    }
    _is_new_device = False
    try:
        with get_db(_current_db_path()) as conn:
            _is_new_device = conn.execute(
                "SELECT 1 FROM devices WHERE device_id = ?",
                (req.device_id,),
            ).fetchone() is None
    except Exception:
        _is_new_device = False

    try:
        device_data = upsert_device(
            device_id=req.device_id,
            user_id=user_id,
            device_name=req.device_name,
            device_type=req.device_type,
            app_version=req.app_version,
            db_path=_current_db_path(),
            ip_address=client_ip,
            mac_address=mac_addr,
            device_fingerprint=fp_val,
            channel=ch_name,
            channel_meta=ch_meta,
            known_ips=all_ips,
            allow_cross_user_merge=bool(can_reclaim_desktop),
        )
    except PermissionError:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="ID perangkat sudah terdaftar milik pengguna lain.",
        )

    if _is_new_device and str(req.device_type or "").lower() not in ("smb",):
        try:
            from app.routers.notifications import emit_notification
            emit_notification(
                int(user_id),
                title="New Device Connected",
                message=f"{req.device_name} ({req.device_type})",
                variant="info",
                category="security",
                dedupe_key=f"newdev:{device_data.get('device_id') or req.device_id}",
                action={"modal": "devices"},
                reset_read_on_dup=False,
                target_username=eff_username,
            )
        except Exception:
            pass

    log_activity(
        device_id=device_data.get("device_id") or req.device_id,
        task_id=None,
        action="DEVICE_REGISTERED",
        message=f"Perangkat '{req.device_name}' ({req.device_type}) terdaftar untuk user '{eff_username}'.",
        details={"version": req.app_version, "username": eff_username, "channel": ch_name},
        db_path=_current_db_path(),
    )

    return _hydrate_device_response(device_data)


@router.post("/heartbeat")
def heartbeat_device(
    req: DeviceHeartbeatRequest,
    request: Request = None,
    caller: Dict[str, Any] = Depends(get_control_plane_user),
):
    """Memperbarui tanda waktu aktif terakhir perangkat (hanya pemilik atau admin)."""
    caller_name = str(caller["username"]).strip().lower()
    caller_uid = int(caller["user_id"])
    is_admin = bool(caller["is_admin"])
    header_dev_id = _resolve_header_device_id(request)
    with get_db(_current_db_path()) as conn:
        dev_row = conn.execute(
            """
            SELECT d.user_id, u.username, u.password_hash
            FROM devices d
            LEFT JOIN users u ON d.user_id = u.id
            WHERE d.device_id = ?
            """,
            (req.device_id,),
        ).fetchone()
    if not dev_row:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Perangkat tidak ditemukan",
        )
    owner_uid = int(dev_row["user_id"] or -1)
    owner_uname = str(dev_row["username"] or "").strip().lower()
    owner_pw = str(dev_row["password_hash"] or "").strip()
    is_admin_owned_reclaim = (
        caller_name != "admin"
        and owner_uid != caller_uid
        and owner_uname == "admin"
        and (
            owner_pw == ""
            or (header_dev_id and header_dev_id == str(req.device_id).strip())
            or str(req.device_id).startswith("desktop-")
        )
    )
    if not is_admin and owner_uid != caller_uid and not is_admin_owned_reclaim:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Tidak diizinkan memperbarui perangkat milik pengguna lain.",
        )
    if is_admin_owned_reclaim and (is_admin or owner_pw == "" or (header_dev_id and header_dev_id == str(req.device_id).strip())):
        try:
            with get_db(_current_db_path()) as conn:
                conn.execute("UPDATE devices SET user_id = ? WHERE device_id = ?", (caller_uid, req.device_id))
                conn.execute(
                    "UPDATE backup_tasks SET username = ? WHERE device_id = ? AND LOWER(TRIM(COALESCE(username, ''))) = 'admin'",
                    (caller_name, req.device_id),
                )
        except Exception:
            pass
    req_ip = _resolve_client_ip(request, "")
    client_ip = _resolve_client_ip(request, getattr(req, "ip_address", ""))
    mac_addr = str(getattr(req, "mac_address", "") or "").strip() or _lookup_lan_mac_from_arp(client_ip)
    fp_val = _normalize_device_fingerprint(getattr(req, "device_fingerprint", "") or "") or _resolve_header_device_fingerprint(request)
    browser_val = str(getattr(req, "browser_name", "") or "").strip()[:24]
    all_ips = [ip for ip in [client_ip, req_ip, *(getattr(req, "known_ips", None) or [])] if ip]
    ch_meta = {
        "ip": client_ip,
        "browser": browser_val,
        "smb_drive": str(getattr(req, "smb_drive", "") or "").strip(),
        "route": str(getattr(req, "route", "") or "").strip(),
    }
    update_device_heartbeat(
        req.device_id,
        db_path=_current_db_path(),
        ip_address=client_ip,
        mac_address=mac_addr,
        device_fingerprint=fp_val,
        known_ips=all_ips,
        channel=getattr(req, "channel", None),
        channel_meta=ch_meta,
    )
    return {"status": "ok", "device_id": req.device_id}


_SMB_IP_RE = re.compile(r"\(ipv[46]:([^):]+):\d+\)", re.IGNORECASE)


def _parse_smbstatus_clients(raw_output: str) -> List[Dict[str, str]]:
    """Mem-parse output `smbstatus -b` menjadi daftar sesi klien SMB aktif."""
    clients: List[Dict[str, str]] = []
    seen = set()
    for line in str(raw_output or "").splitlines():
        parts = line.strip().split()
        if len(parts) < 4 or not parts[0].isdigit():
            continue
        uname = parts[1].strip().lower()
        if not uname or uname in ("nobody", "-", "root") or uname.startswith("("):
            continue
        machine = parts[3].strip()
        m_ip = _SMB_IP_RE.search(line)
        ip_addr = m_ip.group(1).strip() if m_ip else ""
        if ip_addr.startswith("::ffff:"):
            ip_addr = ip_addr[7:]
        if not ip_addr and re.match(r"^\d{1,3}(\.\d{1,3}){3}$", machine):
            ip_addr = machine
        key = (uname, ip_addr or machine)
        if key in seen:
            continue
        seen.add(key)
        clients.append({"username": uname, "machine": machine, "ip_address": ip_addr})
    return clients


def _sync_active_smb_clients(db_path: str) -> None:
    """Sinkronkan klien SMB aktif (`smbstatus -b`) ke tabel devices jika smbd berjalan."""
    if not shutil.which("smbstatus"):
        return
    try:
        proc = subprocess.run(
            ["smbstatus", "-b"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout:
            return
        parsed = _parse_smbstatus_clients(proc.stdout)
        if not parsed:
            return
        with get_db(db_path) as conn:
            for item in parsed:
                ip_addr = item["ip_address"]
                mac_addr = _lookup_lan_mac_from_arp(ip_addr)
                uid = None
                if item["username"] == "admin":
                    # If a real non-'admin' user already owns a device with matching MAC or IP, attach SMB there
                    # instead of creating/reviving a stale 'admin' device entry.
                    if mac_addr:
                        rm = conn.execute(
                            """
                            SELECT d.user_id FROM devices d
                            JOIN users u ON d.user_id = u.id
                            WHERE UPPER(TRIM(d.mac_address)) = ? AND LOWER(TRIM(u.username)) != 'admin'
                            ORDER BY d.last_seen DESC LIMIT 1
                            """,
                            (mac_addr.upper(),),
                        ).fetchone()
                        if rm:
                            uid = int(rm["user_id"])
                    if uid is None and ip_addr and ip_addr not in ("127.0.0.1", "::1", "localhost"):
                        rip = conn.execute(
                            """
                            SELECT d.user_id FROM devices d
                            JOIN users u ON d.user_id = u.id
                            WHERE LOWER(TRIM(REPLACE(d.ip_address, '::ffff:', ''))) = ? AND LOWER(TRIM(u.username)) != 'admin'
                            ORDER BY d.last_seen DESC LIMIT 1
                            """,
                            (ip_addr.lower(),),
                        ).fetchone()
                        if rip:
                            uid = int(rip["user_id"])
                if uid is None:
                    row = conn.execute(
                        "SELECT id FROM users WHERE LOWER(username) = LOWER(?)",
                        (item["username"],),
                    ).fetchone()
                    if not row:
                        continue
                    uid = int(row["id"])
                dev_key = hashlib.sha256(f"smb|{uid}|{ip_addr or item['machine']}".encode("utf-8", "ignore")).hexdigest()[:10]
                upsert_device(
                    device_id=f"smb-{uid}-{dev_key}",
                    user_id=uid,
                    device_name=f"{item['machine']} (SMB)",
                    device_type="smb",
                    app_version="SMB",
                    db_path=db_path,
                    ip_address=ip_addr,
                    mac_address=mac_addr,
                    channel="smb",
                    channel_meta={"machine": item["machine"], "ip": ip_addr},
                    known_ips=[ip_addr] if ip_addr else None,
                )
    except Exception:
        pass


@router.get("", response_model=List[DeviceResponse])
def list_devices(
    username: Optional[str] = Query(None),
    caller: Dict[str, Any] = Depends(get_control_plane_user),
):
    """Mengambil daftar perangkat terhubung dengan isolasi multi-user & deduplikasi IP+owner."""
    caller_uid = int(caller["user_id"])
    is_admin = bool(caller["is_admin"])
    db_target = _current_db_path()
    _sync_active_smb_clients(db_target)
    try:
        deduplicate_devices_by_ip(db_target)
    except Exception:
        pass
    with get_db(db_target) as conn:
        if not is_admin:
            rows = conn.execute(
                """
                SELECT d.*, u.username, COALESCE(NULLIF(TRIM(u.display_name), ''), u.username) AS display_name
                FROM devices d
                INNER JOIN users u ON d.user_id = u.id
                WHERE d.user_id = ?
                ORDER BY d.last_seen DESC
                """,
                (caller_uid,),
            ).fetchall()
        elif isinstance(username, str) and username.strip():
            rows = conn.execute(
                """
                SELECT d.*, u.username, COALESCE(NULLIF(TRIM(u.display_name), ''), u.username) AS display_name
                FROM devices d
                INNER JOIN users u ON d.user_id = u.id
                WHERE LOWER(u.username) = LOWER(?)
                ORDER BY d.last_seen DESC
                """,
                (username.strip(),),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT d.*, u.username, COALESCE(NULLIF(TRIM(u.display_name), ''), u.username) AS display_name
                FROM devices d
                INNER JOIN users u ON d.user_id = u.id
                ORDER BY d.last_seen DESC
                """
            ).fetchall()

        deduped: List[DeviceResponse] = []
        seen_ip_keys = set()
        seen_macs = set()
        seen_fps = set()
        seen_name_keys = set()
        for r in rows:
            item = dict(r)
            uid_val = int(item.get("user_id") or 0)
            dtype_norm = str(item.get("device_type") or "").strip().lower()
            fp_norm = _normalize_device_fingerprint(item.get("device_fingerprint"))
            mac_norm = str(item.get("mac_address") or "").strip().upper()
            if mac_norm and mac_norm != "00:00:00:00:00:00":
                mkey = (uid_val, mac_norm)
                if mkey in seen_macs:
                    continue
                seen_macs.add(mkey)
            if fp_norm and dtype_norm:
                fkey = (uid_val, dtype_norm, fp_norm)
                if fkey in seen_fps:
                    continue
                seen_fps.add(fkey)
            ip_norm = str(item.get("ip_address") or "").strip().lower()
            if ip_norm.startswith("::ffff:"):
                ip_norm = ip_norm[7:]
            if ip_norm and not fp_norm:
                key = (uid_val, ip_norm)
                if key in seen_ip_keys:
                    continue
                seen_ip_keys.add(key)
            dname_norm = str(item.get("device_name") or "").strip().lower()
            if dname_norm and dtype_norm and not _is_generic_web_device_name(dname_norm) and not fp_norm:
                nkey = (uid_val, dtype_norm, dname_norm)
                if nkey in seen_name_keys:
                    continue
                seen_name_keys.add(nkey)
            deduped.append(_hydrate_device_response(item))
        return deduped


@router.delete("/{device_id}")
def delete_device(
    device_id: str,
    caller: Dict[str, Any] = Depends(get_control_plane_user),
):
    """Menghapus pendaftaran perangkat dan menyiarkan pencabutan sesi via SSE (hanya pemilik atau admin)."""
    caller_uid = int(caller["user_id"])
    is_admin = bool(caller["is_admin"])
    target_username = ""
    with get_db(_current_db_path()) as conn:
        dev_row = conn.execute(
            "SELECT d.user_id, u.username FROM devices d LEFT JOIN users u ON d.user_id = u.id WHERE d.device_id = ?",
            (device_id,),
        ).fetchone()
        if not dev_row:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Perangkat tidak ditemukan")
        if not is_admin and int(dev_row["user_id"] or -1) != caller_uid:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Tidak diizinkan menghapus perangkat milik pengguna lain.",
            )
        target_username = str(dev_row["username"] or "").strip()
        conn.execute("DELETE FROM devices WHERE device_id = ?", (device_id,))

    try:
        publish_realtime_event(
            "device_revoked",
            {"device_id": device_id, "username": target_username},
            target_username=target_username,
        )
    except Exception:
        pass
    try:
        disconnect_realtime_subscribers(target_username, device_id=device_id)
    except Exception:
        pass
    try:
        from app.routers.remote import disconnect_remote_agent
        disconnect_remote_agent(target_username, device_id=device_id)
    except Exception:
        pass

    try:
        from app.routers.notifications import emit_notification
        emit_notification(
            int(dev_row["user_id"] or caller_uid),
            title="Device Revoked",
            message=f"{device_id} disconnected from account",
            variant="warn",
            category="security",
            dedupe_key=f"revoked:{device_id}",
            action={"modal": "devices"},
            target_username=target_username,
        )
    except Exception:
        pass

    log_activity(
        device_id=device_id,
        task_id=None,
        action="DEVICE_DELETED",
        message=f"Perangkat '{device_id}' telah dihapus dari sistem.",
        db_path=_current_db_path(),
    )
    return {"status": "ok", "message": f"Perangkat {device_id} berhasil dihapus"}

