"""
Phase 17 Modular Dashboard Widgets, Gallery Slideshow Widget & Micro-Animations Test Suite.
Covers:
- Wave 1 Backend: GET/PUT /api/v1/auth/me/workspace-prefs dashboard_layout sanitization,
  partial-update preservation, cross-user isolation, and SECH-03 admin_status stripping
  across both dev_server.py and FastAPI app/routers/auth.py.
- Wave 1 Backend: build_dashboard_summary() always-on shared_summary and bounded O(1)
  trash_summary while preserving strict admin-only services (SECH-03).
- Wave 2 Frontend: explorer.html DOM/CSS/JS contracts for MODD-01..MODD-05 and ANIM-02.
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
from html.parser import HTMLParser

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import app.config as app_config
import app.database as app_db
from app.auth import create_access_token, create_stream_token
from app.models import WorkspacePrefsRequest
from app.routers import auth as auth_router
from app.routers import system as system_router
from app.services import dashboard_service


class TestPhase17ModularDashboard(unittest.TestCase):
    """End-to-end Wave 0/1/2 tests for Phase 17 modular dashboard and micro-animations."""

    def setUp(self):
        import dev_server

        self.dev_server = dev_server
        self.temp_dir = tempfile.mkdtemp(prefix="myserver_phase17_")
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

        # Fixtures: admin 'alice' and standard user 'bob'
        self.alice_rec = app_db.create_or_update_user(
            username="alice",
            password="AliceAdminPassword!17",
            role="admin",
            allowed_disks=[],
            db_path=self.db_path,
        )
        self.bob_rec = app_db.create_or_update_user(
            username="bob",
            password="BobUserPassword!17",
            role="user",
            allowed_disks=["DiskA"],
            db_path=self.db_path,
        )

        self.alice_token = create_access_token("alice", self.alice_rec["id"], role="admin")
        self.bob_token = create_access_token("bob", self.bob_rec["id"], role="user")
        self.bob_stream_token = create_stream_token("bob", self.bob_rec["id"], "DiskA/clip.mp4")

        self.srv = dev_server.ThreadedHTTPServer(("127.0.0.1", 0), dev_server.NativeBackupHandler)
        self.port = self.srv.server_address[1]
        self.srv_thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.srv_thread.start()

    def tearDown(self):
        try:
            self.srv.shutdown()
            self.srv.server_close()
        except Exception:
            pass
        app_config.DATA_DIR = self._orig_cfg_data
        app_config.STORAGE_DIR = self._orig_cfg_storage
        app_config.TEMP_DIR = self._orig_cfg_temp
        app_config.DB_PATH = self._orig_cfg_db
        app_db.DB_PATH = self._orig_db_path
        system_router.STORAGE_DIR = self._orig_sys_storage
        system_router.DB_PATH = self._orig_sys_db
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _request_json(self, method: str, path: str, token: str = "", body=None):
        url = f"http://127.0.0.1:{self.port}{path}"
        headers = {}
        data = None
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                raw = resp.read().decode("utf-8")
                return resp.status, json.loads(raw) if raw else {}
        except urllib.error.HTTPError as err:
            raw = err.read().decode("utf-8")
            try:
                parsed = json.loads(raw) if raw else {}
            except Exception:
                parsed = {"raw": raw}
            return err.code, parsed

    def test_01_workspace_prefs_dashboard_layout_persistence_and_rbac(self):
        # Unauthenticated & stream-scoped tokens rejected
        code, _ = self._request_json("GET", "/api/v1/auth/me/workspace-prefs")
        self.assertEqual(code, 401)
        code, _ = self._request_json("GET", "/api/v1/auth/me/workspace-prefs", token=self.bob_stream_token)
        self.assertEqual(code, 403)

        # Initially dashboard_layout is None for both alice and bob
        code, alice_init = self._request_json("GET", "/api/v1/auth/me/workspace-prefs", token=self.alice_token)
        self.assertEqual(code, 200)
        self.assertIsNone(alice_init.get("dashboard_layout"))

        code, bob_init = self._request_json("GET", "/api/v1/auth/me/workspace-prefs", token=self.bob_token)
        self.assertEqual(code, 200)
        self.assertIsNone(bob_init.get("dashboard_layout"))

        # Save recent_files and favorite_folders for bob first
        code, bob_seed = self._request_json(
            "PUT",
            "/api/v1/auth/me/workspace-prefs",
            token=self.bob_token,
            body={
                "recent_files": [{"name": "notes.txt", "path": "DiskA/notes.txt", "size": 42, "extension": "txt"}],
                "favorite_folders": [{"name": "DiskA", "path": "DiskA", "itemCount": 3}],
            },
        )
        self.assertEqual(code, 200)
        self.assertEqual(len(bob_seed["recent_files"]), 1)
        self.assertEqual(len(bob_seed["favorite_folders"]), 1)

        # Partial PUT with dashboard_layout for bob:
        # - valid widgets across 1x1, 2x1, 1x2, 2x2
        # - unknown widget rejected
        # - duplicate widget rejected
        # - invalid size defaults to 1x1
        # - admin_status stripped for non-admin bob (SECH-03)
        code, bob_put = self._request_json(
            "PUT",
            "/api/v1/auth/me/workspace-prefs",
            token=self.bob_token,
            body={
                "dashboard_layout": {
                    "version": 1,
                    "widgets": [
                        {"id": "CPU", "size": "1x1"},
                        {"id": "network", "size": "2x1"},
                        {"id": "gallery_slideshow", "size": "2x2"},
                        {"id": "trash_summary", "size": "1x2"},
                        {"id": "shared_summary", "size": "9x9"},
                        {"id": "cpu", "size": "2x2"},
                        {"id": "unknown_widget_xyz", "size": "1x1"},
                        {"id": "admin_status", "size": "2x1"},
                    ],
                }
            },
        )
        self.assertEqual(code, 200)
        # recent_files and favorite_folders must NOT be clobbered by partial PUT
        self.assertEqual(len(bob_put["recent_files"]), 1)
        self.assertEqual(bob_put["recent_files"][0]["path"], "DiskA/notes.txt")
        self.assertEqual(len(bob_put["favorite_folders"]), 1)
        self.assertEqual(bob_put["favorite_folders"][0]["path"], "DiskA")

        bob_layout = bob_put["dashboard_layout"]
        self.assertIsInstance(bob_layout, dict)
        self.assertEqual(bob_layout["version"], 1)
        self.assertEqual(
            bob_layout["widgets"],
            [
                {"id": "cpu", "size": "1x1"},
                {"id": "network", "size": "2x1"},
                {"id": "gallery_slideshow", "size": "2x2"},
                {"id": "trash_summary", "size": "1x2"},
                {"id": "shared_summary", "size": "1x1"},
            ],
        )

        # Verify GET returns persisted layout for bob and still None for alice (cross-user isolation)
        code, bob_get = self._request_json("GET", "/api/v1/auth/me/workspace-prefs", token=self.bob_token)
        self.assertEqual(code, 200)
        self.assertEqual(bob_get["dashboard_layout"], bob_layout)

        code, alice_get = self._request_json("GET", "/api/v1/auth/me/workspace-prefs", token=self.alice_token)
        self.assertEqual(code, 200)
        self.assertIsNone(alice_get["dashboard_layout"])

        # Admin alice retains admin_status widget
        code, alice_put = self._request_json(
            "PUT",
            "/api/v1/auth/me/workspace-prefs",
            token=self.alice_token,
            body={
                "dashboard_layout": {
                    "version": 1,
                    "widgets": [
                        {"id": "admin_status", "size": "2x1"},
                        {"id": "cpu", "size": "1x1"},
                    ],
                }
            },
        )
        self.assertEqual(code, 200)
        self.assertEqual(
            alice_put["dashboard_layout"]["widgets"],
            [
                {"id": "admin_status", "size": "2x1"},
                {"id": "cpu", "size": "1x1"},
            ],
        )

        # Resetting bob's dashboard_layout to None clears layout while keeping recent_files/favorite_folders
        code, bob_reset = self._request_json(
            "PUT",
            "/api/v1/auth/me/workspace-prefs",
            token=self.bob_token,
            body={"dashboard_layout": None},
        )
        self.assertEqual(code, 200)
        self.assertIsNone(bob_reset["dashboard_layout"])
        self.assertEqual(len(bob_reset["recent_files"]), 1)
        self.assertEqual(len(bob_reset["favorite_folders"]), 1)

        # FastAPI router direct parity check (app/routers/auth.py)
        bob_jwt_payload = {"sub": "bob", "uid": self.bob_rec["id"], "role": "user", "tv": 1}
        alice_jwt_payload = {"sub": "alice", "uid": self.alice_rec["id"], "role": "admin", "tv": 1}

        router_bob_put = auth_router.update_my_workspace_prefs(
            WorkspacePrefsRequest(
                dashboard_layout={
                    "version": 1,
                    "widgets": [
                        {"id": "admin_status", "size": "2x1"},
                        {"id": "pinned_folders", "size": "1x2"},
                    ],
                }
            ),
            current_user=bob_jwt_payload,
        )
        self.assertEqual(
            router_bob_put["dashboard_layout"],
            {"version": 1, "widgets": [{"id": "pinned_folders", "size": "1x2"}]},
        )

        router_alice_get = auth_router.get_my_workspace_prefs(current_user=alice_jwt_payload)
        self.assertEqual(
            router_alice_get["dashboard_layout"]["widgets"][0],
            {"id": "admin_status", "size": "2x1"},
        )

    def test_02_dashboard_summary_trash_and_shared_rbac(self):
        # Unit check: missing .trash returns zeroes cleanly
        empty_trash = dashboard_service._query_trash_summary(self.storage_dir)
        self.assertEqual(empty_trash, {"count": 0, "total_bytes": 0})

        # Create sample files inside .trash
        trash_dir = os.path.join(self.storage_dir, ".trash")
        os.makedirs(trash_dir, exist_ok=True)
        with open(os.path.join(trash_dir, "old_report.txt"), "wb") as f:
            f.write(b"x" * 128)
        with open(os.path.join(trash_dir, "old_photo.jpg"), "wb") as f:
            f.write(b"y" * 256)

        # Unit check: bounded max_entries cap
        capped_trash = dashboard_service._query_trash_summary(self.storage_dir, max_entries=1)
        self.assertEqual(capped_trash["count"], 1)

        # Seed internal & public shares so shared_summary is exercised for both roles
        app_db.upsert_internal_share(
            owner_user_id=self.alice_rec["id"],
            owner_username="alice",
            target_path="DiskA",
            is_dir=True,
            grantee_user_id=self.bob_rec["id"],
            grantee_username="bob",
            role="viewer",
            db_path=self.db_path,
        )
        app_db.create_public_share(
            owner_user_id=self.alice_rec["id"],
            owner_username="alice",
            target_path="DiskA",
            is_dir=True,
            db_path=self.db_path,
        )

        # Admin alice: receives services, shared_summary, AND trash_summary
        code, alice_sum = self._request_json("GET", "/api/v1/dashboard/summary", token=self.alice_token)
        self.assertEqual(code, 200)
        self.assertIn("services", alice_sum)
        self.assertIn("shared_summary", alice_sum)
        self.assertIn("trash_summary", alice_sum)
        self.assertGreaterEqual(alice_sum["shared_summary"]["public_shares_count"], 1)
        self.assertGreaterEqual(alice_sum["trash_summary"]["count"], 2)
        self.assertGreater(alice_sum["trash_summary"]["total_bytes"], 0)

        # Standard user bob: receives shared_summary AND trash_summary, strictly NO services (SECH-03)
        code, bob_sum = self._request_json("GET", "/api/v1/dashboard/summary", token=self.bob_token)
        self.assertEqual(code, 200)
        self.assertNotIn("services", bob_sum)
        self.assertIn("shared_summary", bob_sum)
        self.assertIn("trash_summary", bob_sum)
        self.assertGreaterEqual(bob_sum["shared_summary"]["shared_with_me_count"], 1)
        self.assertGreaterEqual(bob_sum["trash_summary"]["count"], 2)
        self.assertGreater(bob_sum["trash_summary"]["total_bytes"], 0)

    def test_03_explorer_modular_dashboard_and_micro_animations(self):
        explorer_path = os.path.join(BACKEND_DIR, "app", "templates", "explorer.html")
        with open(explorer_path, "r", encoding="utf-8") as f:
            html_src = f.read()

        # Required Wave 2 MODD-01..MODD-05 & ANIM-02 markers
        required_tokens = [
            'id="btnDashEditMode"',
            'id="dashEditBar"',
            'id="addWidgetModal"',
            "data-widget-id",
            ".w-size-1x1",
            ".w-size-2x1",
            ".w-size-1x2",
            ".w-size-2x2",
            'id="dashGallerySlideshowCard"',
            'id="dashSharedSummaryCard"',
            'id="dashTrashSummaryCard"',
            'id="dashAdminStatusCard"',
            'id="dashPinnedFoldersCard"',
            'id="dashStorageBreakdownCard"',
            'id="dashRecentActivityCard"',
            "is-widget-dragging",
            "dashWidgetReveal",
            "prefers-reduced-motion",
            "buildThumbUrl",
        ]
        for tok in required_tokens:
            self.assertIn(tok, html_src, f"Missing required Phase 17 explorer.html marker: {tok}")

        # SECH-03: #dashAdminStatusCard must be empty in static HTML (no leaked admin UI markup)
        admin_card_match = re.search(
            r'<article\b[^>]*id="dashAdminStatusCard"[^>]*>([\s\S]*?)</article>',
            html_src,
        )
        self.assertIsNotNone(admin_card_match, "Expected <article id=\"dashAdminStatusCard\"> in explorer.html")
        self.assertEqual(
            admin_card_match.group(1).strip(),
            "",
            "SECH-03 violation: #dashAdminStatusCard must be empty in static HTML",
        )

        # Exact 10 '&v=4`' thumbnail cache literals
        self.assertEqual(html_src.count("&v=4`"), 10, "Expected exact 10 '&v=4`' literals in explorer.html")

        # Regression invariants: zero Unicode em-dash, zero video metadata preload
        self.assertNotIn("\u2014", html_src)
        self.assertNotIn("vid.preload = 'metadata'", html_src)

        # Zero duplicate DOM IDs and zero inline preventDefault()/stopPropagation() in HTML on*= attributes
        class _HtmlAuditParser(HTMLParser):
            def __init__(self):
                super().__init__()
                self.ids = []
                self.bad_inline_handlers = []

            def handle_starttag(self, tag, attrs):
                for name, val in attrs:
                    if name == "id" and val is not None:
                        self.ids.append(val)
                    if name.lower().startswith("on") and name.lower() != "onsubmit" and val:
                        if "preventDefault(" in val or "stopPropagation(" in val:
                            self.bad_inline_handlers.append((tag, name, val))

        audit = _HtmlAuditParser()
        audit.feed(html_src)
        self.assertEqual(len(audit.ids), len(set(audit.ids)), "Duplicate DOM IDs found in explorer.html")
        self.assertEqual(
            audit.bad_inline_handlers,
            [],
            f"Forbidden inline preventDefault/stopPropagation found: {audit.bad_inline_handlers}",
        )

        # Inline <script> syntax validation via node --check
        inline_scripts = [
            s for s in re.findall(r"<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)</script>", html_src, flags=re.IGNORECASE)
            if s.strip()
        ]
        self.assertGreater(len(inline_scripts), 0, "Expected at least one inline <script> block in explorer.html")
        node_bin = shutil.which("node")
        self.assertIsNotNone(node_bin, "node binary required for JS syntax verification")
        for idx, script_src in enumerate(inline_scripts):
            js_tmp = os.path.join(self.temp_dir, f"explorer_phase17_check_{idx}.js")
            with open(js_tmp, "w", encoding="utf-8") as f:
                f.write(script_src)
            chk = subprocess.run([node_bin, "--check", js_tmp], capture_output=True, text=True)
            self.assertEqual(chk.returncode, 0, f"node --check failed for inline script #{idx}:\n{chk.stderr}")

    def test_04_explorer_v230_14_bugfixes_and_ux_contracts(self):
        explorer_path = os.path.join(BACKEND_DIR, "app", "templates", "explorer.html")
        with open(explorer_path, "r", encoding="utf-8") as f:
            html_src = f.read()

        required_v230_tokens = [
            "#btnTopbarAccountHome { display: none !important; }",
            "ensureWidgetEditOverlay(slot, 'role_slot'",
            "bindWidgetCardHoldDrag",
            "animateDashGridFlip",
            "is-pointer-dragging",
            'id="accountSwitchSkeleton"',
            "showAccountSwitchSkeleton",
            "galleryStartOffset",
            "loadNewerGalleryMedia",
            "#galleryView .content-scroll::-webkit-scrollbar",
            "gallery-date-section",
            "box-shadow: 0 -2px 0 var(--bg-base);",
            'id="galleryAlbumsGrid"',
            "setGalleryMainTab",
            'id="btnGalleryMoreMenu"',
            'id="galleryMorePopover"',
            "toggleGalleryMorePopover",
            "has-viewer-open",
            "viewerRenderSeq",
            "viewerSwipeSeq",
            "viewerCarouselAnimTimer",
            'id="explorerLastOpenedSection"',
            "renderExplorerLastOpened",
            "favHeartPop",
            "itemFadeUp",
            "toastSlideIn",
            'id="gallerySubbar"',
            "gallery-subbar-tabs",
            "#dashGallerySlideshowCard .w-head { display: none !important; }",
            ".gallery-tile.is-timeline-lead",
            ".is-scrub-focus",
            "highlightScrubLeadTile",
            'id="galleryAlbumDetailView"',
            "closeGalleryAlbumDetail",
            "setGalleryGridSize",
            "grid-size-compact",
            "is-featured-lead",
            "findTimelineBucketForRatio",
            "markScrubTargetMonth",
            "js-w-slide-src",
            "setDashSlideshowSource",
            'id="switcherAdminSlot"',
            "js-admin-switcher-btn",
            "albumViewEnter",
            "dashSlideshowRenderedKey",
            "position: absolute;\n      inset: 0;\n      width: 100%;",
            "dash-slide-source-bar",
            "storySwitchCollection",
            'id="storySlideVideo"',
            "addEventListener('pointermove'",
            "touch-action: none;",
        ]
        for tok in required_v230_tokens:
            self.assertIn(tok, html_src, f"Missing required v2.3.0 fix token: {tok}")
        self.assertNotIn("btnStoryPrevCollection", html_src)
        self.assertNotIn("btnStoryNextCollection", html_src)

        for tok in ("shuffleSlideshowArray", "location_trip", "opts.location"):
            self.assertIn(tok, html_src, f"Missing required smart-mix/location token: {tok}")


if __name__ == "__main__":
    unittest.main()
