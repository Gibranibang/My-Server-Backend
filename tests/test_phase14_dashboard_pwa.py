"""
Phase 14 Backend Web UI Home Dashboard, Telemetry & PWA Test Suite.
Covers:
- RBAC GET /api/v1/dashboard/summary on both FastAPI (app.routers.system) and dev_server.py
- Strict SECH-03 boundary (services omitted for non-admin, allowed_disks isolation, 0-disk user)
- Host telemetry fallbacks when /proc/* or /sys/class/* sensors are absent
"""

import ast
import builtins
import glob
import http.client
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import app.config as app_config
import app.database as app_db
from app.auth import HTTPException, create_access_token, create_stream_token, verify_access_token
from app.routers import system as system_router
from app.services import dashboard_service


class TestPhase14DashboardSummaryAndPwa(unittest.TestCase):
    """End-to-end RBAC dashboard telemetry and PWA route verification."""

    def setUp(self):
        import dev_server

        self.dev_server = dev_server
        self.temp_dir = tempfile.mkdtemp(prefix="myserver_phase14_")
        self.data_dir = os.path.join(self.temp_dir, "data")
        self.storage_dir = os.path.join(self.temp_dir, "storage")
        self.db_path = os.path.join(self.data_dir, "backup_meta.db")
        os.makedirs(self.data_dir, exist_ok=True)
        os.makedirs(os.path.join(self.storage_dir, "DiskA"), exist_ok=True)
        os.makedirs(os.path.join(self.storage_dir, "DiskB"), exist_ok=True)

        self._orig_cfg_data = app_config.DATA_DIR
        self._orig_cfg_storage = app_config.STORAGE_DIR
        self._orig_cfg_temp = app_config.TEMP_DIR
        self._orig_cfg_db = app_config.DB_PATH
        self._orig_db_path = app_db.DB_PATH
        self._orig_sys_storage = system_router.STORAGE_DIR
        self._orig_sys_db = system_router.DB_PATH

        app_config.DATA_DIR = self.data_dir
        app_config.STORAGE_DIR = self.storage_dir
        app_config.TEMP_DIR = os.path.join(self.data_dir, "temp_chunks")
        app_config.DB_PATH = self.db_path
        app_db.DB_PATH = self.db_path
        system_router.STORAGE_DIR = self.storage_dir
        system_router.DB_PATH = self.db_path
        os.makedirs(app_config.TEMP_DIR, exist_ok=True)
        app_db.init_db(self.db_path)

        self.admin_rec = app_db.create_or_update_user(
            username="admin",
            password="AdminPassword!14",
            role="admin",
            allowed_disks=[],
            db_path=self.db_path,
        )
        self.alice_rec = app_db.create_or_update_user(
            username="alice",
            password="AlicePassword!14",
            role="user",
            allowed_disks=["DiskA"],
            db_path=self.db_path,
        )
        self.bob_rec = app_db.create_or_update_user(
            username="bob",
            password="BobPassword!14",
            role="user",
            allowed_disks=[],
            db_path=self.db_path,
        )

        # Seed devices, backups, VMs, and shares for admin/user summary assertions
        with app_db.get_db(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO devices (device_id, user_id, device_name, device_type, app_version, last_seen)
                VALUES ('dev1', ?, 'Workstation', 'windows', '3.9.0', datetime('now'))
                """,
                (self.admin_rec["id"],),
            )
            conn.execute(
                """
                INSERT INTO backup_tasks (task_id, device_id, task_name, target_folder, username, status)
                VALUES ('task1', 'dev1', 'Docs', 'DiskA', 'admin', 'completed')
                """
            )
            conn.execute(
                """
                INSERT INTO managed_vms (id, name, provider, status)
                VALUES ('vm1', 'MainVM', 'instabox', 'running')
                """
            )

        app_db.upsert_internal_share(
            owner_user_id=self.admin_rec["id"],
            owner_username="admin",
            target_path="DiskA",
            is_dir=True,
            grantee_user_id=self.alice_rec["id"],
            grantee_username="alice",
            role="editor",
            db_path=self.db_path,
        )
        app_db.create_public_share(
            owner_user_id=self.alice_rec["id"],
            owner_username="alice",
            target_path="DiskA",
            is_dir=True,
            db_path=self.db_path,
        )

        self.admin_token = create_access_token("admin", self.admin_rec["id"], role="admin")
        self.alice_token = create_access_token("alice", self.alice_rec["id"], role="user")
        self.bob_token = create_access_token("bob", self.bob_rec["id"], role="user")
        self.stream_token = create_stream_token("alice", self.alice_rec["id"], "DiskA/video.mp4")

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
        system_router.STORAGE_DIR = self._orig_sys_storage
        system_router.DB_PATH = self._orig_sys_db
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _http_get(self, path: str, token: str = None, headers: dict = None):
        hdrs = dict(headers or {})
        if token:
            hdrs["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", headers=hdrs, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                return resp.status, dict(resp.headers.items()), resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers.items()), exc.read()

    def test_01_summary_requires_auth_and_rejects_stream_token(self):
        st_unauth, _, _ = self._http_get("/api/v1/dashboard/summary")
        self.assertEqual(st_unauth, 401)

        st_bad, _, _ = self._http_get("/api/v1/dashboard/summary", token="invalid.jwt.token")
        self.assertEqual(st_bad, 401)

        st_stream, _, _ = self._http_get("/api/v1/dashboard/summary", token=self.stream_token)
        self.assertIn(st_stream, (401, 403))

        with self.assertRaises(HTTPException) as ctx_unauth:
            system_router.get_dashboard_summary(current_user=None)
        self.assertEqual(ctx_unauth.exception.status_code, 401)

        stream_payload = verify_access_token(self.stream_token)
        with self.assertRaises(HTTPException) as ctx_stream:
            system_router.get_dashboard_summary(current_user=stream_payload)
        self.assertEqual(ctx_stream.exception.status_code, 403)

    def test_02_summary_rbac_admin_vs_user_sech03(self):
        st_adm, _, raw_adm = self._http_get("/api/v1/dashboard/summary", token=self.admin_token)
        self.assertEqual(st_adm, 200)
        adm_data = json.loads(raw_adm.decode("utf-8"))

        self.assertTrue(adm_data["is_admin"])
        self.assertEqual(adm_data["role"], "admin")
        self.assertIn("services", adm_data)
        self.assertIn("smb", adm_data["services"])
        self.assertEqual(adm_data["services"]["devices"], {"online": 1, "total": 1})
        self.assertEqual(adm_data["services"]["backups"], {"ok": 1, "error": 0, "total": 1})
        self.assertEqual(adm_data["services"]["vms"], {"running": 1, "total": 1})
        self.assertGreaterEqual(adm_data["services"]["uptime_seconds"], 0.0)
        adm_disk_names = [d["name"] for d in adm_data["disks"]]
        self.assertEqual(adm_disk_names, ["DiskA", "DiskB"])
        self.assertEqual(adm_data["storage"]["disk_count"], 2)

        st_user, _, raw_user = self._http_get("/api/v1/dashboard/summary", token=self.alice_token)
        self.assertEqual(st_user, 200)
        user_data = json.loads(raw_user.decode("utf-8"))

        self.assertFalse(user_data["is_admin"])
        self.assertEqual(user_data["role"], "user")
        self.assertNotIn("services", user_data)
        self.assertIn("shared_summary", user_data)
        self.assertEqual(user_data["shared_summary"]["shared_with_me_count"], 1)
        self.assertEqual(user_data["shared_summary"]["public_shares_count"], 1)
        self.assertEqual(len(user_data["shared_summary"]["recent_shared_with_me"]), 1)

        user_disk_names = [d["name"] for d in user_data["disks"]]
        self.assertEqual(user_disk_names, ["DiskA"])
        self.assertEqual(user_data["storage"]["disk_count"], 1)
        self.assertEqual(user_data["storage"]["total_bytes"], user_data["disks"][0]["total_bytes"])

        # Zero permitted disks must NEVER leak host root disk capacity
        st_bob, _, raw_bob = self._http_get("/api/v1/dashboard/summary", token=self.bob_token)
        self.assertEqual(st_bob, 200)
        bob_data = json.loads(raw_bob.decode("utf-8"))
        self.assertNotIn("services", bob_data)
        self.assertEqual(bob_data["disks"], [])
        self.assertEqual(
            bob_data["storage"],
            {
                "total_bytes": 0,
                "used_bytes": 0,
                "free_bytes": 0,
                "percent": 0.0,
                "disk_count": 0,
            },
        )

    def test_03_summary_fastapi_router_parity_and_telemetry_fallbacks(self):
        adm_payload = verify_access_token(self.admin_token)
        alice_payload = verify_access_token(self.alice_token)

        fa_adm = system_router.get_dashboard_summary(current_user=adm_payload)
        fa_alice = system_router.get_dashboard_summary(current_user=alice_payload)

        self.assertIn("services", fa_adm)
        self.assertNotIn("services", fa_alice)
        self.assertIn("shared_summary", fa_alice)
        self.assertEqual([d["name"] for d in fa_alice["disks"]], ["DiskA"])

        # Storage AST invariant: do not expose unauthenticated routes in app/routers/storage.py
        storage_path = os.path.join(BACKEND_DIR, "app", "routers", "storage.py")
        with open(storage_path, "r", encoding="utf-8") as f:
            tree = ast.parse(f.read())
        unauth_routes = [
            n.name
            for n in tree.body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
            and any("router." in ast.unparse(d) for d in n.decorator_list)
            and not any("Depends(get_current_user)" in ast.unparse(d) for d in n.args.defaults)
        ]
        self.assertEqual(unauth_routes, ["get_storage_explorer_page"])

        # Simulate non-Linux / missing /proc/* and /sys/class/* sensors
        real_open = builtins.open

        def _missing_proc_open(file, *args, **kwargs):
            s = str(file)
            if s.startswith("/proc/") or s.startswith("/sys/class/"):
                raise FileNotFoundError(s)
            return real_open(file, *args, **kwargs)

        with (
            mock.patch("builtins.open", side_effect=_missing_proc_open),
            mock.patch.object(glob, "glob", return_value=[]),
        ):
            fallback_summary = dashboard_service.build_dashboard_summary(
                current_user=self.admin_rec,
                storage_dir=self.storage_dir,
                db_path=self.db_path,
                started_at=0.0,
            )

        self.assertIsNone(fallback_summary["cpu"]["temperature_c"])
        self.assertGreaterEqual(fallback_summary["cpu"]["cores"], 1)
        self.assertGreaterEqual(fallback_summary["cpu"]["percent"], 0.0)
        self.assertEqual(fallback_summary["mem"]["total_bytes"], 0)
        self.assertEqual(fallback_summary["network"]["bytes_recv"], 0)
        self.assertEqual(fallback_summary["network"]["bytes_sent"], 0)
        self.assertGreaterEqual(fallback_summary["services"]["uptime_seconds"], 0.0)

    def test_04_pwa_manifest_sw_headers_and_icons_traversal(self):
        # 1. /manifest.webmanifest
        st_mf, hdr_mf, raw_mf = self._http_get("/manifest.webmanifest")
        self.assertEqual(st_mf, 200)
        ct_mf = next((v for k, v in hdr_mf.items() if k.lower() == "content-type"), "")
        cc_mf = next((v for k, v in hdr_mf.items() if k.lower() == "cache-control"), "")
        xcto_mf = next((v for k, v in hdr_mf.items() if k.lower() == "x-content-type-options"), "")
        self.assertIn("application/manifest+json", ct_mf)
        self.assertEqual(cc_mf, "no-cache")
        self.assertEqual(xcto_mf, "nosniff")
        mf_data = json.loads(raw_mf.decode("utf-8"))
        self.assertEqual(mf_data["name"], "MyServer")
        self.assertEqual(mf_data["display"], "standalone")
        self.assertEqual(mf_data["start_url"], "/")
        self.assertEqual(mf_data["scope"], "/")
        self.assertEqual(mf_data["theme_color"], "#F5F7F4")
        self.assertEqual(mf_data["background_color"], "#F5F7F4")
        self.assertEqual(len(mf_data["icons"]), 3)

        # 2. /sw.js headers, dynamic SERVER_VERSION cache name, bypass rules, and node --check
        st_sw, hdr_sw, raw_sw = self._http_get("/sw.js")
        self.assertEqual(st_sw, 200)
        ct_sw = next((v for k, v in hdr_sw.items() if k.lower() == "content-type"), "")
        swa_sw = next((v for k, v in hdr_sw.items() if k.lower() == "service-worker-allowed"), "")
        cc_sw = next((v for k, v in hdr_sw.items() if k.lower() == "cache-control"), "")
        xcto_sw = next((v for k, v in hdr_sw.items() if k.lower() == "x-content-type-options"), "")
        self.assertIn("application/javascript", ct_sw)
        self.assertEqual(swa_sw, "/")
        self.assertEqual(cc_sw, "no-cache")
        self.assertEqual(xcto_sw, "nosniff")

        sw_src = raw_sw.decode("utf-8")
        self.assertEqual(app_config.SERVER_VERSION, "2.3.5")
        self.assertIn(f"myserver-shell-v{app_config.SERVER_VERSION}", sw_src)
        self.assertIn("req.method !== 'GET'", sw_src)
        self.assertIn("req.headers.has('Authorization')", sw_src)
        self.assertIn("req.headers.has('Range')", sw_src)
        self.assertIn("text/event-stream", sw_src)
        self.assertIn("url.pathname.startsWith('/api/')", sw_src)
        self.assertIn("url.pathname.startsWith('/s/')", sw_src)
        self.assertNotIn("\u2014", sw_src)

        sw_tmp = os.path.join(self.temp_dir, "sw.js")
        with open(sw_tmp, "w", encoding="utf-8") as f:
            f.write(sw_src)
        chk = subprocess.run(["node", "--check", sw_tmp], capture_output=True, text=True)
        self.assertEqual(chk.returncode, 0, chk.stderr)

        # 3. /static/icons/* PNG/SVG serving and dimensions
        for fname, exp_w, exp_h in (
            ("icon-192.png", 192, 192),
            ("icon-512.png", 512, 512),
            ("icon-maskable-512.png", 512, 512),
        ):
            st_ic, hdr_ic, raw_ic = self._http_get(f"/static/icons/{fname}")
            self.assertEqual(st_ic, 200, fname)
            ct_ic = next((v for k, v in hdr_ic.items() if k.lower() == "content-type"), "")
            self.assertEqual(ct_ic, "image/png", fname)
            self.assertEqual(raw_ic[:8], b"\x89PNG\r\n\x1a\n", fname)
            w, h = struct.unpack(">II", raw_ic[16:24])
            self.assertEqual((w, h), (exp_w, exp_h), fname)

        st_svg, hdr_svg, raw_svg = self._http_get("/static/icons/logo-dark-mark.svg")
        self.assertEqual(st_svg, 200)
        ct_svg = next((v for k, v in hdr_svg.items() if k.lower() == "content-type"), "")
        self.assertIn("image/svg+xml", ct_svg)
        self.assertIn(b"<svg", raw_svg)

        # 4. Path traversal rejection (403/404)
        for bad_path in (
            "/static/icons/../../etc/passwd",
            "/static/icons/%2e%2e/%2e%2e/etc/passwd",
            "/static/icons/missing-icon.png",
        ):
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5.0)
            conn.request("GET", bad_path)
            resp = conn.getresponse()
            resp.read()
            conn.close()
            self.assertIn(resp.status, (403, 404), bad_path)

        # 5. FastAPI main.py route parity check (AST/source) & zero em-dash check
        main_path = os.path.join(BACKEND_DIR, "app", "main.py")
        with open(main_path, "r", encoding="utf-8") as f:
            main_src = f.read()
        self.assertIn('"/manifest.webmanifest"', main_src)
        self.assertIn('"/sw.js"', main_src)
        self.assertIn('"/static/icons/{asset_path:path}"', main_src)
        self.assertIn('"Service-Worker-Allowed": "/"', main_src)
        for rel in (
            os.path.join("app", "services", "dashboard_service.py"),
            os.path.join("app", "routers", "system.py"),
            os.path.join("app", "main.py"),
        ):
            with open(os.path.join(BACKEND_DIR, rel), "r", encoding="utf-8") as f:
                txt = f.read()
            self.assertNotIn("\u2014", txt, f"Unexpected em dash in {rel}")

    def test_05_explorer_ui_spec_tokens_and_zero_dummy_gates(self):
        import re
        from html.parser import HTMLParser

        explorer_path = os.path.join(BACKEND_DIR, "app", "templates", "explorer.html")
        with open(explorer_path, "r", encoding="utf-8") as f:
            html_src = f.read()

        # 1. Light default & Dark mode tokens + PWA head + Dashboard & Transfer markers
        required_tokens = [
            'data-theme="light"',
            "#F5F7F4",
            "#324E14",
            "#D97706",
            "#0B0E09",
            "#11150D",
            "#F59E0B",
            'id="metaThemeColor"',
            'id="dashboardView"',
            'id="dashRoleWidgetSlot"',
            "webTransferQueue",
            'id="topbarTransferHud"',
            'id="btn-install-app"',
            "navigator.serviceWorker.register('/sw.js'",
            "/manifest.webmanifest",
            "Recently Opened",
            "Baru Dibuka",
            "Favorite Folders",
            "Folder Favorit",
            "Web Transfer",
            "Transfer Web",
            "M2 5.5A1.5 1.5 0 0 1 3.5 4h4",
            'width="14" height="14"',
        ]
        for tok in required_tokens:
            self.assertIn(tok, html_src, f"Missing required Phase 14 UI-SPEC marker: {tok}")

        # 2. Zero backdrop-filter, zero Unicode em dash, zero dummy mockup elements, zero external <script src=...>
        forbidden_tokens = [
            "backdrop-filter",
            "-webkit-backdrop-filter",
            "\u2014",
            ".sample-tag",
            "#btn-role",
            "(1 min)",
            "rxCurve",
            "txCurve",
        ]
        for bad in forbidden_tokens:
            self.assertFalse(bad in html_src, f"Forbidden Phase 14 UI-SPEC artifact found: {bad}")

        self.assertIsNone(re.search(r"<script\b[^>]*\bsrc=", html_src, re.IGNORECASE))

        # 3. DOM ID uniqueness & static getElementById parity
        class _IdParser(HTMLParser):
            def __init__(self):
                super().__init__()
                self.ids = []

            def handle_starttag(self, tag, attrs):
                attr_map = dict(attrs)
                if "id" in attr_map:
                    self.ids.append(attr_map["id"])

        parser = _IdParser()
        parser.feed(html_src)
        self.assertEqual(len(parser.ids), len(set(parser.ids)), "Duplicate DOM IDs found in explorer.html")
        referenced_ids = set(re.findall(r"document\.getElementById\(['\"]([^'\"]+)['\"]\)", html_src))
        self.assertEqual(referenced_ids - set(parser.ids), set())

        # 4. Inline <script> syntax validation via node --check
        script_match = re.search(r"<script>([\s\S]*?)</script>\s*</body>", html_src)
        self.assertIsNotNone(script_match, "Expected inline <script> block before </body>")
        node_bin = shutil.which("node")
        self.assertIsNotNone(node_bin, "node binary required for JS syntax verification")
        js_tmp = os.path.join(self.temp_dir, "explorer_phase14_check.js")
        with open(js_tmp, "w", encoding="utf-8") as f:
            f.write(script_match.group(1))
        chk = subprocess.run([node_bin, "--check", js_tmp], capture_output=True, text=True)
        self.assertEqual(chk.returncode, 0, f"node --check failed:\n{chk.stderr}")

    def test_06_public_share_route_strict_isolation(self):
        sample_file = os.path.join(self.storage_dir, "DiskA", "public_note.txt")
        with open(sample_file, "w", encoding="utf-8") as f:
            f.write("public share test content")

        active_share = app_db.create_public_share(
            owner_user_id=self.alice_rec["id"],
            owner_username="alice",
            target_path="DiskA/public_note.txt",
            is_dir=False,
            db_path=self.db_path,
        )
        revoked_share = app_db.create_public_share(
            owner_user_id=self.alice_rec["id"],
            owner_username="alice",
            target_path="DiskA",
            is_dir=True,
            db_path=self.db_path,
        )
        app_db.revoke_public_share(revoked_share["token"], "alice", db_path=self.db_path)

        for route, expected_status in (
            (f"/s/{active_share['token']}", 200),
            (f"/s/{revoked_share['token']}", 410),
            ("/s/nonexistent_share_token_phase14", 404),
        ):
            st, _, raw = self._http_get(route)
            self.assertEqual(st, expected_status, route)
            body = raw.decode("utf-8")
            for forbidden in (
                "manifest.webmanifest",
                "/sw.js",
                "myserver_auth_token",
                "/api/v1/dashboard/summary",
                "\u2014",
            ):
                self.assertNotIn(forbidden, body, f"Isolation leak ({forbidden}) on {route}")

        share_py_path = os.path.join(BACKEND_DIR, "app", "routers", "share.py")
        with open(share_py_path, "r", encoding="utf-8") as f:
            share_src = f.read()
        for forbidden in (
            "manifest.webmanifest",
            "/sw.js",
            "myserver_auth_token",
            "/api/v1/dashboard/summary",
            "\u2014",
        ):
            self.assertNotIn(forbidden, share_src, f"Isolation leak ({forbidden}) in app/routers/share.py")

    def test_07_v201_ui_fixes_and_trash_exclusion(self):
        # 1. .trash directory must never be returned as a storage partition in disks endpoints/summary
        os.makedirs(os.path.join(self.storage_dir, ".trash"), exist_ok=True)
        adm_payload = verify_access_token(self.admin_token)
        summary = system_router.get_dashboard_summary(current_user=adm_payload)
        self.assertNotIn(".trash", [d["name"] for d in summary["disks"]])

        st_disks, _, raw_disks = self._http_get("/api/v1/storage/disks", token=self.admin_token)
        self.assertEqual(st_disks, 200)
        disks_data = json.loads(raw_disks.decode("utf-8"))
        self.assertNotIn(".trash", [d["name"] for d in disks_data["disks"]])

        # 2. explorer.html v2.0.1 regression checks for all 7 fixes
        explorer_path = os.path.join(BACKEND_DIR, "app", "templates", "explorer.html")
        with open(explorer_path, "r", encoding="utf-8") as f:
            html_src = f.read()
        self.assertNotIn("currentUserAdminPill", html_src)
        self.assertIn('class="icon-btn sb-logout-btn" id="btnLogout"', html_src)
        self.assertIn('<img class="brand-compact" src="/static/icons/icon-192.png"', html_src)
        self.assertNotIn('>MS</span>', html_src)
        self.assertIn(".nav-badge.is-visible", html_src)
        self.assertIn("scrollbar-width: thin", html_src)
        self.assertIn(".recent-thumb-box", html_src)
        self.assertIn("/api/v1/storage/thumbnail?path=${encodeURIComponent(it.path)}", html_src)
        self.assertIn("split('/').filter(Boolean).pop()", html_src)
        self.assertIn("function openDefaultStorage() {\n      closeMobileDrawer();\n      setActiveView('explorer');\n      navigatePath('');\n    }", html_src)


if __name__ == "__main__":
    unittest.main(verbosity=2)
