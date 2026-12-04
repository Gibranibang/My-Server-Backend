"""
Phase 16: Instant Multi-Account Switcher & Smooth Navigation Transitions Test Suite.
Covers:
- ACCT-03 / D-07: Service Worker (/sw.js) per-user thumbnail cache isolation + fail-closed activeUserId
- ACCT-01 / D-01 / D-03: dev_server.py multi-account /login-app, /me, /refresh, /logout-all + avatar parity
- ACCT-01..ACCT-03 & ANIM-01: Wave 2 explorer.html static/JS contract tests
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import app.config as app_config
import app.database as app_db
from app.services.dashboard_service import build_service_worker_js


class TestPhase16ServiceWorkerAndAuth(unittest.TestCase):
    """Wave 1: Service Worker per-user cache isolation and dev_server multi-account auth parity."""

    def setUp(self):
        import dev_server

        self.dev_server = dev_server
        self.temp_dir = tempfile.mkdtemp(prefix="myserver_phase16_")
        self.data_dir = os.path.join(self.temp_dir, "data")
        self.storage_dir = os.path.join(self.temp_dir, "storage")
        self.db_path = os.path.join(self.data_dir, "backup_meta.db")
        os.makedirs(self.data_dir, exist_ok=True)
        os.makedirs(os.path.join(self.storage_dir, "DiskA"), exist_ok=True)

        self._orig_cfg_data = app_config.DATA_DIR
        self._orig_cfg_storage = app_config.STORAGE_DIR
        self._orig_cfg_temp = app_config.TEMP_DIR
        self._orig_cfg_db = app_config.DB_PATH
        self._orig_db_path = app_db.DB_PATH
        self._orig_dev_data = dev_server.DATA_DIR
        self._orig_dev_storage = dev_server.STORAGE_DIR
        self._orig_dev_db = dev_server.DB_PATH

        app_config.DATA_DIR = self.data_dir
        app_config.STORAGE_DIR = self.storage_dir
        app_config.TEMP_DIR = os.path.join(self.data_dir, "temp_chunks")
        app_config.DB_PATH = self.db_path
        app_db.DB_PATH = self.db_path
        dev_server.DATA_DIR = self.data_dir
        dev_server.STORAGE_DIR = self.storage_dir
        dev_server.DB_PATH = self.db_path
        os.makedirs(app_config.TEMP_DIR, exist_ok=True)
        app_db.init_db(self.db_path)

        self.alice_rec = app_db.create_or_update_user(
            username="alice",
            password="AlicePassword!16",
            role="admin",
            allowed_disks=[],
            db_path=self.db_path,
        )
        self.bob_rec = app_db.create_or_update_user(
            username="bob",
            password="BobPassword!16",
            role="user",
            allowed_disks=["DiskA"],
            db_path=self.db_path,
        )

        self.srv = dev_server.ThreadedHTTPServer(("127.0.0.1", 0), dev_server.NativeBackupHandler)
        self.port = self.srv.server_address[1]
        self.srv_thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.srv_thread.start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.srv_thread.join(timeout=2.0)

        app_config.DATA_DIR = self._orig_cfg_data
        app_config.STORAGE_DIR = self._orig_cfg_storage
        app_config.TEMP_DIR = self._orig_cfg_temp
        app_config.DB_PATH = self._orig_cfg_db
        app_db.DB_PATH = self._orig_db_path
        self.dev_server.DATA_DIR = self._orig_dev_data
        self.dev_server.STORAGE_DIR = self._orig_dev_storage
        self.dev_server.DB_PATH = self._orig_dev_db
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _http_json(self, method: str, path: str, body=None, token: str = None):
        url = f"http://127.0.0.1:{self.port}{path}"
        headers = {}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            raw = err.read().decode("utf-8")
            try:
                parsed = json.loads(raw)
            except Exception:
                parsed = {"raw": raw}
            return err.code, parsed

    def test_sw_user_cache_isolation_acct03(self):
        sw_js = build_service_worker_js("2.2.17")
        self.assertIn('const THUMB_CACHE = "myserver-thumbs-v4";', sw_js)
        self.assertIn("let activeUserId = '';", sw_js)
        self.assertIn("function getActiveThumbCacheName()", sw_js)
        self.assertIn("THUMB_CACHE + '-u' + activeUserId", sw_js)
        self.assertIn("SET_ACTIVE_USER", sw_js)
        self.assertIn("CLEAR_USER_THUMB_CACHE", sw_js)
        self.assertIn("CLEAR_THUMB_CACHE", sw_js)
        self.assertIn("if (!activeThumbCache)", sw_js)
        self.assertIn("event.respondWith(fetch(req));", sw_js)
        self.assertIn("caches.open(activeThumbCache)", sw_js)
        self.assertNotIn("\u2014", sw_js)

        sw_tmp = os.path.join(self.temp_dir, "sw_phase16.js")
        with open(sw_tmp, "w", encoding="utf-8") as fp:
            fp.write(sw_js)
        chk = subprocess.run(["node", "--check", sw_tmp], capture_output=True, text=True)
        self.assertEqual(chk.returncode, 0, chk.stderr)

    def test_dev_server_multi_account_auth_acct01(self):
        # Create an avatar file for alice so we test both has_avatar=True and False
        avatar_dir = os.path.join(self.data_dir, "avatars")
        os.makedirs(avatar_dir, exist_ok=True)
        with open(os.path.join(avatar_dir, f"user_{self.alice_rec['id']}.jpg"), "wb") as fp:
            fp.write(b"\xff\xd8\xff\xe0fake-jpg")

        st_a, login_a = self._http_json(
            "POST",
            "/api/v1/auth/login-app",
            {"username": "alice", "password": "AlicePassword!16"},
        )
        self.assertEqual(st_a, 200)
        self.assertTrue(login_a.get("access_token"))
        self.assertTrue(login_a.get("refresh_token"))
        self.assertEqual(login_a.get("user_id"), self.alice_rec["id"])
        self.assertEqual(login_a.get("role"), "admin")
        self.assertIs(login_a.get("has_avatar"), True)
        self.assertTrue(str(login_a.get("avatar_url") or "").startswith("/api/v1/auth/me/avatar?v="))

        st_b, login_b = self._http_json(
            "POST",
            "/api/v1/auth/login-app",
            {"username": "bob", "password": "BobPassword!16"},
        )
        self.assertEqual(st_b, 200)
        self.assertTrue(login_b.get("access_token"))
        self.assertTrue(login_b.get("refresh_token"))
        self.assertEqual(login_b.get("user_id"), self.bob_rec["id"])
        self.assertEqual(login_b.get("role"), "user")
        self.assertIs(login_b.get("has_avatar"), False)
        self.assertIsNone(login_b.get("avatar_url"))

        # Verify /api/v1/auth/me parity for both accounts
        st_me_a, me_a = self._http_json("GET", "/api/v1/auth/me", token=login_a["access_token"])
        self.assertEqual(st_me_a, 200)
        self.assertEqual(me_a.get("username"), "alice")
        self.assertIs(me_a.get("has_avatar"), True)
        self.assertTrue(str(me_a.get("avatar_url") or "").startswith("/api/v1/auth/me/avatar?v="))

        st_me_b, me_b = self._http_json("GET", "/api/v1/auth/me", token=login_b["access_token"])
        self.assertEqual(st_me_b, 200)
        self.assertEqual(me_b.get("username"), "bob")
        self.assertIs(me_b.get("has_avatar"), False)
        self.assertIsNone(me_b.get("avatar_url"))

        # Verify /api/v1/auth/refresh rotates tokens and returns avatar metadata
        st_ref_b, ref_b = self._http_json(
            "POST",
            "/api/v1/auth/refresh",
            {"refresh_token": login_b["refresh_token"]},
        )
        self.assertEqual(st_ref_b, 200)
        self.assertTrue(ref_b.get("access_token"))
        self.assertTrue(ref_b.get("refresh_token"))
        self.assertEqual(ref_b.get("user_id"), self.bob_rec["id"])
        self.assertIs(ref_b.get("has_avatar"), False)
        self.assertIsNone(ref_b.get("avatar_url"))

        # Verify /api/v1/auth/logout-all bumps token_version so subsequent /refresh returns 401
        st_lo, _ = self._http_json("POST", "/api/v1/auth/logout-all", {}, token=ref_b["access_token"])
        self.assertEqual(st_lo, 200)
        st_ref_revoked, _ = self._http_json(
            "POST",
            "/api/v1/auth/refresh",
            {"refresh_token": ref_b["refresh_token"]},
        )
        self.assertEqual(st_ref_revoked, 401)


class TestPhase16ExplorerContracts(unittest.TestCase):
    """Wave 2: Static/JS contracts for explorer.html multi-account switcher & navigation transitions."""

    @classmethod
    def setUpClass(cls):
        cls.explorer_path = os.path.join(BACKEND_DIR, "app", "templates", "explorer.html")
        with open(cls.explorer_path, "r", encoding="utf-8") as fp:
            cls.html_src = fp.read()

    def test_explorer_multi_account_vault_acct01(self):
        for token in (
            "myserver_account_vault_v1",
            "MAX_SAVED_ACCOUNTS = 5",
            "/api/v1/auth/login-app",
            "/api/v1/auth/refresh",
            "switchToAccount",
            "submitAddAccount",
            "refreshActiveAccountToken",
        ):
            self.assertIn(token, self.html_src)

    def test_explorer_switcher_popover_acct02(self):
        for token in (
            'id="accountSwitcherPopover"',
            'id="addAccountModal"',
            "toggleAccountSwitcherPopover",
            "signOutActiveAccount",
            "signOutAllAccounts",
            "escapeHtml",
            "Add another account",
            "Sign out of all accounts",
        ):
            self.assertIn(token, self.html_src)
        self.assertNotIn("backdrop-filter", self.html_src)
        self.assertNotIn("-webkit-backdrop-filter", self.html_src)
        self.assertNotIn("\u2014", self.html_src)

    def test_explorer_workspace_reset_and_guard_acct03(self):
        for token in (
            "resetWorkspaceStateForSwitch",
            "currentItems",
            "galleryItems",
            "galleryTimelineBuckets",
            "dashboardSummary",
            "viewerMediaList",
            "gallerySelectedPaths",
            "webTransferQueue",
            "syncAdminDomElements",
            "syncServiceWorkerActiveUser",
            "SET_ACTIVE_USER",
            "#view=home",
        ):
            self.assertIn(token, self.html_src)

    def test_explorer_nav_animations_anim01(self):
        for token in (
            'id="sidebarActiveIndicator"',
            "sb-active-indicator",
            "updateSidebarActiveIndicator",
            "myserverViewEnter",
            ".workspace-view.is-entering",
            "prefers-reduced-motion",
        ):
            self.assertIn(token, self.html_src)

        scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", self.html_src, re.DOTALL | re.IGNORECASE)
        self.assertGreaterEqual(len(scripts), 1)
        with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as fp:
            fp.write("\n;\n".join(scripts))
            tmp_js = fp.name
        try:
            chk = subprocess.run(["node", "--check", tmp_js], capture_output=True, text=True)
            self.assertEqual(chk.returncode, 0, chk.stderr)
        finally:
            os.unlink(tmp_js)


if __name__ == "__main__":
    unittest.main(verbosity=2)
