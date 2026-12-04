"""
Unit & Integration Tests for MyServer Backend Public Share Link Engine (SHL-01, SHL-02).
Covers SQLite public_shares schema & helpers, Pydantic/stdlib models, JWT-protected
/api/v1/storage/shares* management routes, unauthenticated /s/{token} & /api/v1/share/{token}/*
endpoints, and 1:1 live HTTP parity on dev_server.py.
"""

import ast
import io
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import app.config as app_config
import app.database as app_db
import app.models as app_models
from app.auth import create_access_token, HTTPException


def _consume_streaming_body(resp) -> bytes:
    """Helper to consume either FastAPI StreamingResponse or _FallbackResponse body."""
    content = getattr(resp, "content", None)
    if isinstance(content, (bytes, bytearray)):
        return bytes(content)
    if isinstance(content, str):
        return content.encode("utf-8")
    if content is not None and hasattr(content, "__iter__"):
        chunks = []
        for ch in content:
            chunks.append(ch.encode("utf-8") if isinstance(ch, str) else bytes(ch))
        return b"".join(chunks)
    body_iter = getattr(resp, "body_iterator", None)
    if body_iter is not None:
        chunks = []
        for ch in body_iter:
            chunks.append(ch.encode("utf-8") if isinstance(ch, str) else bytes(ch))
        return b"".join(chunks)
    body = getattr(resp, "body", b"")
    return body.encode("utf-8") if isinstance(body, str) else bytes(body or b"")


