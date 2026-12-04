"""
Wave 0 & Integration Tests for Phase 12 Public Share Roles (SHRL-01).
Covers SQLite schema migrations, role & max_upload_mb validation, HMAC myserver_uploader_sid
session ownership, real-time 413 byte abort, thread-safe auto-rename (1), recursive
directory delete guards, FastAPI router unit paths, and live dev_server.py HTTP parity.
"""

import asyncio
import http.cookies
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import app.config as app_config
import app.database as app_db
import app.models as app_models
from app.auth import HTTPException, create_access_token


def _build_multipart_body(
    fields: dict = None,
    file_field: tuple = None,
    boundary: str = "----MyServerPhase12Boundary77",
) -> tuple:
    """Build multipart/form-data payload bytes and Content-Type header."""
    buf = io.BytesIO()
    for k, v in (fields or {}).items():
        buf.write(f"--{boundary}\r\n".encode("utf-8"))
        buf.write(f'Content-Disposition: form-data; name="{k}"\r\n\r\n'.encode("utf-8"))
        buf.write(str(v).encode("utf-8"))
        buf.write(b"\r\n")
    if file_field is not None:
        field_name, filename, content_bytes = file_field
        buf.write(f"--{boundary}\r\n".encode("utf-8"))
        buf.write(
            f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n".encode("utf-8")
        )
        buf.write(content_bytes)
        buf.write(b"\r\n")
    buf.write(f"--{boundary}--\r\n".encode("utf-8"))
    return buf.getvalue(), f"multipart/form-data; boundary={boundary}"


def _extract_set_cookies(headers) -> dict:
    """Parse one or more Set-Cookie headers from urllib HTTPMessage into {name: (value, raw_line)}."""
    raw_lines = []
    if hasattr(headers, "get_all"):
        raw_lines = headers.get_all("Set-Cookie") or []
    elif isinstance(headers, dict):
        for k, v in headers.items():
            if k.lower() == "set-cookie":
                raw_lines.append(v)
    parsed = {}
    for line in raw_lines:
        sc = http.cookies.SimpleCookie()
        sc.load(line)
        for name, morsel in sc.items():
            parsed[name] = (morsel.value, line)
    return parsed


class _FakeUploadFile:
    """Stub UploadFile supporting async chunked read() in stdlib unittest."""

    def __init__(self, filename: str, content: bytes):
        self.filename = filename
        self._bio = io.BytesIO(content)

    async def read(self, size: int = -1) -> bytes:
        return self._bio.read(size)


class _FakeResponse:
    """Stub Response collecting set_cookie() calls."""

    def __init__(self):
        self.cookies_set = {}

    def set_cookie(self, key: str, value: str, **kwargs):
        self.cookies_set[key] = {"value": value, **kwargs}


class _FakeRequest:
    """Stub Request carrying cookies, headers, query_params, and client host."""

    def __init__(self, cookies=None, headers=None, query_params=None, host="192.0.2.10"):
        self.cookies = dict(cookies or {})
        self.headers = dict(headers or {})
        self.query_params = dict(query_params or {})
        self.client = MagicMock()
        self.client.host = host
        self.method = "GET"