class TestTask1PublicSharesDatabaseAndModels(unittest.TestCase):
    """Task 1 (Tracer): SQLite public_shares table, CRUD/token/password/expiry helpers, and models."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="myserver_pubshare_db_")
        self.db_path = os.path.join(self.temp_dir, "backup_meta.db")
        self._orig_cfg_db = app_config.DB_PATH
        self._orig_db_path = app_db.DB_PATH
        app_config.DB_PATH = self.db_path
        app_db.DB_PATH = self.db_path
        app_db.init_db(self.db_path)

    def tearDown(self):
        app_config.DB_PATH = self._orig_cfg_db
        app_db.DB_PATH = self._orig_db_path
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_01_public_shares_table_schema_and_indices(self):
        """SHL-01 / D-01.1: init_db creates public_shares with all 13 columns and required indices."""
        with app_db.get_db(self.db_path) as conn:
            cols = [r["name"] for r in conn.execute("PRAGMA table_info(public_shares)").fetchall()]
            expected_cols = [
                "token",
                "owner_user_id",
                "owner_username",
                "target_path",
                "is_dir",
                "label",
                "expires_at",
                "password_hash",
                "revoked",
                "download_count",
                "created_at",
                "role",
                "max_upload_bytes",
            ]
            self.assertEqual(cols, expected_cols)

            indices = {
                r["name"]
                for r in conn.execute("PRAGMA index_list(public_shares)").fetchall()
            }
            self.assertIn("idx_public_shares_owner", indices)
            self.assertIn("idx_public_shares_path", indices)

    def test_02_token_entropy_pbkdf2_password_and_models(self):
        """SHL-01 / D-01.1 / T-06-01: 24-char URL-safe token, PBKDF2 password hash hiding, and model shims."""
        tok = app_db.generate_share_token()
        self.assertGreaterEqual(len(tok), 22)
        self.assertRegex(tok, r"^[A-Za-z0-9_-]{22,64}$")

        created = app_db.create_public_share(
            owner_username="member_1",
            owner_user_id=7,
            target_path="Media/Video Clip.mp4",
            is_dir=False,
            label="Video Clip.mp4",
            password="ShareSecret!2026",
            db_path=self.db_path,
        )
        self.assertEqual(created["owner_username"], "member_1")
        self.assertEqual(created["owner_user_id"], 7)
        self.assertEqual(created["target_path"], "Media/Video Clip.mp4")
        self.assertFalse(created["is_dir"])
        self.assertTrue(created["password_protected"])
        self.assertNotIn("password_hash", created)
        self.assertEqual(created["status"], "active")
        self.assertEqual(created["download_count"], 0)
        self.assertEqual(created["share_path"], f"/s/{created['token']}")

        pub_rec = app_db.get_public_share(created["token"], db_path=self.db_path, include_secret=False)
        self.assertIsNotNone(pub_rec)
        self.assertNotIn("password_hash", pub_rec)

        sec_rec = app_db.get_public_share(created["token"], db_path=self.db_path, include_secret=True)
        self.assertIsNotNone(sec_rec)
        self.assertIn("password_hash", sec_rec)
        self.assertTrue(app_db.verify_password("ShareSecret!2026", sec_rec["password_hash"]))
        self.assertFalse(app_db.verify_password("WrongPass", sec_rec["password_hash"]))

        # Verify request models in app.models
        create_req = app_models.PublicShareCreateRequest(
            path="Media/Video Clip.mp4",
            label="Clip",
            expires_in_hours=24,
            password="pw",
            public_base_url="https://nas.example.com",
        )
        self.assertEqual(create_req.path, "Media/Video Clip.mp4")
        self.assertEqual(create_req.expires_in_hours, 24)
        settings_req = app_models.PublicShareSettingsRequest(public_base_url="https://nas.example.com")
        self.assertEqual(settings_req.public_base_url, "https://nas.example.com")
        auth_req = app_models.PublicShareAuthRequest(password="pw")
        self.assertEqual(auth_req.password, "pw")

    def test_03_public_base_url_normalization_and_validation(self):
        """SHL-01 / D-01.2 / T-06-04: set_public_base_url normalizes trailing slash and rejects unsafe schemes."""
        self.assertEqual(app_db.get_public_base_url(self.db_path), "")
        clean = app_db.set_public_base_url("  https://nas.example.com///  ", db_path=self.db_path)
        self.assertEqual(clean, "https://nas.example.com")
        self.assertEqual(app_db.get_public_base_url(self.db_path), "https://nas.example.com")

        share = app_db.create_public_share(
            owner_username="admin",
            target_path="Media/photo.jpg",
            is_dir=False,
            db_path=self.db_path,
        )
        self.assertEqual(share["public_base_url"], "https://nas.example.com")
        self.assertEqual(share["share_url"], f"https://nas.example.com/s/{share['token']}")

        for bad_url in (
            "javascript:alert(1)",
            "ftp://nas.example.com",
            "https://nas.example.com/<script>",
            'https://nas.example.com/"quote"',
            "https://nas.example.com/with space",
        ):
            with self.assertRaises(ValueError):
                app_db.set_public_base_url(bad_url, db_path=self.db_path)

        # Empty string clears public_base_url back to relative /s/<token>
        self.assertEqual(app_db.set_public_base_url("", db_path=self.db_path), "")
        reloaded = app_db.get_public_share(share["token"], db_path=self.db_path)
        self.assertEqual(reloaded["share_url"], f"/s/{share['token']}")

    def test_04_expiry_revocation_ownership_and_download_counter(self):
        """SHL-01 / D-01.1 / D-01.3: is_share_expired, owner vs admin revocation, and atomic download_count."""
        self.assertFalse(app_db.is_share_expired(None))
        self.assertFalse(app_db.is_share_expired(""))

        now_utc = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
        future_iso = (now_utc + timedelta(hours=2)).isoformat() + "Z"
        past_iso = (now_utc - timedelta(hours=2)).isoformat() + "Z"
        self.assertFalse(app_db.is_share_expired(future_iso))
        self.assertTrue(app_db.is_share_expired(past_iso))
        self.assertTrue(app_db.is_share_expired("not-a-valid-timestamp"))

        active_share = app_db.create_public_share(
            owner_username="alice",
            target_path="DiskA/report.pdf",
            expires_at=future_iso,
            db_path=self.db_path,
        )
        expired_share = app_db.create_public_share(
            owner_username="bob",
            target_path="DiskB/old.pdf",
            expires_at=past_iso,
            db_path=self.db_path,
        )
        self.assertEqual(active_share["status"], "active")
        self.assertFalse(active_share["is_expired"])
        self.assertEqual(expired_share["status"], "expired")
        self.assertTrue(expired_share["is_expired"])

        # List filtering: alice sees only her own shares; admin sees all
        alice_list = app_db.list_public_shares(owner_username="alice", is_admin=False, db_path=self.db_path)
        self.assertEqual([s["token"] for s in alice_list], [active_share["token"]])
        admin_list = app_db.list_public_shares(owner_username="admin", is_admin=True, db_path=self.db_path)
        self.assertEqual({s["token"] for s in admin_list}, {active_share["token"], expired_share["token"]})

        # Download counter increment
        self.assertEqual(app_db.increment_share_download_count(active_share["token"], db_path=self.db_path), 1)
        self.assertEqual(app_db.increment_share_download_count(active_share["token"], db_path=self.db_path), 2)
        self.assertEqual(
            app_db.get_public_share(active_share["token"], db_path=self.db_path)["download_count"],
            2,
        )

        # Revocation ACL: bob cannot revoke alice's share
        ok_bob, reason_bob = app_db.revoke_public_share(
            active_share["token"], requester_username="bob", is_admin=False, db_path=self.db_path
        )
        self.assertFalse(ok_bob)
        self.assertEqual(reason_bob, "forbidden")

        # Unknown token returns not_found
        ok_missing, reason_missing = app_db.revoke_public_share(
            "nonexistent_token_1234567890", requester_username="alice", is_admin=False, db_path=self.db_path
        )
        self.assertFalse(ok_missing)
        self.assertEqual(reason_missing, "not_found")

        # Owner can revoke own share
        ok_alice, reason_alice = app_db.revoke_public_share(
            active_share["token"], requester_username="alice", is_admin=False, db_path=self.db_path
        )
        self.assertTrue(ok_alice)
        self.assertEqual(reason_alice, "revoked")
        after_rev = app_db.get_public_share(active_share["token"], db_path=self.db_path)
        self.assertTrue(after_rev["revoked"])
        self.assertEqual(after_rev["status"], "revoked")

        # Admin can revoke any user's share
        ok_admin, reason_admin = app_db.revoke_public_share(
            expired_share["token"], requester_username="ops_admin", is_admin=True, db_path=self.db_path
        )
        self.assertTrue(ok_admin)
        self.assertEqual(reason_admin, "revoked")


class TestTask2PublicSharesRoutersAndDevServerHTTP(unittest.TestCase):
    """Task 2: JWT share management in storage.py, public share router in share.py, and dev_server.py parity."""

    def setUp(self):
        import dev_server

        self.dev_server = dev_server
        self.temp_dir = tempfile.mkdtemp(prefix="myserver_pubshare_http_")
        self.data_dir = os.path.join(self.temp_dir, "data")
        self.storage_dir = os.path.join(self.temp_dir, "storage")
        self.db_path = os.path.join(self.data_dir, "backup_meta.db")
        os.makedirs(self.data_dir, exist_ok=True)
        os.makedirs(self.storage_dir, exist_ok=True)

        # Create DiskA (allowed for alice) and DiskB (admin/bob only)
        os.makedirs(os.path.join(self.storage_dir, "DiskA", "Docs", "SubFolder"), exist_ok=True)
        os.makedirs(os.path.join(self.storage_dir, "DiskB"), exist_ok=True)

        with open(os.path.join(self.storage_dir, "DiskA", "video.mp4"), "wb") as f:
            f.write(b"0123456789ABCDEF-VIDEO-BYTES")
        with open(os.path.join(self.storage_dir, "DiskA", "Docs", "readme.txt"), "w", encoding="utf-8") as f:
            f.write("Halo dari folder Docs!\nBaris kedua.")
        with open(os.path.join(self.storage_dir, "DiskA", "Docs", "SubFolder", "clip.mp4"), "wb") as f:
            f.write(b"MP4DATA-SUBFOLDER-9876543210")
        with open(os.path.join(self.storage_dir, "DiskB", "secret.txt"), "w", encoding="utf-8") as f:
            f.write("Top secret di DiskB")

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

    def test_01_storage_shares_jwt_acl_and_ast_invariant(self):
        """SHL-01 / D-01.3 / T-06-02: storage.py /shares* enforce Depends(get_current_user) and allowed_disks ACL."""
        import app.routers.storage as storage_router

        # 1. Verify AST invariant in storage.py and share.router registration in main.py
        storage_path = os.path.join(BACKEND_DIR, "app", "routers", "storage.py")
        with open(storage_path, "r", encoding="utf-8") as f:
            tree = ast.parse(f.read(), filename=storage_path)

        unprotected_funcs = []
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.decorator_list:
                if not any("router." in ast.unparse(d) for d in node.decorator_list):
                    continue
                defaults_src = [ast.unparse(d) for d in node.args.defaults]
                if not any("Depends(get_current_user)" in ds for ds in defaults_src):
                    unprotected_funcs.append(node.name)
        self.assertEqual(unprotected_funcs, ["get_storage_explorer_page"])

        main_path = os.path.join(BACKEND_DIR, "app", "main.py")
        with open(main_path, "r", encoding="utf-8") as f:
            main_src = f.read()
        self.assertIn("share.router", main_src)

        # 2. SECH-03: Non-admin alice cannot mutate public_base_url via PUT /shares/settings or POST /shares (403)
        with self.assertRaises(HTTPException) as ctx_set_403:
            storage_router.update_storage_public_share_settings(
                app_models.PublicShareSettingsRequest(public_base_url="https://evil.example.com"),
                current_user=self.alice_jwt,
            )
        self.assertEqual(ctx_set_403.exception.status_code, 403)

        with self.assertRaises(HTTPException) as ctx_post_403:
            storage_router.create_storage_public_share(
                app_models.PublicShareCreateRequest(
                    path="DiskA/video.mp4",
                    label="Video Demo",
                    expires_in_hours=24,
                    public_base_url="https://wan.myserver.id/",
                ),
                current_user=self.alice_jwt,
            )
        self.assertEqual(ctx_post_403.exception.status_code, 403)

        # Admin sets public_base_url (200), then Alice can share DiskA/video.mp4 without mutating public_base_url
        admin_set_res = storage_router.update_storage_public_share_settings(
            app_models.PublicShareSettingsRequest(public_base_url="https://wan.myserver.id/"),
            current_user=self.admin_jwt,
        )
        self.assertTrue(admin_set_res["success"])
        self.assertEqual(admin_set_res["public_base_url"], "https://wan.myserver.id")

        res_file = storage_router.create_storage_public_share(
            app_models.PublicShareCreateRequest(
                path="DiskA/video.mp4",
                label="Video Demo",
                expires_in_hours=24,
            ),
            current_user=self.alice_jwt,
        )
        self.assertTrue(res_file["success"])
        share_a = res_file["share"]
        self.assertEqual(share_a["owner_username"], "alice")
        self.assertEqual(share_a["target_path"], "DiskA/video.mp4")
        self.assertEqual(share_a["share_url"], f"https://wan.myserver.id/s/{share_a['token']}")

        # 3. Alice is blocked from sharing DiskB/secret.txt (403) or ../etc/passwd (400)
        with self.assertRaises(HTTPException) as ctx_403:
            storage_router.create_storage_public_share(
                app_models.PublicShareCreateRequest(path="DiskB/secret.txt"),
                current_user=self.alice_jwt,
            )
        self.assertEqual(ctx_403.exception.status_code, 403)

        with self.assertRaises(HTTPException) as ctx_400:
            storage_router.create_storage_public_share(
                app_models.PublicShareCreateRequest(path="../etc/passwd"),
                current_user=self.alice_jwt,
            )
        self.assertEqual(ctx_400.exception.status_code, 400)

        # 4. Bob creates a share on DiskB; Alice only sees her own share, Admin sees both
        res_bob = storage_router.create_storage_public_share(
            app_models.PublicShareCreateRequest(path="DiskB/secret.txt"),
            current_user=self.bob_jwt,
        )
        share_b = res_bob["share"]

        alice_list = storage_router.list_storage_public_shares(
            include_revoked=False, current_user=self.alice_jwt
        )
        self.assertEqual([s["token"] for s in alice_list["shares"]], [share_a["token"]])
        self.assertEqual(alice_list["public_base_url"], "https://wan.myserver.id")

        admin_list = storage_router.list_storage_public_shares(
            include_revoked=False, current_user=self.admin_jwt
        )
        self.assertEqual({s["token"] for s in admin_list["shares"]}, {share_a["token"], share_b["token"]})

        # 5. Bob cannot revoke Alice's share (403); Admin can revoke Bob's share
        with self.assertRaises(HTTPException) as ctx_rev:
            storage_router.delete_storage_public_share(share_a["token"], current_user=self.bob_jwt)
        self.assertEqual(ctx_rev.exception.status_code, 403)

        rev_ok = storage_router.delete_storage_public_share(share_b["token"], current_user=self.admin_jwt)
        self.assertTrue(rev_ok["success"])
        self.assertEqual(rev_ok["status"], "revoked")

    def test_02_public_viewer_html_states_and_xss_escaping(self):
        """SHL-01 / D-01.4 / D-02.2 / T-06-04: GET /s/{token} returns 404, 410, and 200 dark viewer with escaped HTML."""
        import app.routers.share as share_router

        # Unknown token -> 404 HTML
        r_404 = share_router.get_public_share_viewer_page("unknown_token_xyz")
        self.assertEqual(r_404.status_code, 404)
        html_404 = _consume_streaming_body(r_404).decode("utf-8")
        self.assertIn("Tautan Tidak Ditemukan", html_404)
        self.assertIn("#0B0E09", html_404)

        # Expired share -> 410 HTML
        past_iso = (datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0) - timedelta(hours=1)).isoformat() + "Z"
        exp_share = app_db.create_public_share(
            owner_username="alice",
            target_path="DiskA/video.mp4",
            expires_at=past_iso,
            db_path=self.db_path,
        )
        r_410_exp = share_router.get_public_share_viewer_page(exp_share["token"])
        self.assertEqual(r_410_exp.status_code, 410)
        self.assertIn("Tautan Kedaluwarsa", _consume_streaming_body(r_410_exp).decode("utf-8"))

        # Revoked share -> 410 HTML
        rev_share = app_db.create_public_share(
            owner_username="alice",
            target_path="DiskA/video.mp4",
            db_path=self.db_path,
        )
        app_db.revoke_public_share(rev_share["token"], "alice", is_admin=False, db_path=self.db_path)
        r_410_rev = share_router.get_public_share_viewer_page(rev_share["token"])
        self.assertEqual(r_410_rev.status_code, 410)

        # Active share with XSS attempt in label -> 200 HTML with escaped label & UI-SPEC tokens
        active_share = app_db.create_public_share(
            owner_username="alice",
            target_path="DiskA/video.mp4",
            label='<script>alert("xss")</script>Video.mp4',
            db_path=self.db_path,
        )
        r_200 = share_router.get_public_share_viewer_page(active_share["token"])
        self.assertEqual(r_200.status_code, 200)
        html_200 = _consume_streaming_body(r_200).decode("utf-8")
        self.assertIn("--bg-base: #0B0E09", html_200)
        self.assertIn("--bg-card: #171C12", html_200)
        self.assertIn("--accent: #7BC504", html_200)
        self.assertNotIn('<script>alert("xss")</script>', html_200)
        self.assertIn("&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;", html_200)
        self.assertIn("btnSharePrimaryDownload", html_200)
        self.assertIn("sharePreviewStage", html_200)

    def test_03_password_protected_share_hmac_unlock_flow(self):
        """SHL-01 / D-01.4 / T-06-01: Password-protected share enforces 401 until unlocked via PBKDF2 + HMAC cookie."""
        import app.routers.share as share_router

        protected = app_db.create_public_share(
            owner_username="alice",
            target_path="DiskA/Docs",
            is_dir=True,
            password="KunciFolder!99",
            db_path=self.db_path,
        )
        tok = protected["token"]

        # Without unlock: root /meta returns password_required=True, unlocked=False, items=[]
        locked_meta = share_router.get_public_share_metadata(token=tok, subpath="", request=None)
        self.assertTrue(locked_meta["password_required"])
        self.assertFalse(locked_meta["unlocked"])
        self.assertEqual(locked_meta["items"], [])

        # Non-empty subpath on /meta without unlock -> 401
        with self.assertRaises(HTTPException) as ctx_sub:
            share_router.get_public_share_metadata(token=tok, subpath="SubFolder", request=None)
        self.assertEqual(ctx_sub.exception.status_code, 401)

        # /stream and /download without unlock -> 401
        with self.assertRaises(HTTPException) as ctx_stream:
            share_router.stream_public_share_content(token=tok, subpath="readme.txt", request=None)
        self.assertEqual(ctx_stream.exception.status_code, 401)

        with self.assertRaises(HTTPException) as ctx_dl:
            share_router.download_public_share_content(token=tok, subpath="readme.txt", request=None)
        self.assertEqual(ctx_dl.exception.status_code, 401)

        # Wrong password -> 401
        with self.assertRaises(HTTPException) as ctx_wrong:
            share_router.authenticate_public_share(
                token=tok,
                req=app_models.PublicShareAuthRequest(password="SalahSandi"),
                response=None,
            )
        self.assertEqual(ctx_wrong.exception.status_code, 401)

        # Correct password -> 200 + HMAC access_token
        auth_res = share_router.authenticate_public_share(
            token=tok,
            req=app_models.PublicShareAuthRequest(password="KunciFolder!99"),
            response=None,
        )
        self.assertTrue(auth_res["success"])
        access_tok = auth_res["access_token"]
        self.assertIn(".", access_tok)

        # Unlocked request via Cookie / query access_token succeeds
        mock_req = MagicMock()
        mock_req.query_params = {"access_token": access_tok}
        mock_req.headers = {"cookie": f"myserver_share_{tok}={access_tok}"}
        mock_req.cookies = {f"myserver_share_{tok}": access_tok}

        unlocked_meta = share_router.get_public_share_metadata(token=tok, subpath="", request=mock_req)
        self.assertTrue(unlocked_meta["unlocked"])
        names = [item["name"] for item in unlocked_meta["items"]]
        self.assertIn("SubFolder", names)
        self.assertIn("readme.txt", names)

    def test_04_directory_subpath_confinement_range_stream_and_zip_download(self):
        """SHL-01 / D-01.4 / T-06-03: Subfolder browsing blocks traversal/symlink escape, supports HTTP 206 Range, and streams .zip."""
        import app.routers.share as share_router

        # Create a symlink inside DiskA/Docs pointing to DiskB (outside share root DiskA/Docs)
        symlink_path = os.path.join(self.storage_dir, "DiskA", "Docs", "escape_link")
        symlink_created = False
        try:
            os.symlink(os.path.join(self.storage_dir, "DiskB"), symlink_path)
            symlink_created = True
        except OSError:
            pass

        dir_share = app_db.create_public_share(
            owner_username="alice",
            target_path="DiskA/Docs",
            is_dir=True,
            db_path=self.db_path,
        )
        tok = dir_share["token"]

        # 1. Subpath traversal ../ rejected with 400
        with self.assertRaises(HTTPException) as ctx_trav:
            share_router.get_public_share_metadata(token=tok, subpath="../../DiskB", request=None)
        self.assertEqual(ctx_trav.exception.status_code, 400)

        # 2. Symlink pointing outside shared folder root rejected with 403 and omitted from directory listing
        root_meta = share_router.get_public_share_metadata(token=tok, subpath="", request=None)
        listed_names = [i["name"] for i in root_meta["items"]]
        self.assertNotIn("escape_link", listed_names)
        if symlink_created:
            with self.assertRaises(HTTPException) as ctx_sym:
                share_router.get_public_share_metadata(token=tok, subpath="escape_link/secret.txt", request=None)
            self.assertEqual(ctx_sym.exception.status_code, 403)

        # 3. Valid subfolder listing & text preview
        sub_meta = share_router.get_public_share_metadata(token=tok, subpath="SubFolder", request=None)
        self.assertEqual(sub_meta["subpath"], "SubFolder")
        self.assertEqual([i["name"] for i in sub_meta["items"]], ["clip.mp4"])

        txt_meta = share_router.get_public_share_metadata(token=tok, subpath="readme.txt", request=None)
        self.assertEqual(txt_meta["preview_kind"], "text")
        self.assertIn("Halo dari folder Docs!", txt_meta["text_preview"])

        # 4. HTTP 206 Partial Content Range streaming on subfolder video
        range_req = MagicMock()
        range_req.query_params = {}
        range_req.headers = {"range": "bytes=0-6"}
        range_req.cookies = {}
        stream_resp = share_router.stream_public_share_content(
            token=tok, subpath="SubFolder/clip.mp4", request=range_req
        )
        self.assertEqual(stream_resp.status_code, 206)
        self.assertEqual(stream_resp.headers.get("Content-Range"), "bytes 0-6/28")
        self.assertIn("sandbox", stream_resp.headers.get("Content-Security-Policy", ""))
        self.assertEqual(_consume_streaming_body(stream_resp), b"MP4DATA")

        # 5. Directory download streams a valid .zip containing only files inside DiskA/Docs and increments download_count
        dl_resp = share_router.download_public_share_content(token=tok, subpath="", request=None)
        self.assertEqual(dl_resp.headers.get("Content-Type"), "application/zip")
        zip_bytes = _consume_streaming_body(dl_resp)
        with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
            archive_names = zf.namelist()
            self.assertTrue(any(n.endswith("readme.txt") for n in archive_names))
            self.assertTrue(any(n.endswith("SubFolder/clip.mp4") for n in archive_names))
            self.assertFalse(any("secret.txt" in n for n in archive_names))

        updated_share = app_db.get_public_share(tok, db_path=self.db_path)
        self.assertEqual(updated_share["download_count"], 1)

    def test_05_dev_server_live_http_parity(self):
        """SHL-01 / D-01.1..D-01.4: dev_server.py serves 1:1 HTTP responses for /api/v1/storage/shares*, /s/{token}, and /api/v1/share/{token}/*."""
        server = self.dev_server.ThreadedHTTPServer(("127.0.0.1", 0), self.dev_server.NativeBackupHandler)
        port = server.server_address[1]
        base_url = f"http://127.0.0.1:{port}"
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()

        try:
            def http_call(method: str, path: str, body: dict = None, headers: dict = None):
                req_headers = dict(headers or {})
                data = None
                if body is not None:
                    data = json.dumps(body).encode("utf-8")
                    req_headers["Content-Type"] = "application/json"
                req = urllib.request.Request(f"{base_url}{path}", data=data, headers=req_headers, method=method)
                try:
                    with urllib.request.urlopen(req, timeout=5) as resp:
                        return resp.status, dict(resp.headers), resp.read()
                except urllib.error.HTTPError as err:
                    return err.code, dict(err.headers), err.read()

            admin_hdr = {"Authorization": f"Bearer {self.admin_token}"}
            alice_hdr = {"Authorization": f"Bearer {self.alice_token}"}
            bob_hdr = {"Authorization": f"Bearer {self.bob_token}"}

            # 1. SECH-03: Non-admin alice gets 403 on PUT /shares/settings and modified public_base_url in POST /shares; admin succeeds (200)
            st_alice_code, _, _ = http_call(
                "PUT",
                "/api/v1/storage/shares/settings",
                body={"public_base_url": "https://evil.myserver.id/"},
                headers=alice_hdr,
            )
            self.assertEqual(st_alice_code, 403)

            c_alice_url_code, _, _ = http_call(
                "POST",
                "/api/v1/storage/shares",
                body={
                    "path": "DiskA/Docs",
                    "label": "Dokumen Proyek",
                    "public_base_url": "https://evil.myserver.id/",
                },
                headers=alice_hdr,
            )
            self.assertEqual(c_alice_url_code, 403)

            st_code, _, st_body = http_call(
                "PUT",
                "/api/v1/storage/shares/settings",
                body={"public_base_url": "https://share.myserver.id/"},
                headers=admin_hdr,
            )
            self.assertEqual(st_code, 200)
            self.assertEqual(json.loads(st_body)["public_base_url"], "https://share.myserver.id")

            # 2. POST /api/v1/storage/shares (password-protected folder share)
            c_code, _, c_body = http_call(
                "POST",
                "/api/v1/storage/shares",
                body={
                    "path": "DiskA/Docs",
                    "label": "Dokumen Proyek",
                    "expires_in_hours": 12,
                    "password": "PassHTTP!1",
                },
                headers=alice_hdr,
            )
            self.assertEqual(c_code, 200)
            created_share = json.loads(c_body)["share"]
            tok = created_share["token"]
            self.assertEqual(created_share["share_url"], f"https://share.myserver.id/s/{tok}")

            # 3. GET /s/{token} returns 200 dark viewer HTML
            v_code, _, v_body = http_call("GET", f"/s/{tok}")
            self.assertEqual(v_code, 200)
            self.assertIn("Dokumen Proyek", v_body.decode("utf-8"))

            # 4. Locked /stream returns 401; POST /api/v1/share/{token}/auth sets HttpOnly cookie
            s_locked_code, _, _ = http_call("GET", f"/api/v1/share/{tok}/stream?subpath=readme.txt")
            self.assertEqual(s_locked_code, 401)

            a_code, a_hdrs, a_body = http_call(
                "POST",
                f"/api/v1/share/{tok}/auth",
                body={"password": "PassHTTP!1"},
            )
            self.assertEqual(a_code, 200)
            set_cookie = a_hdrs.get("Set-Cookie") or a_hdrs.get("set-cookie") or ""
            self.assertIn(f"myserver_share_{tok}=", set_cookie)
            self.assertIn("HttpOnly", set_cookie)
            cookie_pair = set_cookie.split(";", 1)[0]

            # 5. Range stream with unlock cookie returns 206 Partial Content
            r_code, r_hdrs, r_body = http_call(
                "GET",
                f"/api/v1/share/{tok}/stream?subpath=SubFolder/clip.mp4",
                headers={"Cookie": cookie_pair, "Range": "bytes=0-6"},
            )
            self.assertEqual(r_code, 206)
            self.assertEqual(r_body, b"MP4DATA")

            # 6. Directory ZIP download with unlock cookie returns valid .zip and increments download_count
            d_code, d_hdrs, d_body = http_call(
                "GET",
                f"/api/v1/share/{tok}/download",
                headers={"Cookie": cookie_pair},
            )
            self.assertEqual(d_code, 200)
            with zipfile.ZipFile(io.BytesIO(d_body), "r") as zf:
                self.assertTrue(any(n.endswith("readme.txt") for n in zf.namelist()))

            # 7. Bob cannot DELETE Alice's share (403); Alice can DELETE her share (200), after which /s/{token} is 410
            del_bob_code, _, _ = http_call("DELETE", f"/api/v1/storage/shares/{tok}", headers=bob_hdr)
            self.assertEqual(del_bob_code, 403)

            del_alice_code, _, _ = http_call("DELETE", f"/api/v1/storage/shares/{tok}", headers=alice_hdr)
            self.assertEqual(del_alice_code, 200)

            gone_code, _, gone_body = http_call("GET", f"/s/{tok}")
            self.assertEqual(gone_code, 410)
            self.assertIn("Tautan Kedaluwarsa", gone_body.decode("utf-8"))
        finally:
            server.shutdown()
            server.server_close()


class TestTask1ExplorerShareLinkUIAndViewer(unittest.TestCase):
    """SHL-02 / D-02.1 / D-02.2 / T-06-05: explorer.html Share Link UI & DOM/JS invariants."""

    def _read_explorer_html(self) -> str:
        path = os.path.join(BACKEND_DIR, "app", "templates", "explorer.html")
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read()

    def test_01_explorer_html_per_item_share_buttons_toolbar_and_context_menu(self):
        html = self._read_explorer_html()
        self.assertIn("kebab-btn", html)
        self.assertIn("openItemActionsMenu(", html)
        self.assertIn("openShareModal(item)", html)
        self.assertIn('id="navSharedLinks"', html)
        self.assertIn('id="sharedLinksView"', html)
        self.assertIn("openSharedLinksView()", html)
        self.assertIn('id="navSharedWithMe"', html)
        self.assertIn("/api/v1/storage/shared-with-me", html)
        self.assertIn("/static/vendor/uqr.mjs", html)
        self.assertIn("/static/pdfjs/pdf.min.mjs", html)
        self.assertIn("&inline=1", html)

    def test_02_explorer_html_static_share_modals_and_js_handlers(self):
        html = self._read_explorer_html()
        required_ids = [
            "shareModal",
            "shareTabPublic",
            "shareTabAccounts",
            "shareTargetNameBadge",
            "shareTargetPathBadge",
            "shareRoleGroup",
            "shareMaxSizeGroup",
            "shareEditorNoPwdWarn",
            "sharePasswordInput",
            "shareExpiresSelect",
            "shareBaseUrlSlot",
            "shareModalError",
            "shareGeneratedBox",
            "shareGeneratedUrlInput",
            "btnCopyGeneratedShare",
            "shareBtnSubmit",
            "shareAccountSelect",
            "shareAccountRoleGroup",
            "shareGrantAccountBtn",
            "shareAccountList",
            "sharedLinksView",
            "managerBaseUrlSlot",
            "sharedLinksBody",
            "sharedLinksEmptyBox",
            "sharedLinksManagerError",
        ]
        for dom_id in required_ids:
            self.assertIn(f'id="{dom_id}"', html, f"Missing static DOM id: {dom_id}")

        for opt_val, opt_label in [
            ("0", "Unlimited"),
            ("1", "1h"),
            ("24", "24h"),
            ("168", "7d"),
            ("custom", "Custom"),
        ]:
            self.assertIn(f'<option value="{opt_val}">{opt_label}</option>', html)

        self.assertIn("/api/v1/storage/shares", html)
        self.assertIn("/api/v1/storage/share-accounts", html)
        self.assertIn("/api/v1/storage/account-shares", html)

        for fn_name in [
            "openShareModal",
            "closeShareModal",
            "switchShareTab",
            "submitCreateShareLink",
            "copyGeneratedShareLink",
            "openSharedLinksView",
            "loadActivePublicShares",
            "savePublicBaseUrlSetting",
            "revokePublicShareLink",
            "submitGrantAccountShare",
        ]:
            self.assertIn(f"function {fn_name}(", html)

    def test_03_explorer_html_dom_id_uniqueness_no_inline_json_and_node_syntax(self):
        import re
        import subprocess
        from html.parser import HTMLParser

        html = self._read_explorer_html()

        class _Parser(HTMLParser):
            def __init__(self):
                super().__init__()
                self.ids = []

            def handle_starttag(self, tag, attrs):
                attr_map = dict(attrs)
                if "id" in attr_map:
                    self.ids.append(attr_map["id"])

        parser = _Parser()
        parser.feed(html)
        self.assertEqual(len(parser.ids), len(set(parser.ids)), "Duplicate DOM IDs in explorer.html")
        referenced = set(re.findall(r"document\.getElementById\(['\"]([^'\"]+)['\"]\)", html))
        self.assertEqual(referenced - set(parser.ids), set())
        self.assertIsNone(re.search(r"\bon\w+\s*=[^\n>]*JSON\.stringify", html))

        script_match = re.search(r"<script>([\s\S]*?)</script>\s*</body>", html)
        self.assertIsNotNone(script_match)
        node_bin = shutil.which("node")
        if node_bin:
            with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as tmp:
                tmp.write(script_match.group(1))
                tmp_path = tmp.name
            try:
                proc = subprocess.run([node_bin, "--check", tmp_path], capture_output=True, text=True)
                self.assertEqual(proc.returncode, 0, proc.stderr)
            finally:
                os.unlink(tmp_path)

    def test_04_no_fastapi_query_token_collision_with_auth_depends(self):
        import ast
        import re

        routers_dir = os.path.join(BACKEND_DIR, "app", "routers")
        for fname in sorted(os.listdir(routers_dir)):
            if not fname.endswith(".py"):
                continue
            fpath = os.path.join(routers_dir, fname)
            with open(fpath, "r", encoding="utf-8") as fh:
                src = fh.read()
            tree = ast.parse(src, filename=fpath)
            for node in ast.walk(tree):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                route_paths = []
                for dec in node.decorator_list:
                    if isinstance(dec, ast.Call) and dec.args:
                        first_arg = dec.args[0]
                        if isinstance(first_arg, ast.Constant) and isinstance(first_arg.value, str):
                            route_paths.append(first_arg.value)
                has_token_path_param = any("{token}" in rp for rp in route_paths)
                if not has_token_path_param:
                    continue
                uses_auth_dep = any(
                    re.search(r"Depends\(\s*get_(optional_)?current_user", ast.unparse(d))
                    for d in node.args.defaults
                )
                self.assertFalse(
                    uses_auth_dep,
                    f"{fname}:{node.name} uses path param '{{token}}' with get_current_user (FastAPI Query 'token' collision)",
                )


if __name__ == "__main__":
    unittest.main()