class TestPublicShareRoles(unittest.TestCase):
    """SHRL-01: Public Share Link Roles (viewer / editor), max_upload_bytes, HMAC session cookies & guards."""

    def setUp(self):
        import dev_server

        self.dev_server = dev_server
        self.temp_dir = tempfile.mkdtemp(prefix="myserver_phase12_shrl01_")
        self.data_dir = os.path.join(self.temp_dir, "data")
        self.storage_dir = os.path.join(self.temp_dir, "storage")
        self.db_path = os.path.join(self.data_dir, "backup_meta.db")
        os.makedirs(self.data_dir, exist_ok=True)
        os.makedirs(os.path.join(self.storage_dir, "DiskA", "Collab", "SubDir"), exist_ok=True)
        os.makedirs(os.path.join(self.storage_dir, "DiskB"), exist_ok=True)

        with open(os.path.join(self.storage_dir, "DiskA", "Collab", "owner.txt"), "wb") as f:
            f.write(b"OWNER-PROTECTED-CONTENT")
        with open(os.path.join(self.storage_dir, "DiskA", "single.txt"), "wb") as f:
            f.write(b"SINGLE-FILE-CONTENT")
        with open(os.path.join(self.storage_dir, "DiskB", "secret.txt"), "wb") as f:
            f.write(b"DISKB-SECRET")

        self._orig_cfg_data = app_config.DATA_DIR
        self._orig_cfg_storage = app_config.STORAGE_DIR
        self._orig_cfg_db = app_config.DB_PATH
        self._orig_db_path = app_db.DB_PATH
        self._orig_dev_data = dev_server.DATA_DIR
        self._orig_dev_storage = dev_server.STORAGE_DIR
        self._orig_dev_db = dev_server.DB_PATH

        app_config.DATA_DIR = self.data_dir
        app_config.STORAGE_DIR = self.storage_dir
        app_config.DB_PATH = self.db_path
        app_db.DB_PATH = self.db_path
        dev_server.DATA_DIR = self.data_dir
        dev_server.STORAGE_DIR = self.storage_dir
        dev_server.DB_PATH = self.db_path

        app_db.init_db(self.db_path)

        self.admin_u = app_db.create_or_update_user(
            "admin", password="AdminPass!1", role="admin", allowed_disks=[], db_path=self.db_path
        )
        self.alice_u = app_db.create_or_update_user(
            "alice", password="AlicePass!1", role="user", allowed_disks=["DiskA"], db_path=self.db_path
        )
        self.bob_u = app_db.create_or_update_user(
            "bob", password="BobPass!1", role="user", allowed_disks=["DiskB"], db_path=self.db_path
        )

        self.admin_jwt = {"sub": "admin", "uid": self.admin_u["id"], "role": "admin"}
        self.alice_jwt = {"sub": "alice", "uid": self.alice_u["id"], "role": "user"}
        self.bob_jwt = {"sub": "bob", "uid": self.bob_u["id"], "role": "user"}

        self.admin_token = create_access_token("admin", self.admin_u["id"], role="admin")
        self.alice_token = create_access_token("alice", self.alice_u["id"], role="user")
        self.bob_token = create_access_token("bob", self.bob_u["id"], role="user")

    def tearDown(self):
        app_config.DATA_DIR = self._orig_cfg_data
        app_config.STORAGE_DIR = self._orig_cfg_storage
        app_config.DB_PATH = self._orig_cfg_db
        app_db.DB_PATH = self._orig_db_path
        self.dev_server.DATA_DIR = self._orig_dev_data
        self.dev_server.STORAGE_DIR = self._orig_dev_storage
        self.dev_server.DB_PATH = self._orig_dev_db
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _start_live_server(self):
        server = self.dev_server.ThreadedHTTPServer(("127.0.0.1", 0), self.dev_server.NativeBackupHandler)
        port = server.server_address[1]
        base_url = f"http://127.0.0.1:{port}"
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        return server, base_url

    def _http_raw(self, base_url: str, method: str, path: str, body_bytes: bytes = None, headers: dict = None):
        req = urllib.request.Request(
            f"{base_url}{path}",
            data=body_bytes,
            headers=dict(headers or {}),
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                return resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as err:
            return err.code, err.headers, err.read()

    def _http_json(self, base_url: str, method: str, path: str, payload: dict = None, headers: dict = None):
        hdrs = dict(headers or {})
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        return self._http_raw(base_url, method, path, body_bytes=data, headers=hdrs)

    def test_01_tracer_editor_share_upload_autorename_cookie_and_session_delete(self):
        """SHRL-01 Tracer: Alice creates editor share -> Guest A uploads twice (auto-rename) -> meta can_delete -> session delete ok / owner delete 403."""
        server, base_url = self._start_live_server()
        try:
            alice_hdr = {"Authorization": f"Bearer {self.alice_token}"}
            code, _, body = self._http_json(
                base_url,
                "POST",
                "/api/v1/storage/shares",
                payload={"path": "DiskA/Collab", "role": "editor", "max_upload_mb": 2},
                headers=alice_hdr,
            )
            self.assertEqual(code, 200, body.decode("utf-8", errors="replace"))
            share = json.loads(body)["share"]
            self.assertEqual(share["role"], "editor")
            self.assertEqual(share["max_upload_mb"], 2)
            self.assertEqual(share["max_upload_bytes"], 2 * 1024 * 1024)
            tok = share["token"]

            mp1, ct1 = _build_multipart_body(file_field=("file", "notes.txt", b"FIRST-NOTES"))
            u1_code, u1_hdrs, u1_body = self._http_raw(
                base_url,
                "POST",
                f"/api/v1/share/{tok}/upload",
                body_bytes=mp1,
                headers={"Content-Type": ct1},
            )
            self.assertEqual(u1_code, 200, u1_body.decode("utf-8", errors="replace"))
            u1_data = json.loads(u1_body)
            self.assertEqual(u1_data["saved_name"], "notes.txt")
            self.assertFalse(u1_data["renamed"])

            cookies = _extract_set_cookies(u1_hdrs)
            self.assertIn("myserver_uploader_sid", cookies)
            sid_val, raw_cookie = cookies["myserver_uploader_sid"]
            self.assertIn("HttpOnly", raw_cookie)
            self.assertIn("SameSite=Lax", raw_cookie)
            guest_a_cookie = f"myserver_uploader_sid={sid_val}"

            mp2, ct2 = _build_multipart_body(file_field=("file", "notes.txt", b"SECOND-NOTES"))
            u2_code, _, u2_body = self._http_raw(
                base_url,
                "POST",
                f"/api/v1/share/{tok}/upload",
                body_bytes=mp2,
                headers={"Content-Type": ct2, "Cookie": guest_a_cookie},
            )
            self.assertEqual(u2_code, 200, u2_body.decode("utf-8", errors="replace"))
            u2_data = json.loads(u2_body)
            self.assertEqual(u2_data["saved_name"], "notes (1).txt")
            self.assertTrue(u2_data["renamed"])

            with open(os.path.join(self.storage_dir, "DiskA", "Collab", "notes.txt"), "rb") as f:
                self.assertEqual(f.read(), b"FIRST-NOTES")
            with open(os.path.join(self.storage_dir, "DiskA", "Collab", "notes (1).txt"), "rb") as f:
                self.assertEqual(f.read(), b"SECOND-NOTES")

            m_code, _, m_body = self._http_raw(
                base_url,
                "GET",
                f"/api/v1/share/{tok}/meta",
                headers={"Cookie": guest_a_cookie},
            )
            self.assertEqual(m_code, 200)
            meta = json.loads(m_body)
            self.assertEqual(meta["role"], "editor")
            self.assertTrue(meta["can_upload"])
            by_name = {item["name"]: item for item in meta["items"]}
            self.assertTrue(by_name["notes.txt"]["can_delete"])
            self.assertTrue(by_name["notes (1).txt"]["can_delete"])
            self.assertFalse(by_name["owner.txt"]["can_delete"])

            d1_code, _, _ = self._http_json(
                base_url,
                "POST",
                f"/api/v1/share/{tok}/delete",
                payload={"subpath": "notes (1).txt"},
                headers={"Cookie": guest_a_cookie},
            )
            self.assertEqual(d1_code, 200)
            self.assertFalse(os.path.exists(os.path.join(self.storage_dir, "DiskA", "Collab", "notes (1).txt")))

            d2_code, _, _ = self._http_json(
                base_url,
                "POST",
                f"/api/v1/share/{tok}/delete",
                payload={"subpath": "owner.txt"},
                headers={"Cookie": guest_a_cookie},
            )
            self.assertEqual(d2_code, 403)
            self.assertTrue(os.path.exists(os.path.join(self.storage_dir, "DiskA", "Collab", "owner.txt")))
        finally:
            server.shutdown()
            server.server_close()

    def test_02_sqlite_migration_public_share_uploads_and_retention_pruning(self):
        """SHRL-01: Legacy public_shares migrates role/max_upload_bytes cleanly and cleanup_database_retention prunes orphaned/expired upload ownership."""
        legacy_db = os.path.join(self.temp_dir, "legacy.db")
        conn = sqlite3.connect(legacy_db)
        conn.execute(
            """
            CREATE TABLE public_shares (
                token TEXT PRIMARY KEY,
                owner_user_id INTEGER,
                owner_username TEXT NOT NULL,
                target_path TEXT NOT NULL,
                is_dir INTEGER DEFAULT 0,
                label TEXT DEFAULT '',
                expires_at TEXT,
                password_hash TEXT,
                revoked INTEGER DEFAULT 0,
                download_count INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            "INSERT INTO public_shares (token, owner_username, target_path, is_dir) VALUES ('tok_legacy', 'alice', 'DiskA/Collab', 1)"
        )
        conn.commit()
        conn.close()

        app_db.init_db(legacy_db)
        with app_db.get_db(legacy_db) as c:
            cols = [r["name"] for r in c.execute("PRAGMA table_info(public_shares)").fetchall()]
            self.assertIn("role", cols)
            self.assertIn("max_upload_bytes", cols)
            tbl = c.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='public_share_uploads'"
            ).fetchone()
            self.assertIsNotNone(tbl)
            idx_names = {
                r["name"]
                for r in c.execute("PRAGMA index_list(public_share_uploads)").fetchall()
            }
            self.assertIn("idx_public_share_uploads_token_path", idx_names)

        migrated = app_db.get_public_share("tok_legacy", db_path=legacy_db)
        self.assertEqual(migrated["role"], "viewer")
        self.assertIsNone(migrated["max_upload_bytes"])

        # Retention pruning removes revoked and expired share upload records while keeping active ones
        active_s = app_db.create_public_share("alice", "DiskA/Collab", is_dir=True, role="editor", db_path=self.db_path)
        revoked_s = app_db.create_public_share("alice", "DiskA/Collab", is_dir=True, role="editor", db_path=self.db_path)
        past_iso = (datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0) - timedelta(hours=1)).isoformat() + "Z"
        expired_s = app_db.create_public_share(
            "alice", "DiskA/Collab", is_dir=True, role="editor", expires_at=past_iso, db_path=self.db_path
        )

        app_db.record_public_share_upload(active_s["token"], "DiskA/Collab/a.txt", "aaaa1111bbbb2222", db_path=self.db_path)
        app_db.record_public_share_upload(revoked_s["token"], "DiskA/Collab/b.txt", "aaaa1111bbbb2222", db_path=self.db_path)
        app_db.record_public_share_upload(expired_s["token"], "DiskA/Collab/c.txt", "aaaa1111bbbb2222", db_path=self.db_path)
        app_db.revoke_public_share(revoked_s["token"], "alice", db_path=self.db_path)

        res = app_db.cleanup_database_retention(db_path=self.db_path)
        self.assertGreaterEqual(res["deleted_public_share_uploads"], 2)
        self.assertTrue(app_db.is_public_share_owned_by_session(active_s["token"], "DiskA/Collab/a.txt", "aaaa1111bbbb2222", db_path=self.db_path))
        self.assertFalse(app_db.is_public_share_owned_by_session(revoked_s["token"], "DiskA/Collab/b.txt", "aaaa1111bbbb2222", db_path=self.db_path))
        self.assertFalse(app_db.is_public_share_owned_by_session(expired_s["token"], "DiskA/Collab/c.txt", "aaaa1111bbbb2222", db_path=self.db_path))

    def test_03_role_and_max_upload_mb_boundary_validation_router_and_http(self):
        """SHRL-01: Reject administrator/invalid roles (400), lock single-file to viewer, validate max_upload_mb bounds (1..102400 or None)."""
        import app.routers.storage as storage_router
        import app.routers.share as share_router

        # FastAPI storage.py role rejections
        for bad_role in ("administrator", "admin", "owner", "superadmin"):
            with self.assertRaises(HTTPException) as ctx:
                storage_router.create_storage_public_share(
                    app_models.PublicShareCreateRequest(path="DiskA/Collab", role=bad_role),
                    current_user=self.alice_jwt,
                )
            self.assertEqual(ctx.exception.status_code, 400)

        # Single-file share with role="editor" is automatically locked to "viewer"
        file_res = storage_router.create_storage_public_share(
            app_models.PublicShareCreateRequest(path="DiskA/single.txt", role="editor", max_upload_mb=25),
            current_user=self.alice_jwt,
        )
        self.assertEqual(file_res["share"]["role"], "viewer")
        self.assertFalse(file_res["share"]["is_dir"])
        file_tok = file_res["share"]["token"]

        # Cannot upload, mkdir, or delete on single-file or viewer share
        with self.assertRaises(HTTPException) as ctx_up:
            asyncio.run(
                share_router.upload_to_public_share(
                    token=file_tok,
                    file=_FakeUploadFile("x.txt", b"hi"),
                    request=_FakeRequest(),
                    response=_FakeResponse(),
                )
            )
        self.assertEqual(ctx_up.exception.status_code, 403)

        # max_upload_mb invalid boundary matrix -> 400
        for bad_mb in (0, -1, 102401, 1.5, True, False, "abc", ""):
            with self.assertRaises(HTTPException) as ctx_mb:
                storage_router.create_storage_public_share(
                    app_models.PublicShareCreateRequest(path="DiskA/Collab", role="editor", max_upload_mb=bad_mb),
                    current_user=self.alice_jwt,
                )
            self.assertEqual(ctx_mb.exception.status_code, 400, f"Expected 400 for max_upload_mb={bad_mb!r}")

        # Valid boundary endpoints: 1, 102400, None
        s_min = storage_router.create_storage_public_share(
            app_models.PublicShareCreateRequest(path="DiskA/Collab", role="editor", max_upload_mb=1),
            current_user=self.alice_jwt,
        )["share"]
        self.assertEqual(s_min["max_upload_bytes"], 1048576)
        self.assertEqual(s_min["max_upload_mb"], 1)

        s_max = storage_router.create_storage_public_share(
            app_models.PublicShareCreateRequest(path="DiskA/Collab", role="editor", max_upload_mb=102400),
            current_user=self.alice_jwt,
        )["share"]
        self.assertEqual(s_max["max_upload_bytes"], 107374182400)
        self.assertEqual(s_max["max_upload_mb"], 102400)

        s_unl = storage_router.create_storage_public_share(
            app_models.PublicShareCreateRequest(path="DiskA/Collab", role="editor", max_upload_mb=None),
            current_user=self.alice_jwt,
        )["share"]
        self.assertIsNone(s_unl["max_upload_bytes"])
        self.assertIsNone(s_unl["max_upload_mb"])

        # Live dev_server.py parity for invalid role / invalid max_upload_mb / single-file viewer lock
        server, base_url = self._start_live_server()
        try:
            alice_hdr = {"Authorization": f"Bearer {self.alice_token}"}
            c_adm, _, _ = self._http_json(
                base_url,
                "POST",
                "/api/v1/storage/shares",
                payload={"path": "DiskA/Collab", "role": "administrator"},
                headers=alice_hdr,
            )
            self.assertEqual(c_adm, 400)

            for bad_mb in (0, -5, 102401, 1.5, True, "bad"):
                c_bad, _, _ = self._http_json(
                    base_url,
                    "POST",
                    "/api/v1/storage/shares",
                    payload={"path": "DiskA/Collab", "role": "editor", "max_upload_mb": bad_mb},
                    headers=alice_hdr,
                )
                self.assertEqual(c_bad, 400, f"dev_server expected 400 for {bad_mb!r}")

            c_single, _, b_single = self._http_json(
                base_url,
                "POST",
                "/api/v1/storage/shares",
                payload={"path": "DiskA/single.txt", "role": "editor"},
                headers=alice_hdr,
            )
            self.assertEqual(c_single, 200)
            self.assertEqual(json.loads(b_single)["share"]["role"], "viewer")
        finally:
            server.shutdown()
            server.server_close()

    def test_04_streaming_413_exact_byte_boundary_and_tmp_cleanup(self):
        """SHRL-01: Streaming upload succeeds at == max_upload_bytes and aborts at +1 byte with 413 + zero .tmp files across FastAPI & dev_server.py."""
        import app.routers.share as share_router

        # 1. Exact 10-byte limit on FastAPI router & dev_server.py
        share_10 = app_db.create_public_share(
            owner_username="alice",
            target_path="DiskA/Collab",
            is_dir=True,
            role="editor",
            max_upload_bytes=10,
            db_path=self.db_path,
        )
        tok10 = share_10["token"]
        collab_dir = os.path.join(self.storage_dir, "DiskA", "Collab")

        resp_ok = _FakeResponse()
        up_ok = asyncio.run(
            share_router.upload_to_public_share(
                token=tok10,
                file=_FakeUploadFile("exact10.bin", b"0123456789"),
                request=_FakeRequest(),
                response=resp_ok,
            )
        )
        self.assertTrue(up_ok["success"])
        self.assertEqual(up_ok["bytes_written"], 10)
        self.assertIn("myserver_uploader_sid", resp_ok.cookies_set)

        with self.assertRaises(HTTPException) as ctx_413:
            asyncio.run(
                share_router.upload_to_public_share(
                    token=tok10,
                    file=_FakeUploadFile("over11.bin", b"0123456789A"),
                    request=_FakeRequest(),
                    response=_FakeResponse(),
                )
            )
        self.assertEqual(ctx_413.exception.status_code, 413)
        self.assertFalse(os.path.exists(os.path.join(collab_dir, "over11.bin")))
        self.assertEqual([n for n in os.listdir(collab_dir) if n.endswith(".tmp")], [])

        # 2. 1 MB chunked boundary on FastAPI share.py (tests multi-256KB-chunk real-time abort)
        share_1mb = app_db.create_public_share(
            owner_username="alice",
            target_path="DiskA/Collab",
            is_dir=True,
            role="editor",
            max_upload_bytes=1048576,
            db_path=self.db_path,
        )
        with self.assertRaises(HTTPException) as ctx_1mb:
            asyncio.run(
                share_router.upload_to_public_share(
                    token=share_1mb["token"],
                    file=_FakeUploadFile("big.bin", b"X" * (1048576 + 1)),
                    request=_FakeRequest(),
                    response=_FakeResponse(),
                )
            )
        self.assertEqual(ctx_1mb.exception.status_code, 413)
        self.assertEqual([n for n in os.listdir(collab_dir) if n.endswith(".tmp")], [])

        # 3. Live dev_server.py 10-byte exact & +1 byte 413 check
        server, base_url = self._start_live_server()
        try:
            mp_ok, ct_ok = _build_multipart_body(file_field=("file", "http10.bin", b"ABCDEFGHIJ"))
            c_ok, _, _ = self._http_raw(
                base_url, "POST", f"/api/v1/share/{tok10}/upload", body_bytes=mp_ok, headers={"Content-Type": ct_ok}
            )
            self.assertEqual(c_ok, 200)

            mp_over, ct_over = _build_multipart_body(file_field=("file", "http11.bin", b"ABCDEFGHIJK"))
            c_over, _, _ = self._http_raw(
                base_url, "POST", f"/api/v1/share/{tok10}/upload", body_bytes=mp_over, headers={"Content-Type": ct_over}
            )
            self.assertEqual(c_over, 413)
            self.assertFalse(os.path.exists(os.path.join(collab_dir, "http11.bin")))
            self.assertEqual([n for n in os.listdir(collab_dir) if n.endswith(".tmp")], [])
        finally:
            server.shutdown()
            server.server_close()

    def test_05_zero_file_count_limit_and_mkdir_vs_file_autorename_precision(self):
        """SHRL-01: Uploading 10 sequential files succeeds with no file-count cap; mkdir keeps dots (v1.5 -> v1.5 (1)) while files split ext (photo.jpg -> photo (1).jpg)."""
        import app.routers.share as share_router

        share = app_db.create_public_share(
            owner_username="alice",
            target_path="DiskA/Collab",
            is_dir=True,
            role="editor",
            max_upload_bytes=None,
            db_path=self.db_path,
        )
        tok = share["token"]
        sid_hex, sid_cookie = share_router.issue_uploader_sid()
        req = _FakeRequest(cookies={share_router.UPLOADER_COOKIE_NAME: sid_cookie})

        for idx in range(10):
            res = asyncio.run(
                share_router.upload_to_public_share(
                    token=tok,
                    file=_FakeUploadFile(f"batch_{idx}.txt", f"payload-{idx}".encode("utf-8")),
                    request=req,
                    response=_FakeResponse(),
                )
            )
            self.assertTrue(res["success"])
            self.assertEqual(res["saved_name"], f"batch_{idx}.txt")

        # File splitext auto-rename
        p1 = asyncio.run(
            share_router.upload_to_public_share(
                token=tok,
                file=_FakeUploadFile("photo.jpg", b"JPG1"),
                request=req,
                response=_FakeResponse(),
            )
        )
        p2 = asyncio.run(
            share_router.upload_to_public_share(
                token=tok,
                file=_FakeUploadFile("photo.jpg", b"JPG2"),
                request=req,
                response=_FakeResponse(),
            )
        )
        self.assertEqual(p1["saved_name"], "photo.jpg")
        self.assertEqual(p2["saved_name"], "photo (1).jpg")

        # Folder whole-name auto-rename (no splitext on v1.5)
        d1 = share_router.create_public_share_folder(
            token=tok,
            req=app_models.ShareMkdirRequest(subpath="", name="v1.5"),
            request=req,
            response=_FakeResponse(),
        )
        d2 = share_router.create_public_share_folder(
            token=tok,
            req=app_models.ShareMkdirRequest(subpath="", name="v1.5"),
            request=req,
            response=_FakeResponse(),
        )
        self.assertEqual(d1["saved_name"], "v1.5")
        self.assertFalse(d1["renamed"])
        self.assertEqual(d2["saved_name"], "v1.5 (1)")
        self.assertTrue(d2["renamed"])

    def test_06_concurrent_upload_collision_race_lock(self):
        """SHRL-01: 4 concurrent threads uploading report.pdf simultaneously produce 4 distinct files with zero overwrite."""
        share = app_db.create_public_share(
            owner_username="alice",
            target_path="DiskA/Collab",
            is_dir=True,
            role="editor",
            db_path=self.db_path,
        )
        tok = share["token"]
        server, base_url = self._start_live_server()
        try:
            barrier = threading.Barrier(4)
            results = []
            lock = threading.Lock()

            def _worker(idx: int):
                payload = f"CONCURRENT-PAYLOAD-{idx}".encode("utf-8")
                mp, ct = _build_multipart_body(file_field=("file", "report.pdf", payload))
                barrier.wait(timeout=5)
                code, _, body = self._http_raw(
                    base_url,
                    "POST",
                    f"/api/v1/share/{tok}/upload",
                    body_bytes=mp,
                    headers={"Content-Type": ct},
                )
                with lock:
                    results.append((code, json.loads(body), payload))

            threads = [threading.Thread(target=_worker, args=(i,)) for i in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10)

            self.assertEqual(len(results), 4)
            for code, _, _ in results:
                self.assertEqual(code, 200)

            saved_names = sorted(r[1]["saved_name"] for r in results)
            self.assertEqual(
                saved_names,
                sorted(["report.pdf", "report (1).pdf", "report (2).pdf", "report (3).pdf"]),
            )
            disk_payloads = set()
            for name in saved_names:
                with open(os.path.join(self.storage_dir, "DiskA", "Collab", name), "rb") as f:
                    disk_payloads.add(f.read())
            self.assertEqual(
                disk_payloads,
                {f"CONCURRENT-PAYLOAD-{i}".encode("utf-8") for i in range(4)},
            )
        finally:
            server.shutdown()
            server.server_close()

    def test_07_password_gate_multi_session_isolation_recursive_dir_guard_and_audit(self):
        """SHRL-01: Password-protected editor share gate (401), forged/cross-session 403, recursive dir guard, traversal 400/403, and audit logs."""
        import app.routers.share as share_router

        share = app_db.create_public_share(
            owner_username="alice",
            target_path="DiskA/Collab",
            is_dir=True,
            role="editor",
            password="EditorSecret!99",
            db_path=self.db_path,
        )
        tok = share["token"]
        _, sid_a_cookie = share_router.issue_uploader_sid()
        _, sid_b_cookie = share_router.issue_uploader_sid()
        forged_cookie = "0123456789abcdef0123456789abcdef." + ("f" * 64)

        # 1. Locked password share rejects /upload, /mkdir, /delete, DELETE /item with 401 even with valid uploader cookie
        unauth_req = _FakeRequest(cookies={share_router.UPLOADER_COOKIE_NAME: sid_a_cookie})
        with self.assertRaises(HTTPException) as c1:
            asyncio.run(
                share_router.upload_to_public_share(
                    token=tok,
                    file=_FakeUploadFile("x.txt", b"1"),
                    request=unauth_req,
                    response=_FakeResponse(),
                )
            )
        self.assertEqual(c1.exception.status_code, 401)
        with self.assertRaises(HTTPException) as c2:
            share_router.create_public_share_folder(
                token=tok,
                req=app_models.ShareMkdirRequest(subpath="", name="NewDir"),
                request=unauth_req,
            )
        self.assertEqual(c2.exception.status_code, 401)
        with self.assertRaises(HTTPException) as c3:
            share_router.delete_public_share_item_post(
                token=tok,
                req=app_models.ShareDeleteRequest(subpath="owner.txt"),
                request=unauth_req,
            )
        self.assertEqual(c3.exception.status_code, 401)
        with self.assertRaises(HTTPException) as c4:
            share_router.delete_public_share_item_delete(
                token=tok,
                subpath="owner.txt",
                request=unauth_req,
            )
        self.assertEqual(c4.exception.status_code, 401)

        # 2. Unlock via /auth (also issues uploader cookie if missing)
        auth_resp = _FakeResponse()
        auth_res = share_router.authenticate_public_share(
            token=tok,
            req=app_models.PublicShareAuthRequest(password="EditorSecret!99"),
            response=auth_resp,
        )
        access_tok = auth_res["access_token"]
        self.assertIn(share_router.UPLOADER_COOKIE_NAME, auth_resp.cookies_set)

        req_a = _FakeRequest(
            cookies={
                share_router.share_cookie_name(tok): access_tok,
                share_router.UPLOADER_COOKIE_NAME: sid_a_cookie,
            },
            host="192.0.2.21",
        )
        req_b = _FakeRequest(
            cookies={
                share_router.share_cookie_name(tok): access_tok,
                share_router.UPLOADER_COOKIE_NAME: sid_b_cookie,
            },
            host="192.0.2.22",
        )
        req_forged = _FakeRequest(
            cookies={
                share_router.share_cookie_name(tok): access_tok,
                share_router.UPLOADER_COOKIE_NAME: forged_cookie,
            },
            host="192.0.2.23",
        )

        # 3. Guest A uploads a.txt & creates Uploads/ -> Guest B & forged cookie cannot delete a.txt (403)
        asyncio.run(
            share_router.upload_to_public_share(
                token=tok,
                file=_FakeUploadFile("a.txt", b"GUEST-A"),
                request=req_a,
                response=_FakeResponse(),
            )
        )
        share_router.create_public_share_folder(
            token=tok,
            req=app_models.ShareMkdirRequest(subpath="", name="Uploads"),
            request=req_a,
        )
        asyncio.run(
            share_router.upload_to_public_share(
                token=tok,
                file=_FakeUploadFile("mine.txt", b"MINE"),
                subpath="Uploads",
                request=req_a,
                response=_FakeResponse(),
            )
        )

        with self.assertRaises(HTTPException) as ctx_b:
            share_router.delete_public_share_item_post(
                token=tok, req=app_models.ShareDeleteRequest(subpath="a.txt"), request=req_b
            )
        self.assertEqual(ctx_b.exception.status_code, 403)

        with self.assertRaises(HTTPException) as ctx_forged:
            share_router.delete_public_share_item_delete(
                token=tok, subpath="a.txt", request=req_forged
            )
        self.assertEqual(ctx_forged.exception.status_code, 403)

        # 4. Recursive dir guard: Guest B uploads inside Guest A's Uploads -> Guest A cannot delete Uploads (403)
        asyncio.run(
            share_router.upload_to_public_share(
                token=tok,
                file=_FakeUploadFile("b_child.txt", b"GUEST-B-CHILD"),
                subpath="Uploads",
                request=req_b,
                response=_FakeResponse(),
            )
        )
        with self.assertRaises(HTTPException) as ctx_rec:
            share_router.delete_public_share_item_post(
                token=tok, req=app_models.ShareDeleteRequest(subpath="Uploads"), request=req_a
            )
        self.assertEqual(ctx_rec.exception.status_code, 403)
        self.assertTrue(os.path.exists(os.path.join(self.storage_dir, "DiskA", "Collab", "Uploads", "b_child.txt")))

        # Guest B deletes own b_child.txt -> now Guest A CAN delete Uploads (containing only Guest A's mine.txt) via DELETE /item
        share_router.delete_public_share_item_delete(token=tok, subpath="Uploads/b_child.txt", request=req_b)
        del_dir_res = share_router.delete_public_share_item_delete(token=tok, subpath="Uploads", request=req_a)
        self.assertTrue(del_dir_res["success"])
        self.assertFalse(os.path.exists(os.path.join(self.storage_dir, "DiskA", "Collab", "Uploads")))

        # 5. Root delete (403), traversal (400), and symlink escape (403)
        with self.assertRaises(HTTPException) as ctx_root:
            share_router.delete_public_share_item_post(
                token=tok, req=app_models.ShareDeleteRequest(subpath=""), request=req_a
            )
        self.assertEqual(ctx_root.exception.status_code, 403)

        with self.assertRaises(HTTPException) as ctx_trav:
            share_router.create_public_share_folder(
                token=tok, req=app_models.ShareMkdirRequest(subpath="../escape", name="bad"), request=req_a
            )
        self.assertEqual(ctx_trav.exception.status_code, 400)

        sym_dir = os.path.join(self.storage_dir, "DiskA", "Collab", "escape_sym")
        try:
            os.symlink(os.path.join(self.storage_dir, "DiskB"), sym_dir)
            with self.assertRaises(HTTPException) as ctx_sym:
                asyncio.run(
                    share_router.upload_to_public_share(
                        token=tok,
                        file=_FakeUploadFile("pwn.txt", b"X"),
                        subpath="escape_sym",
                        request=req_a,
                        response=_FakeResponse(),
                    )
                )
            self.assertEqual(ctx_sym.exception.status_code, 403)
        except OSError:
            pass

        # 6. Audit logs recorded with token, role, client_ip, rel_path
        logs = app_db.get_activity_logs(limit=50, db_path=self.db_path)
        actions_map = {}
        for row in logs:
            act = row.get("action")
            details = row.get("details")
            if isinstance(details, str):
                details = json.loads(details)
            if act in ("PUBLIC_SHARE_UPLOAD", "PUBLIC_SHARE_MKDIR", "PUBLIC_SHARE_ITEM_DELETE"):
                actions_map[act] = details
        for expected_act in ("PUBLIC_SHARE_UPLOAD", "PUBLIC_SHARE_MKDIR", "PUBLIC_SHARE_ITEM_DELETE"):
            self.assertIn(expected_act, actions_map)
            d = actions_map[expected_act]
            self.assertEqual(d.get("token"), tok)
            self.assertEqual(d.get("role"), "editor")
            self.assertIn("client_ip", d)
            self.assertIn("rel_path", d)

        # 7. Live HTTP parity for GET /s/{token} cookie, mkdir, DELETE /item, and viewer 403
        viewer_s = app_db.create_public_share(
            owner_username="alice", target_path="DiskA/Collab", is_dir=True, role="viewer", db_path=self.db_path
        )
        server, base_url = self._start_live_server()
        try:
            # GET /s/{tok} sets myserver_uploader_sid cookie on editor share
            g_code, g_hdrs, _ = self._http_raw(base_url, "GET", f"/s/{tok}")
            self.assertEqual(g_code, 200)
            g_cookies = _extract_set_cookies(g_hdrs)
            self.assertIn("myserver_uploader_sid", g_cookies)
            http_sid = g_cookies["myserver_uploader_sid"][0]

            # Auth unlock via HTTP
            a_code, a_hdrs, _ = self._http_json(
                base_url, "POST", f"/api/v1/share/{tok}/auth", payload={"password": "EditorSecret!99"}
            )
            self.assertEqual(a_code, 200)
            a_cookies = _extract_set_cookies(a_hdrs)
            unlock_val = a_cookies[f"myserver_share_{tok}"][0]
            http_cookie_hdr = f"myserver_share_{tok}={unlock_val}; myserver_uploader_sid={http_sid}"

            # mkdir + DELETE /item via HTTP
            mk_code, _, mk_body = self._http_json(
                base_url,
                "POST",
                f"/api/v1/share/{tok}/mkdir",
                payload={"subpath": "", "name": "LiveFolder"},
                headers={"Cookie": http_cookie_hdr},
            )
            self.assertEqual(mk_code, 200)
            self.assertEqual(json.loads(mk_body)["saved_name"], "LiveFolder")

            del_code, _, _ = self._http_raw(
                base_url,
                "DELETE",
                f"/api/v1/share/{tok}/item?subpath=LiveFolder",
                headers={"Cookie": http_cookie_hdr},
            )
            self.assertEqual(del_code, 200)
            self.assertFalse(os.path.exists(os.path.join(self.storage_dir, "DiskA", "Collab", "LiveFolder")))

            # Viewer share rejects upload/mkdir/delete with 403
            v_tok = viewer_s["token"]
            mp_v, ct_v = _build_multipart_body(file_field=("file", "nope.txt", b"NO"))
            v_up, _, _ = self._http_raw(
                base_url, "POST", f"/api/v1/share/{v_tok}/upload", body_bytes=mp_v, headers={"Content-Type": ct_v}
            )
            self.assertEqual(v_up, 403)
            v_mk, _, _ = self._http_json(
                base_url, "POST", f"/api/v1/share/{v_tok}/mkdir", payload={"subpath": "", "name": "Nope"}
            )
            self.assertEqual(v_mk, 403)
            v_del, _, _ = self._http_raw(
                base_url, "DELETE", f"/api/v1/share/{v_tok}/item?subpath=owner.txt"
            )
            self.assertEqual(v_del, 403)
        finally:
            server.shutdown()
            server.server_close()


class TestInternalAccountShares(unittest.TestCase):
    """SHRL-02: Internal Account Sharing (viewer / editor / administrator scoped), Shared with Me, SECH-03 & cascade."""

    def setUp(self):
        import dev_server

        self.dev_server = dev_server
        self.temp_dir = tempfile.mkdtemp(prefix="myserver_phase12_shrl02_")
        self.data_dir = os.path.join(self.temp_dir, "data")
        self.storage_dir = os.path.join(self.temp_dir, "storage")
        self.temp_upload_dir = os.path.join(self.temp_dir, "temp")
        self.db_path = os.path.join(self.data_dir, "backup_meta.db")
        os.makedirs(self.data_dir, exist_ok=True)
        os.makedirs(self.storage_dir, exist_ok=True)
        os.makedirs(self.temp_upload_dir, exist_ok=True)

        self._orig_cfg = {
            "DATA_DIR": app_config.DATA_DIR,
            "STORAGE_DIR": app_config.STORAGE_DIR,
            "TEMP_DIR": app_config.TEMP_DIR,
            "DB_PATH": app_config.DB_PATH,
        }
        self._orig_db_path = app_db.DB_PATH
        self._orig_dev_env = {
            k: os.environ.get(k)
            for k in ("MYSERVER_DATA_DIR", "MYSERVER_STORAGE_DIR", "MYSERVER_TEMP_DIR", "MYSERVER_DB_PATH")
        }

        app_config.DATA_DIR = self.data_dir
        app_config.STORAGE_DIR = self.storage_dir
        app_config.TEMP_DIR = self.temp_upload_dir
        app_config.DB_PATH = self.db_path
        app_db.DB_PATH = self.db_path
        os.environ["MYSERVER_DATA_DIR"] = self.data_dir
        os.environ["MYSERVER_STORAGE_DIR"] = self.storage_dir
        os.environ["MYSERVER_TEMP_DIR"] = self.temp_upload_dir
        os.environ["MYSERVER_DB_PATH"] = self.db_path

        app_db.init_db(self.db_path)

        # Create admin + generic non-admin accounts (alice, bob, charlie)
        self.admin_rec = app_db.create_or_update_user(
            "admin", "AdminSecret!123", role="admin", allowed_disks=[], db_path=self.db_path
        )
        self.alice_rec = app_db.create_or_update_user(
            "alice", "AliceSecret!123", role="user", allowed_disks=["DiskA"], db_path=self.db_path
        )
        self.bob_rec = app_db.create_or_update_user(
            "bob", "BobSecret!123", role="user", allowed_disks=["DiskB"], db_path=self.db_path
        )
        self.charlie_rec = app_db.create_or_update_user(
            "charlie", "CharlieSecret!123", role="user", allowed_disks=["DiskC"], db_path=self.db_path
        )

        # Seed storage directories and files
        for rel, content in [
            ("DiskA/Proj/owner.txt", b"ALICE-OWNER-DATA"),
            ("DiskA/Proj/sub/nested.txt", b"NESTED-DATA"),
            ("DiskA/Project/adjacent.txt", b"ADJACENT-SECRET"),
            ("DiskA/Other/private.txt", b"OTHER-SECRET"),
            ("DiskB/bob_file.txt", b"BOB-OWN"),
            ("DiskC/SharedC/c_doc.txt", b"CHARLIE-DOC"),
        ]:
            full = os.path.join(self.storage_dir, rel)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "wb") as f:
                f.write(content)

    def tearDown(self):
        app_config.DATA_DIR = self._orig_cfg["DATA_DIR"]
        app_config.STORAGE_DIR = self._orig_cfg["STORAGE_DIR"]
        app_config.TEMP_DIR = self._orig_cfg["TEMP_DIR"]
        app_config.DB_PATH = self._orig_cfg["DB_PATH"]
        app_db.DB_PATH = self._orig_db_path
        for k, v in self._orig_dev_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _make_jwt(self, user_rec: dict) -> str:
        return create_access_token(
            username=user_rec["username"],
            user_id=user_rec["id"],
            role=user_rec["role"],
            token_version=int(user_rec.get("token_version") or 1),
        )

    def _start_server(self):
        srv = self.dev_server.ThreadedHTTPServer(("127.0.0.1", 0), self.dev_server.NativeBackupHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        return srv, f"http://127.0.0.1:{srv.server_address[1]}"

    def _http_req(self, base_url: str, method: str, path: str, token: str = None, payload=None, raw_body: bytes = None, headers=None):
        req_headers = dict(headers or {})
        if token:
            req_headers["Authorization"] = f"Bearer {token}"
        data = raw_body
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(f"{base_url}{path}", data=data, method=method, headers=req_headers)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as err:
            return err.code, err.headers, err.read()

    def test_01_model_serialization_and_two_way_import_order(self):
        """StorageBrowseFilesResponse preserves can_delete/effective_role/is_share_root & routers import cleanly in both orders."""
        import subprocess

        payload = {
            "current_path": "DiskA/Proj",
            "parent_path": "DiskA",
            "items": [
                {
                    "name": "owner.txt",
                    "relative_path": "DiskA/Proj/owner.txt",
                    "is_dir": False,
                    "size": 16,
                    "mtime": 1700000000.0,
                    "extension": ".txt",
                    "mime_type": "text/plain",
                    "can_delete": False,
                }
            ],
            "total_count": 1,
            "folders_count": 0,
            "files_count": 1,
            "effective_role": "editor",
            "is_share_root": True,
        }
        model_obj = app_models.StorageBrowseFilesResponse(**payload)
        dumped = model_obj.model_dump()
        self.assertEqual(dumped["effective_role"], "editor")
        self.assertIs(dumped["is_share_root"], True)
        self.assertIs(dumped["items"][0]["can_delete"], False)

        for stmt in (
            "import app.routers.storage, app.routers.share",
            "import app.routers.share, app.routers.storage",
        ):
            proc = subprocess.run(
                [sys.executable, "-c", stmt],
                cwd=BACKEND_DIR,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(proc.returncode, 0, f"Import failed for '{stmt}': {proc.stderr}")

    def test_02_share_accounts_non_sensitive_ordering_and_empty_shared_with_me(self):
        """GET /share-accounts excludes caller & secrets sorted ASC; /shared-with-me returns empty [] when unshared."""
        srv, base_url = self._start_server()
        try:
            bob_tok = self._make_jwt(self.bob_rec)
            code, _, body = self._http_req(base_url, "GET", "/api/v1/storage/share-accounts", token=bob_tok)
            self.assertEqual(code, 200)
            accounts = json.loads(body)["accounts"]
            usernames = [a["username"] for a in accounts]
            self.assertEqual(usernames, ["admin", "alice", "charlie"])
            for acc in accounts:
                self.assertEqual(set(acc.keys()), {"id", "username"})

            swm_code, _, swm_body = self._http_req(base_url, "GET", "/api/v1/storage/shared-with-me", token=bob_tok)
            self.assertEqual(swm_code, 200)
            self.assertEqual(json.loads(swm_body), {"items": [], "total": 0})
        finally:
            srv.shutdown()
            srv.server_close()

    def test_03_adjacency_and_highest_role_precedence_with_is_share_root(self):
        """DiskA/Proj share must NOT grant DiskA/Project; multiple ancestor grants pick highest role & exact is_share_root."""
        import app.routers.storage as storage_router

        alice_tok = self._make_jwt(self.alice_rec)
        bob_tok = self._make_jwt(self.bob_rec)
        admin_tok = self._make_jwt(self.admin_rec)

        srv, base_url = self._start_server()
        try:
            # Grant DiskA as viewer (via admin) and DiskA/Proj as administrator (via alice)
            c1, _, _ = self._http_req(
                base_url,
                "POST",
                "/api/v1/storage/account-shares",
                token=admin_tok,
                payload={"target_path": "DiskA", "grantee_username": "bob", "role": "viewer"},
            )
            self.assertEqual(c1, 200)
            c2, _, _ = self._http_req(
                base_url,
                "POST",
                "/api/v1/storage/account-shares",
                token=alice_tok,
                payload={"target_path": "DiskA/Proj", "grantee_username": "bob", "role": "administrator"},
            )
            self.assertEqual(c2, 200)

            # On DiskA/Proj: administrator & is_share_root=True
            p_root, _, b_root = self._http_req(
                base_url, "GET", "/api/v1/storage/browse-files?path=DiskA/Proj", token=bob_tok
            )
            self.assertEqual(p_root, 200)
            j_root = json.loads(b_root)
            self.assertEqual(j_root["effective_role"], "administrator")
            self.assertIs(j_root["is_share_root"], True)

            # On DiskA/Proj/sub: administrator & is_share_root=False
            p_sub, _, b_sub = self._http_req(
                base_url, "GET", "/api/v1/storage/browse-files?path=DiskA/Proj/sub", token=bob_tok
            )
            self.assertEqual(p_sub, 200)
            j_sub = json.loads(b_sub)
            self.assertEqual(j_sub["effective_role"], "administrator")
            self.assertIs(j_sub["is_share_root"], False)

            # Revoke DiskA viewer grant -> DiskA/Project & DiskA/Other must be 403 while DiskA/Proj remains accessible
            shares_list = app_db.list_internal_shares_for_path("DiskA", db_path=self.db_path)
            self.assertEqual(len(shares_list), 1)
            del_c, _, _ = self._http_req(
                base_url, "DELETE", f"/api/v1/storage/account-shares/{shares_list[0]['id']}", token=admin_tok
            )
            self.assertEqual(del_c, 200)

            for adj_path in ("DiskA/Project", "DiskA/Other"):
                adj_c, _, _ = self._http_req(
                    base_url,
                    "GET",
                    f"/api/v1/storage/browse-files?path={urllib.parse.quote(adj_path)}",
                    token=bob_tok,
                )
                self.assertEqual(adj_c, 403, f"Adjacency leak on {adj_path}")

            # Verify FastAPI router resolver directly as well
            perm_adj = storage_router.resolve_effective_path_permission(
                "DiskA/Project/adjacent.txt", self.bob_rec, ["DiskB"], is_admin=False, db_path=self.db_path
            )
            self.assertEqual(perm_adj["level"], "none")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_04_viewer_editor_and_scoped_admin_acls_plus_sech03_isolation(self):
        """Enforce viewer/editor/administrator CRUD, auto-rename (1), recursive delete guard, single-file viewer lock, and SECH-03."""
        alice_tok = self._make_jwt(self.alice_rec)
        bob_tok = self._make_jwt(self.bob_rec)

        srv, base_url = self._start_server()
        try:
            # 1. Single-file share locks role to viewer even if administrator requested
            sf_code, _, sf_body = self._http_req(
                base_url,
                "POST",
                "/api/v1/storage/account-shares",
                token=alice_tok,
                payload={"target_path": "DiskA/Other/private.txt", "grantee_username": "bob", "role": "administrator"},
            )
            self.assertEqual(sf_code, 200)
            self.assertEqual(json.loads(sf_body)["share"]["role"], "viewer")

            # 2. Folder viewer grant on DiskA/Proj
            g_code, _, g_body = self._http_req(
                base_url,
                "POST",
                "/api/v1/storage/account-shares",
                token=alice_tok,
                payload={"target_path": "DiskA/Proj", "grantee_username": "bob", "role": "viewer"},
            )
            self.assertEqual(g_code, 200)
            grant_id = json.loads(g_body)["share"]["id"]

            # Viewer can browse/stream/download, blocked 403 on write/rename/delete/shares
            self.assertEqual(self._http_req(base_url, "GET", "/api/v1/storage/browse-files?path=DiskA/Proj", token=bob_tok)[0], 200)
            self.assertEqual(self._http_req(base_url, "GET", "/api/v1/storage/stream?path=DiskA/Proj/owner.txt", token=bob_tok)[0], 200)
            self.assertEqual(self._http_req(base_url, "GET", "/api/v1/storage/download?path=DiskA/Proj/owner.txt", token=bob_tok)[0], 200)
            self.assertEqual(self._http_req(base_url, "POST", "/api/v1/storage/mkdir", token=bob_tok, payload={"path": "DiskA/Proj/NoDir"})[0], 403)
            self.assertEqual(self._http_req(base_url, "POST", "/api/v1/storage/rename", token=bob_tok, payload={"path": "DiskA/Proj/owner.txt", "new_name": "x.txt"})[0], 403)
            self.assertEqual(self._http_req(base_url, "POST", "/api/v1/storage/delete", token=bob_tok, payload={"path": "DiskA/Proj/owner.txt"})[0], 403)
            self.assertEqual(self._http_req(base_url, "POST", "/api/v1/storage/shares", token=bob_tok, payload={"path": "DiskA/Proj"})[0], 403)

            # 3. Upgrade bob to editor via PATCH
            p_code, _, p_body = self._http_req(
                base_url, "PATCH", f"/api/v1/storage/account-shares/{grant_id}", token=alice_tok, payload={"role": "editor"}
            )
            self.assertEqual(p_code, 200)
            self.assertEqual(json.loads(p_body)["share"]["role"], "editor")

            # Editor upload collides with owner.txt -> auto-renames to owner (1).txt without overwriting
            mp, ct = _build_multipart_body(fields={"path": "DiskA/Proj"}, file_field=("file", "owner.txt", b"BOB-UPLOAD"))
            u_code, _, u_body = self._http_req(
                base_url, "POST", "/api/v1/storage/upload", token=bob_tok, raw_body=mp, headers={"Content-Type": ct}
            )
            self.assertEqual(u_code, 200)
            u_json = json.loads(u_body)
            self.assertTrue(u_json["renamed"])
            self.assertEqual(u_json["saved_name"], "owner (1).txt")
            with open(os.path.join(self.storage_dir, "DiskA/Proj/owner.txt"), "rb") as f:
                self.assertEqual(f.read(), b"ALICE-OWNER-DATA")

            # Editor can mkdir and delete own upload, blocked 403 from deleting owner.txt, rename, or /shares
            self.assertEqual(self._http_req(base_url, "POST", "/api/v1/storage/mkdir", token=bob_tok, payload={"path": "DiskA/Proj/BobFolder"})[0], 200)
            # Alice drops a file inside BobFolder -> Bob cannot delete BobFolder (recursive guard)
            with open(os.path.join(self.storage_dir, "DiskA/Proj/BobFolder/alice_inside.txt"), "wb") as f:
                f.write(b"ALICE")
            self.assertEqual(self._http_req(base_url, "POST", "/api/v1/storage/delete", token=bob_tok, payload={"path": "DiskA/Proj/BobFolder"})[0], 403)
            self.assertEqual(self._http_req(base_url, "POST", "/api/v1/storage/delete", token=bob_tok, payload={"path": "DiskA/Proj/owner.txt"})[0], 403)
            self.assertEqual(self._http_req(base_url, "POST", "/api/v1/storage/delete", token=bob_tok, payload={"path": "DiskA/Proj/owner (1).txt"})[0], 200)
            self.assertEqual(self._http_req(base_url, "POST", "/api/v1/storage/rename", token=bob_tok, payload={"path": "DiskA/Proj/owner.txt", "new_name": "x.txt"})[0], 403)

            # 4. Upgrade bob to administrator (Scoped Folder Admin) via PUT
            put_code, _, put_body = self._http_req(
                base_url, "PUT", f"/api/v1/storage/account-shares/{grant_id}", token=alice_tok, payload={"role": "administrator"}
            )
            self.assertEqual(put_code, 200)
            self.assertEqual(json.loads(put_body)["share"]["role"], "administrator")

            # Scoped Folder Admin can rename & delete descendants inside DiskA/Proj, but NOT DiskA/Proj root itself
            self.assertEqual(self._http_req(base_url, "POST", "/api/v1/storage/rename", token=bob_tok, payload={"path": "DiskA/Proj", "new_name": "Hijacked"})[0], 403)
            self.assertEqual(self._http_req(base_url, "POST", "/api/v1/storage/delete", token=bob_tok, payload={"path": "DiskA/Proj"})[0], 403)
            ren_c, _, _ = self._http_req(
                base_url, "POST", "/api/v1/storage/rename", token=bob_tok, payload={"path": "DiskA/Proj/sub/nested.txt", "new_name": "renamed.txt"}
            )
            self.assertEqual(ren_c, 200)
            self.assertTrue(os.path.exists(os.path.join(self.storage_dir, "DiskA/Proj/sub/renamed.txt")))

            # SECH-03: Scoped Folder Admin remains strictly 403 on all System Admin endpoints
            self.assertEqual(self._http_req(base_url, "POST", "/api/v1/smb/mode", token=bob_tok, payload={"mode": "backend"})[0], 403)
            self.assertEqual(self._http_req(base_url, "GET", "/api/v1/auth/users", token=bob_tok)[0], 403)
            self.assertEqual(self._http_req(base_url, "PUT", "/api/v1/storage/shares/settings", token=bob_tok, payload={"public_base_url": "https://evil.example"})[0], 403)
            self.assertEqual(
                self._http_req(
                    base_url,
                    "POST",
                    "/api/v1/storage/shares",
                    token=bob_tok,
                    payload={"path": "DiskA/Proj", "public_base_url": "https://evil.example"},
                )[0],
                403,
            )
        finally:
            srv.shutdown()
            srv.server_close()

    def test_05_role_ceiling_scoped_admin_public_link_cutoff_and_user_delete_cascade(self):
        """Enforce role ceiling, immediate 403 cutoff of Scoped Admin public links on downgrade, and delete_user_by_id cascade."""
        admin_tok = self._make_jwt(self.admin_rec)
        alice_tok = self._make_jwt(self.alice_rec)
        bob_tok = self._make_jwt(self.bob_rec)
        charlie_tok = self._make_jwt(self.charlie_rec)

        srv, base_url = self._start_server()
        try:
            # Alice grants bob administrator on DiskA/Proj
            g_c, _, g_b = self._http_req(
                base_url,
                "POST",
                "/api/v1/storage/account-shares",
                token=alice_tok,
                payload={"target_path": "DiskA/Proj", "grantee_username": "bob", "role": "administrator"},
            )
            self.assertEqual(g_c, 200)
            grant_id = json.loads(g_b)["share"]["id"]

            # Scoped Admin bob delegates viewer to charlie, but charlie (viewer) cannot grant further (403)
            c_c, _, _ = self._http_req(
                base_url,
                "POST",
                "/api/v1/storage/account-shares",
                token=bob_tok,
                payload={"target_path": "DiskA/Proj", "grantee_username": "charlie", "role": "viewer"},
            )
            self.assertEqual(c_c, 200)
            self.assertEqual(
                self._http_req(
                    base_url,
                    "POST",
                    "/api/v1/storage/account-shares",
                    token=charlie_tok,
                    payload={"target_path": "DiskA/Proj", "grantee_username": "bob", "role": "viewer"},
                )[0],
                403,
            )

            # Scoped Admin bob creates a public link on DiskA/Proj -> active 200
            ps_c, _, ps_b = self._http_req(
                base_url, "POST", "/api/v1/storage/shares", token=bob_tok, payload={"path": "DiskA/Proj", "role": "viewer"}
            )
            self.assertEqual(ps_c, 200)
            pub_token = json.loads(ps_b)["share"]["token"]
            self.assertEqual(self._http_req(base_url, "GET", f"/api/v1/share/{pub_token}/meta")[0], 200)

            # Alice downgrades bob to editor -> bob's public link immediately fails closed with 403!
            self.assertEqual(
                self._http_req(base_url, "PATCH", f"/api/v1/storage/account-shares/{grant_id}", token=alice_tok, payload={"role": "editor"})[0],
                200,
            )
            self.assertEqual(self._http_req(base_url, "GET", f"/api/v1/share/{pub_token}/meta")[0], 403)

            # Charlie grants DiskC/SharedC to bob; deleting charlie via DELETE /api/v1/auth/users/{id} cascades internal_shares
            self.assertEqual(
                self._http_req(
                    base_url,
                    "POST",
                    "/api/v1/storage/account-shares",
                    token=charlie_tok,
                    payload={"target_path": "DiskC/SharedC", "grantee_username": "bob", "role": "editor"},
                )[0],
                200,
            )
            del_charlie_c, _, _ = self._http_req(
                base_url, "DELETE", f"/api/v1/auth/users/{self.charlie_rec['id']}", token=admin_tok
            )
            self.assertEqual(del_charlie_c, 200)
            self.assertEqual(app_db.list_internal_shares_for_path("DiskC/SharedC", db_path=self.db_path), [])
            self.assertEqual(
                self._http_req(base_url, "GET", "/api/v1/storage/browse-files?path=DiskC/SharedC", token=bob_tok)[0],
                403,
            )

            # Deleting bob cascades remaining internal_shares where bob is grantee
            del_bob_c, _, _ = self._http_req(
                base_url, "DELETE", f"/api/v1/auth/users/{self.bob_rec['id']}", token=admin_tok
            )
            self.assertEqual(del_bob_c, 200)
            self.assertEqual(app_db.list_internal_shares_for_grantee(self.bob_rec["id"], db_path=self.db_path), [])
        finally:
            srv.shutdown()
            srv.server_close()


class TestPdfAndStaticAssets(unittest.TestCase):
    """SHRL-05: Self-hosted PDF.js / uqr static assets, ?inline=1 PDF framing, dangerous-extension sandbox & 206/0-byte streaming."""

    def setUp(self):
        import dev_server

        self.dev_server = dev_server
        self.temp_dir = tempfile.mkdtemp(prefix="myserver_phase12_shrl05_")
        self.data_dir = os.path.join(self.temp_dir, "data")
        self.storage_dir = os.path.join(self.temp_dir, "storage")
        self.temp_upload_dir = os.path.join(self.temp_dir, "temp")
        self.db_path = os.path.join(self.data_dir, "backup_meta.db")
        os.makedirs(self.data_dir, exist_ok=True)
        os.makedirs(self.storage_dir, exist_ok=True)
        os.makedirs(self.temp_upload_dir, exist_ok=True)

        self._orig_cfg = {
            "DATA_DIR": app_config.DATA_DIR,
            "STORAGE_DIR": app_config.STORAGE_DIR,
            "TEMP_DIR": app_config.TEMP_DIR,
            "DB_PATH": app_config.DB_PATH,
        }
        self._orig_db_path = app_db.DB_PATH
        self._orig_dev_env = {
            k: os.environ.get(k)
            for k in ("MYSERVER_DATA_DIR", "MYSERVER_STORAGE_DIR", "MYSERVER_TEMP_DIR", "MYSERVER_DB_PATH")
        }

        app_config.DATA_DIR = self.data_dir
        app_config.STORAGE_DIR = self.storage_dir
        app_config.TEMP_DIR = self.temp_upload_dir
        app_config.DB_PATH = self.db_path
        app_db.DB_PATH = self.db_path
        os.environ["MYSERVER_DATA_DIR"] = self.data_dir
        os.environ["MYSERVER_STORAGE_DIR"] = self.storage_dir
        os.environ["MYSERVER_TEMP_DIR"] = self.temp_upload_dir
        os.environ["MYSERVER_DB_PATH"] = self.db_path

        app_db.init_db(self.db_path)
        self.alice_rec = app_db.create_or_update_user(
            "alice", "AliceSecret!123", role="user", allowed_disks=["DiskA"], db_path=self.db_path
        )

        self.pdf_bytes = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"
        self.range_payload = b"".join(f"CHUNK-{i:04d}-".encode("ascii") for i in range(512))
        files_to_seed = [
            ("DiskA/Docs/sample.pdf", self.pdf_bytes),
            ("DiskA/Docs/xss.svg", b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>"),
            ("DiskA/Docs/page.html", b"<html><body><script>alert(1)</script></body></html>"),
            ("DiskA/Docs/empty.mp4", b""),
            ("DiskA/Docs/video.bin", self.range_payload),
        ]
        for rel, content in files_to_seed:
            full = os.path.join(self.storage_dir, rel)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "wb") as f:
                f.write(content)

    def tearDown(self):
        app_config.DATA_DIR = self._orig_cfg["DATA_DIR"]
        app_config.STORAGE_DIR = self._orig_cfg["STORAGE_DIR"]
        app_config.TEMP_DIR = self._orig_cfg["TEMP_DIR"]
        app_config.DB_PATH = self._orig_cfg["DB_PATH"]
        app_db.DB_PATH = self._orig_db_path
        for k, v in self._orig_dev_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _make_jwt(self, user_rec: dict) -> str:
        return create_access_token(
            username=user_rec["username"],
            user_id=user_rec["id"],
            role=user_rec["role"],
            token_version=int(user_rec.get("token_version") or 1),
        )

    def _start_server(self):
        srv = self.dev_server.ThreadedHTTPServer(("127.0.0.1", 0), self.dev_server.NativeBackupHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        return srv, f"http://127.0.0.1:{srv.server_address[1]}"

    def _http_req(self, base_url: str, method: str, path: str, token: str = None, headers: dict = None):
        req_headers = dict(headers or {})
        if token:
            req_headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(f"{base_url}{path}", method=method, headers=req_headers)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as err:
            return err.code, err.headers, err.read()

    def test_01_static_pdfjs_and_vendor_mime_and_traversal(self):
        """Self-hosted /static/pdfjs/* and /static/vendor/* serve JS MIME + nosniff and reject traversal."""
        import http.client
        from app.services.smb_manager import resolve_static_bundle_asset

        # Static helper unit verification
        for subdir, filename in [
            ("pdfjs", "pdf.min.mjs"),
            ("pdfjs", "pdf.worker.min.mjs"),
            ("vendor", "uqr.mjs"),
        ]:
            candidate, media_type = resolve_static_bundle_asset(subdir, filename)
            self.assertTrue(media_type.startswith("application/javascript"))
            self.assertGreater(os.path.getsize(candidate), 1024)

        for bad_path in ("../config.py", "..\\config.py"):
            with self.assertRaises(PermissionError):
                resolve_static_bundle_asset("pdfjs", bad_path)

        for missing_path in ("missing.mjs", ""):
            with self.assertRaises(FileNotFoundError):
                resolve_static_bundle_asset("pdfjs", missing_path)

        # Live dev_server.py HTTP verification (unauthenticated)
        srv, base_url = self._start_server()
        try:
            for url_path in (
                "/static/pdfjs/pdf.min.mjs",
                "/static/pdfjs/pdf.worker.min.mjs",
                "/static/vendor/uqr.mjs",
            ):
                code, hdrs, body = self._http_req(base_url, "GET", url_path)
                self.assertEqual(code, 200, f"Expected 200 for {url_path}")
                self.assertTrue(
                    (hdrs.get("Content-Type") or "").startswith("application/javascript"),
                    f"Unexpected Content-Type for {url_path}: {hdrs.get('Content-Type')}",
                )
                self.assertEqual(hdrs.get("X-Content-Type-Options"), "nosniff")
                self.assertGreater(len(body), 1024)

            # Use raw HTTPConnection so urllib doesn't normalize /../ before sending
            parsed = urllib.parse.urlparse(base_url)
            for raw_bad in (
                "/static/pdfjs/../config.py",
                "/static/pdfjs/%2e%2e/config.py",
                "/static/vendor/../../app/config.py",
                "/static/pdfjs/does-not-exist.mjs",
            ):
                conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=10)
                conn.request("GET", raw_bad)
                r = conn.getresponse()
                r.read()
                conn.close()
                self.assertIn(r.status, (403, 404), f"Expected 403/404 for {raw_bad}, got {r.status}")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_02_inline_pdf_framing_vs_dangerous_extensions(self):
        """?inline=1 emits inline & omits sandbox ONLY for .pdf; dangerous extensions stay attachment + sandbox."""
        from app.services.smb_manager import DANGEROUS_INLINE_STREAM_EXTENSIONS, build_stream_security_headers
        from app.routers.storage import stream_file_range

        # Unit check across all DANGEROUS_INLINE_STREAM_EXTENSIONS
        for ext in sorted(DANGEROUS_INLINE_STREAM_EXTENSIONS):
            hdrs = build_stream_security_headers(f"/tmp/evil{ext}", inline=True)
            self.assertEqual(hdrs.get("X-Content-Type-Options"), "nosniff")
            self.assertEqual(hdrs.get("Content-Security-Policy"), "default-src 'none'; sandbox")
            self.assertTrue(
                hdrs.get("Content-Disposition", "").startswith("attachment;"),
                f"Expected attachment for {ext} even with inline=True",
            )

        pdf_inline_hdrs = build_stream_security_headers("/tmp/report.pdf", inline=True)
        self.assertEqual(pdf_inline_hdrs.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(pdf_inline_hdrs.get("Content-Disposition"), 'inline; filename="report.pdf"')
        self.assertNotIn("sandbox", pdf_inline_hdrs.get("Content-Security-Policy", ""))

        pdf_default_hdrs = build_stream_security_headers("/tmp/report.pdf", inline=False)
        self.assertEqual(pdf_default_hdrs.get("Content-Security-Policy"), "default-src 'none'; sandbox")

        # FastAPI stream_file_range verification
        def _hdr(h_map, key):
            return {k.lower(): v for k, v in dict(h_map).items()}.get(key.lower())

        pdf_abs = os.path.join(self.storage_dir, "DiskA/Docs/sample.pdf")
        svg_abs = os.path.join(self.storage_dir, "DiskA/Docs/xss.svg")
        r_pdf = stream_file_range(pdf_abs, inline=True)
        self.assertEqual(_hdr(r_pdf.headers, "content-disposition"), 'inline; filename="sample.pdf"')
        self.assertNotIn("sandbox", _hdr(r_pdf.headers, "content-security-policy") or "")

        r_svg = stream_file_range(svg_abs, inline=True)
        self.assertTrue((_hdr(r_svg.headers, "content-disposition") or "").startswith("attachment;"))
        self.assertEqual(_hdr(r_svg.headers, "content-security-policy"), "default-src 'none'; sandbox")

        # Create public shares for PDF and folder containing HTML/SVG
        pdf_share = app_db.create_public_share(
            owner_username="alice", target_path="DiskA/Docs/sample.pdf", is_dir=False, role="viewer", db_path=self.db_path
        )
        folder_share = app_db.create_public_share(
            owner_username="alice", target_path="DiskA/Docs", is_dir=True, role="viewer", db_path=self.db_path
        )

        srv, base_url = self._start_server()
        try:
            alice_tok = self._make_jwt(self.alice_rec)

            # Storage stream PDF with ?inline=1 vs without
            c1, h1, b1 = self._http_req(
                base_url, "GET", "/api/v1/storage/stream?path=DiskA/Docs/sample.pdf&inline=1", token=alice_tok
            )
            self.assertEqual(c1, 200)
            self.assertEqual(b1, self.pdf_bytes)
            self.assertEqual(h1.get("Content-Disposition"), 'inline; filename="sample.pdf"')
            self.assertEqual(h1.get("X-Content-Type-Options"), "nosniff")
            self.assertNotIn("sandbox", h1.get("Content-Security-Policy") or "")

            c0, h0, _ = self._http_req(
                base_url, "GET", "/api/v1/storage/stream?path=DiskA/Docs/sample.pdf", token=alice_tok
            )
            self.assertEqual(c0, 200)
            self.assertEqual(h0.get("Content-Security-Policy"), "default-src 'none'; sandbox")

            # Storage stream SVG with ?inline=1 must stay attachment + sandbox
            cs, hs, _ = self._http_req(
                base_url, "GET", "/api/v1/storage/stream?path=DiskA/Docs/xss.svg&inline=1", token=alice_tok
            )
            self.assertEqual(cs, 200)
            self.assertTrue((hs.get("Content-Disposition") or "").startswith("attachment;"))
            self.assertEqual(hs.get("Content-Security-Policy"), "default-src 'none'; sandbox")

            # Public share stream PDF with ?inline=1
            csp, hsp, bsp = self._http_req(base_url, "GET", f"/api/v1/share/{pdf_share['token']}/stream?inline=1")
            self.assertEqual(csp, 200)
            self.assertEqual(bsp, self.pdf_bytes)
            self.assertEqual(hsp.get("Content-Disposition"), 'inline; filename="sample.pdf"')
            self.assertNotIn("sandbox", hsp.get("Content-Security-Policy") or "")

            # Public share stream HTML with ?inline=1 must stay attachment + sandbox
            csh, hsh, _ = self._http_req(
                base_url, "GET", f"/api/v1/share/{folder_share['token']}/stream?subpath=page.html&inline=1"
            )
            self.assertEqual(csh, 200)
            self.assertTrue((hsh.get("Content-Disposition") or "").startswith("attachment;"))
            self.assertEqual(hsh.get("Content-Security-Policy"), "default-src 'none'; sandbox")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_03_zero_byte_range_and_concurrent_206_reads(self):
        """SHRL-05 empty & concurrency: 0-byte returns 200/416 and concurrent 206 byte-ranges return exact slices."""
        from app.routers.storage import stream_file_range

        def _hdr(h_map, key):
            return {k.lower(): v for k, v in dict(h_map).items()}.get(key.lower())

        empty_abs = os.path.join(self.storage_dir, "DiskA/Docs/empty.mp4")
        r_200 = stream_file_range(empty_abs)
        self.assertEqual(r_200.status_code, 200)
        self.assertEqual(_hdr(r_200.headers, "content-length"), "0")

        r_416 = stream_file_range(empty_abs, range_header="bytes=0-10")
        self.assertEqual(r_416.status_code, 416)
        self.assertEqual(_hdr(r_416.headers, "content-range"), "bytes */0")

        empty_share = app_db.create_public_share(
            owner_username="alice", target_path="DiskA/Docs/empty.mp4", is_dir=False, role="viewer", db_path=self.db_path
        )

        srv, base_url = self._start_server()
        try:
            alice_tok = self._make_jwt(self.alice_rec)

            # Live 0-byte without Range -> 200 Content-Length: 0
            c200, h200, b200 = self._http_req(
                base_url, "GET", "/api/v1/storage/stream?path=DiskA/Docs/empty.mp4", token=alice_tok
            )
            self.assertEqual(c200, 200)
            self.assertEqual(h200.get("Content-Length"), "0")
            self.assertEqual(b200, b"")

            # Live 0-byte with Range -> 416 Content-Range: bytes */0 (storage + share)
            c416, h416, _ = self._http_req(
                base_url,
                "GET",
                "/api/v1/storage/stream?path=DiskA/Docs/empty.mp4",
                token=alice_tok,
                headers={"Range": "bytes=0-0"},
            )
            self.assertEqual(c416, 416)
            self.assertEqual(h416.get("Content-Range"), "bytes */0")

            cs416, hs416, _ = self._http_req(
                base_url,
                "GET",
                f"/api/v1/share/{empty_share['token']}/stream",
                headers={"Range": "bytes=0-0"},
            )
            self.assertEqual(cs416, 416)
            self.assertEqual(hs416.get("Content-Range"), "bytes */0")

            # Concurrent HTTP 206 byte-range reads across 8 threads
            slices = [(0, 127), (128, 399), (400, 1023), (1024, 2047), (2048, 3071), (3072, 4095), (500, 1499), (1500, 2999)]
            errors = []

            def _worker(start_pos, end_pos):
                try:
                    code, hdrs, body = self._http_req(
                        base_url,
                        "GET",
                        "/api/v1/storage/stream?path=DiskA/Docs/video.bin",
                        token=alice_tok,
                        headers={"Range": f"bytes={start_pos}-{end_pos}"},
                    )
                    if code != 206:
                        errors.append(f"Expected 206 for {start_pos}-{end_pos}, got {code}")
                        return
                    expected = self.range_payload[start_pos : end_pos + 1]
                    if body != expected:
                        errors.append(f"Slice mismatch for {start_pos}-{end_pos}")
                except Exception as exc:
                    errors.append(str(exc))

            threads = [threading.Thread(target=_worker, args=(s, e)) for s, e in slices]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10)
            self.assertEqual(errors, [])
        finally:
            srv.shutdown()
            srv.server_close()


class TestPublicSharePageUI(unittest.TestCase):
    """SHRL-04 / SHRL-05 / T-12-15 / T-12-16: Public /s/{token} Setup Wizard UI, DOM/JS safety, PDF.js, Lightbox & Editor UX."""

    def setUp(self):
        import dev_server

        self.dev_server = dev_server
        self.temp_dir = tempfile.mkdtemp(prefix="myserver_phase12_ui_")
        self.data_dir = os.path.join(self.temp_dir, "data")
        self.storage_dir = os.path.join(self.temp_dir, "storage")
        os.makedirs(self.data_dir, exist_ok=True)
        os.makedirs(os.path.join(self.storage_dir, "DiskA", "Collab"), exist_ok=True)
        with open(os.path.join(self.storage_dir, "DiskA", "Collab", "doc.pdf"), "wb") as f:
            f.write(b"%PDF-1.4\n%test\n")

        self.db_path = os.path.join(self.data_dir, "myserver.db")
        self._orig_db = app_config.DB_PATH
        self._orig_db_mod = app_db.DB_PATH
        self._orig_data = app_config.DATA_DIR
        self._orig_storage = app_config.STORAGE_DIR
        self._orig_dev_db = dev_server.DB_PATH
        self._orig_dev_data = dev_server.DATA_DIR
        self._orig_dev_storage = dev_server.STORAGE_DIR
        app_config.DB_PATH = self.db_path
        app_db.DB_PATH = self.db_path
        app_config.DATA_DIR = self.data_dir
        app_config.STORAGE_DIR = self.storage_dir
        dev_server.DB_PATH = self.db_path
        dev_server.DATA_DIR = self.data_dir
        dev_server.STORAGE_DIR = self.storage_dir

        app_db.init_db(db_path=self.db_path)
        app_db.create_or_update_user("alice", password="AlicePass!123", role="admin", allowed_disks=["DiskA"], db_path=self.db_path)

    def tearDown(self):
        app_config.DB_PATH = self._orig_db
        app_db.DB_PATH = self._orig_db_mod
        app_config.DATA_DIR = self._orig_data
        app_config.STORAGE_DIR = self._orig_storage
        self.dev_server.DB_PATH = self._orig_dev_db
        self.dev_server.DATA_DIR = self._orig_dev_data
        self.dev_server.STORAGE_DIR = self._orig_dev_storage
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _assert_valid_html_and_js(self, html_text: str):
        import re
        import subprocess
        from html.parser import HTMLParser

        self.assertIsNone(re.search(r"<script\b[^>]*\bsrc=", html_text, re.I))
        self.assertIsNone(re.search(r"\bon\w+\s*=[^\n>]*JSON\.stringify", html_text))
        self.assertNotIn("docs.google.com/viewer", html_text)
        self.assertNotIn("user-scalable=no", html_text)

        class _IdParser(HTMLParser):
            def __init__(self):
                super().__init__()
                self.ids = []

            def handle_starttag(self, tag, attrs):
                attr_map = dict(attrs)
                if "id" in attr_map:
                    self.ids.append(attr_map["id"])

        parser = _IdParser()
        parser.feed(html_text)
        self.assertEqual(len(parser.ids), len(set(parser.ids)), "Duplicate DOM IDs found")
        refs = set(re.findall(r"document\.getElementById\(['\"]([^'\"]+)['\"]\)", html_text))
        missing = refs - set(parser.ids)
        self.assertEqual(missing, set(), f"Missing DOM IDs referenced by JS: {missing}")

        m = re.search(r"<script>([\s\S]*?)</script>\s*</body>", html_text)
        self.assertIsNotNone(m)
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as tmp:
            tmp.write(m.group(1))
            tmp_path = tmp.name
        try:
            res = subprocess.run(["node", "--check", tmp_path], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)
        finally:
            os.unlink(tmp_path)

    def test_01_render_200_404_410_tokens_and_js_invariants(self):
        import app.routers.share as share_router

        for code, sh in [
            (404, None),
            (410, {"token": "tok_exp"}),
        ]:
            err_html = share_router.render_public_share_viewer_html(sh, status_code=code)
            self._assert_valid_html_and_js(err_html)
            self.assertIn("#0B0E09", err_html)
            self.assertIn("#7BC504", err_html)
            self.assertIn('[data-theme="light"]', err_html)
            self.assertIn("#46720C", err_html)
            self.assertIn("localStorage.myserver_theme", err_html)
            self.assertIn("localStorage.myserver_lang", err_html)

        editor_html = share_router.render_public_share_viewer_html(
            {
                "token": "tok_ed",
                "label": "Collab Folder",
                "is_dir": True,
                "role": "editor",
                "max_upload_bytes": 100 * 1024 * 1024,
                "password_protected": False,
                "expires_at": None,
                "download_count": 3,
            },
            status_code=200,
        )
        self._assert_valid_html_and_js(editor_html)
        for token_marker in [
            "#0B0E09",
            "#7BC504",
            '[data-theme="light"]',
            "#46720C",
            "localStorage.myserver_theme",
            "localStorage.myserver_lang",
            "height: 52px;",
            "mobileEditorFab",
            "actionSheetBackdrop",
            "100dvh",
            "#080A06",
            "playsInline",
            '/static/pdfjs/pdf.min.mjs',
            "inline=1",
            "Open in New Tab",
            "btnSharePrimaryDownload",
            "sharePreviewStage",
            "can_delete",
            "max_upload_bytes",
            "/upload",
            "/mkdir",
            "/delete",
        ]:
            self.assertIn(token_marker, editor_html)

        single_html = share_router.render_public_share_viewer_html(
            {
                "token": "tok_file",
                "label": "doc.pdf",
                "is_dir": False,
                "role": "editor",
                "password_protected": False,
                "expires_at": None,
                "download_count": 0,
            },
            status_code=200,
        )
        self._assert_valid_html_and_js(single_html)
        self.assertIn('INIT_ROLE = "viewer"', single_html)
        self.assertIn("INIT_IS_DIR = false", single_html)

    def test_02_live_dev_server_public_share_xss_and_410_parity(self):
        xss_share = app_db.create_public_share(
            owner_username="alice",
            target_path="DiskA/Collab",
            is_dir=True,
            role="editor",
            max_upload_bytes=50 * 1024 * 1024,
            label='<img src=x onerror=alert(1)>Collab',
            db_path=self.db_path,
        )
        expired_share = app_db.create_public_share(
            owner_username="alice",
            target_path="DiskA/Collab/doc.pdf",
            is_dir=False,
            expires_at=(datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0) - timedelta(hours=1)).isoformat() + "Z",
            db_path=self.db_path,
        )

        srv = self.dev_server.ThreadedHTTPServer(("127.0.0.1", 0), self.dev_server.NativeBackupHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/s/{xss_share['token']}", timeout=5) as r:
                self.assertEqual(r.status, 200)
                body = r.read().decode("utf-8")
            self._assert_valid_html_and_js(body)
            self.assertNotIn("<img src=x onerror=alert(1)>", body)
            self.assertIn("&lt;img src=x onerror=alert(1)&gt;", body)
            self.assertIn("Max 50 MB", body)

            with self.assertRaises(urllib.error.HTTPError) as ctx_410:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/s/{expired_share['token']}", timeout=5)
            self.assertEqual(ctx_410.exception.code, 410)
            body_410 = ctx_410.exception.read().decode("utf-8")
            self._assert_valid_html_and_js(body_410)
            self.assertIn("Tautan Kedaluwarsa", body_410)
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
