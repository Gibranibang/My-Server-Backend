import asyncio
import contextlib
import inspect
import json
import os
import shutil
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_ROOT not in sys.path:
    sys.path.insert(0, BACKEND_ROOT)


def _make_stubs():
    fastapi_mod = types.ModuleType("fastapi")
    responses_mod = types.ModuleType("fastapi.responses")
    pydantic_mod = types.ModuleType("pydantic")

    class _DependsMarker:
        def __init__(self, dependency=None):
            self.dependency = dependency

    class _FakeRouter:
        def __init__(self, prefix="", tags=None, dependencies=None):
            self.prefix = prefix
            self.tags = tags
            self.routes = []

        def _reg(self, method, path):
            def _dec(fn):
                self.routes.append((method, f"{self.prefix}{path}", fn))
                return fn
            return _dec

        def get(self, path, **kw): return self._reg("GET", path)
        def post(self, path, **kw): return self._reg("POST", path)
        def put(self, path, **kw): return self._reg("PUT", path)
        def patch(self, path, **kw): return self._reg("PATCH", path)
        def delete(self, path, **kw): return self._reg("DELETE", path)
        def head(self, path, **kw): return self._reg("HEAD", path)
        def websocket(self, path, **kw): return self._reg("WS", path)
        def api_route(self, path, methods=None, **kw): return self._reg(",".join(methods or ["GET"]), path)

    class _FakeHTTPException(Exception):
        def __init__(self, status_code=400, detail=""):
            super().__init__(detail)
            self.status_code = status_code
            self.detail = detail

    class _FakeStatus:
        HTTP_400_BAD_REQUEST = 400
        HTTP_401_UNAUTHORIZED = 401
        HTTP_403_FORBIDDEN = 403
        HTTP_404_NOT_FOUND = 404
        HTTP_409_CONFLICT = 409
        HTTP_413_REQUEST_ENTITY_TOO_LARGE = 413
        HTTP_415_UNSUPPORTED_MEDIA_TYPE = 415
        HTTP_429_TOO_MANY_REQUESTS = 429
        HTTP_503_SERVICE_UNAVAILABLE = 503
        HTTP_507_INSUFFICIENT_STORAGE = 507

    class _FakeResponse:
        def __init__(self, content=None, status_code=200, headers=None, media_type=None, path=None):
            self.content = content
            self.status_code = status_code
            self.headers = dict(headers or {})
            self.media_type = media_type
            self.path = path

    class _FakeStreamingResponse(_FakeResponse):
        pass

    class _FakeWebSocketDisconnect(Exception):
        pass

    class _FakeBaseModel:
        def __init__(self, **kw):
            for k, v in kw.items():
                setattr(self, k, v)

    fastapi_mod.APIRouter = _FakeRouter
    fastapi_mod.Body = lambda default=None, **kw: default
    fastapi_mod.Depends = lambda fn=None: _DependsMarker(fn)
    fastapi_mod.File = lambda default=None, **kw: default
    fastapi_mod.Form = lambda default=None, **kw: default
    fastapi_mod.Header = lambda default=None, **kw: default
    fastapi_mod.HTTPException = _FakeHTTPException
    fastapi_mod.Query = lambda default=None, **kw: default
    fastapi_mod.Request = object
    fastapi_mod.Response = _FakeResponse
    fastapi_mod.UploadFile = object
    fastapi_mod.WebSocket = object
    fastapi_mod.WebSocketDisconnect = _FakeWebSocketDisconnect
    fastapi_mod.status = _FakeStatus
    responses_mod.FileResponse = _FakeResponse
    responses_mod.HTMLResponse = _FakeResponse
    responses_mod.JSONResponse = _FakeResponse
    responses_mod.Response = _FakeResponse
    responses_mod.StreamingResponse = _FakeStreamingResponse
    pydantic_mod.BaseModel = _FakeBaseModel
    pydantic_mod.Field = lambda default=None, default_factory=None, **kw: (
        default_factory() if default_factory is not None else default
    )

    return {
        "fastapi": fastapi_mod,
        "fastapi.responses": responses_mod,
        "pydantic": pydantic_mod,
    }, _DependsMarker, _FakeHTTPException


def _load_fresh(module_names, stubs):
    saved_modules = {name: sys.modules.get(name) for name in module_names}
    parent_attrs = []
    for name in module_names:
        if "." in name:
            parent_name, attr = name.rsplit(".", 1)
            parent_mod = sys.modules.get(parent_name)
            if parent_mod is not None:
                had_attr = hasattr(parent_mod, attr)
                old_val = getattr(parent_mod, attr, None)
                parent_attrs.append((parent_mod, attr, had_attr, old_val))
        sys.modules.pop(name, None)

    ctx = patch.dict(sys.modules, stubs)
    ctx.start()
    loaded = []
    try:
        for name in module_names:
            loaded.append(__import__(name, fromlist=["*"]))
    except Exception:
        ctx.stop()
        for name, mod in saved_modules.items():
            if mod is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = mod
        for parent_mod, attr, had_attr, old_val in parent_attrs:
            if had_attr:
                setattr(parent_mod, attr, old_val)
            elif hasattr(parent_mod, attr):
                delattr(parent_mod, attr)
        raise

    def _restore():
        ctx.stop()
        for name, mod in saved_modules.items():
            if mod is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = mod
        for parent_mod, attr, had_attr, old_val in parent_attrs:
            if had_attr:
                setattr(parent_mod, attr, old_val)
            elif hasattr(parent_mod, attr):
                delattr(parent_mod, attr)

    return loaded, _restore


class _FakeWS:
    def __init__(self, messages=None, query_params=None, headers=None, on_receive=None):
        self._messages = list(messages or [])
        self.query_params = dict(query_params or {})
        self.headers = dict(headers or {})
        self.sent_json = []
        self.sent_text = []
        self.closed_codes = []
        self.accepted = False
        self._on_receive = on_receive

    async def accept(self):
        self.accepted = True

    async def send_json(self, payload):
        self.sent_json.append(payload)

    async def send_text(self, text):
        self.sent_text.append(text)

    async def receive_json(self):
        if self._on_receive is not None:
            return await self._on_receive()
        if not self._messages:
            raise asyncio.CancelledError()
        item = self._messages.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    async def receive_text(self):
        if self._on_receive is not None:
            return await self._on_receive()
        if not self._messages:
            raise asyncio.CancelledError()
        item = self._messages.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    async def close(self, code=1000):
        self.closed_codes.append(code)


class _FakeUpload:
    def __init__(self, data: bytes, filename="test.bin", content_type="image/png", chunk_size=None):
        self._data = data
        self._pos = 0
        self.filename = filename
        self.content_type = content_type
        self.read_calls = []

    async def read(self, size=-1):
        self.read_calls.append(size)
        if self._pos >= len(self._data):
            return b""
        if size is None or size < 0:
            chunk = self._data[self._pos:]
            self._pos = len(self._data)
            return chunk
        chunk = self._data[self._pos:self._pos + size]
        self._pos += len(chunk)
        return chunk


class Phase3MediaSyncRemoteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.storage_dir = os.path.join(self.tmp.name, "storage")
        self.data_dir = os.path.join(self.tmp.name, "data")
        self.db_path = os.path.join(self.data_dir, "myserver.db")
        os.makedirs(os.path.join(self.storage_dir, "DiskA", "Music"), exist_ok=True)
        os.makedirs(os.path.join(self.storage_dir, "DiskB", "Secret"), exist_ok=True)
        os.makedirs(os.path.join(self.storage_dir, ".trash"), exist_ok=True)
        with open(os.path.join(self.storage_dir, "DiskA", "Music", "ok.mp3"), "wb") as f:
            f.write(b"ID3ok")
        with open(os.path.join(self.storage_dir, "DiskA", "Music", "note.txt"), "wb") as f:
            f.write(b"not audio")
        with open(os.path.join(self.storage_dir, "DiskB", "Secret", "priv.mp3"), "wb") as f:
            f.write(b"ID3secret")
        with open(os.path.join(self.storage_dir, ".trash", "abc__del.mp3"), "wb") as f:
            f.write(b"ID3trash")
        with open(os.path.join(self.storage_dir, ".trash", ".trash_meta.json"), "w", encoding="utf-8") as f:
            json.dump({"abc__del.mp3": {"deleted_by": "bob", "orig_path": "DiskB/del.mp3"}}, f)

        self.stubs, self.DependsMarker, self.FakeHTTPException = _make_stubs()

        import app.config as cfg
        import app.database as db
        self.cfg = cfg
        self.db = db
        self.old_cfg = (cfg.DB_PATH, cfg.STORAGE_DIR, cfg.DATA_DIR)
        cfg.DB_PATH = self.db_path
        cfg.STORAGE_DIR = self.storage_dir
        cfg.DATA_DIR = self.data_dir
        db.init_db(self.db_path)
        db.create_or_update_user("admin", "AdminPass!1", role="admin", allowed_disks=[], db_path=self.db_path)
        db.create_or_update_user("alice", "AlicePass!1", role="user", allowed_disks=["DiskA"], db_path=self.db_path)
        db.create_or_update_user("bob", "BobPass!1", role="user", allowed_disks=["DiskB"], db_path=self.db_path)
        self.admin_rec = db.get_user_by_username("admin", db_path=self.db_path)
        self.alice_rec = db.get_user_by_username("alice", db_path=self.db_path)
        self.bob_rec = db.get_user_by_username("bob", db_path=self.db_path)

    def tearDown(self):
        self.cfg.DB_PATH, self.cfg.STORAGE_DIR, self.cfg.DATA_DIR = self.old_cfg
        self.tmp.cleanup()

    def test_music_sync_hijack_blocked_track_acl_nan_and_cal_timeout(self):
        (auth_mod, ms), restore = _load_fresh(["app.auth", "app.routers.music_sync"], self.stubs)
        self.addCleanup(restore)

        async def _run():
            ms._DEVICES.clear()
            ms._ROOMS.clear()
            with patch.object(ms, "STORAGE_DIR", self.storage_dir), \
                 patch.object(ms, "_authenticate_music_ws") as mock_auth, \
                 patch.object(ms, "list_music_saved_rooms", return_value=[]):
                # 1. Cross-account device_id hijack rejected with 4003
                mock_auth.return_value = dict(self.alice_rec)
                alice_ws = _FakeWS(
                    messages=[self.stubs["fastapi"].WebSocketDisconnect()],
                    query_params={"device_id": "shared_dev", "device_name": "AlicePhone"},
                )
                orig_alice_dev = ms._DeviceConn(
                    device_id="shared_dev",
                    user_id=self.alice_rec["id"],
                    username="alice",
                    display_name="Alice",
                    device_name="AlicePhone",
                    platform="android",
                    token_version=1,
                    ws=alice_ws,
                    role="user",
                    allowed_disks=["DiskA"],
                )
                ms._DEVICES["shared_dev"] = orig_alice_dev

                mock_auth.return_value = dict(self.bob_rec)
                bob_hijack_ws = _FakeWS(
                    query_params={"device_id": "shared_dev", "device_name": "EvilBob"},
                )
                await ms.music_sync_ws(bob_hijack_ws)
                self.assertIn(4003, bob_hijack_ws.closed_codes)
                self.assertIs(ms._DEVICES["shared_dev"], orig_alice_dev)
                self.assertEqual(alice_ws.closed_codes, [])

                # 2. Host room_create blocks non-audio & forbidden path & .trash, accepts valid audio with NaN pos guarded
                mock_auth.return_value = dict(self.alice_rec)
                host_ws = _FakeWS(
                    messages=[
                        {"type": "room_create", "track": {"source": "server", "path": "DiskA/Music/note.txt"}},
                        {"type": "room_create", "track": {"source": "server", "path": "DiskB/Secret/priv.mp3"}},
                        {"type": "room_create", "track": {"source": "server", "path": ".trash/abc__del.mp3"}},
                        {
                            "type": "room_create",
                            "code": "ROOM01",
                            "position_sec": float("nan"),
                            "track": {"source": "server", "path": "DiskA/Music/ok.mp3", "duration": float("inf")},
                        },
                        {"type": "room_sync", "track": {"source": "server", "path": "DiskB/Secret/priv.mp3"}, "is_playing": True},
                        {"type": "room_sync", "track": {"source": "server", "path": "DiskA/Music/note.txt"}, "is_playing": True},
                        self.stubs["fastapi"].WebSocketDisconnect(),
                    ],
                    query_params={"device_id": "alice_host", "device_name": "AliceHost"},
                )
                await ms.music_sync_ws(host_ws)
                err_codes = [m.get("code") for m in host_ws.sent_json if m.get("type") == "error"]
                self.assertEqual(err_codes, ["unsupported_format", "forbidden", "unsupported_format", "forbidden", "unsupported_format"])

                # 3. _safe_float / _safe_int reject NaN/Inf
                self.assertEqual(ms._safe_float(float("nan"), 1.5), 1.5)
                self.assertEqual(ms._safe_float(float("inf"), 2.0), 2.0)
                self.assertEqual(ms._safe_int(float("nan"), 0, lo=-500, hi=500), 0)
                self.assertEqual(ms._clamp_vol(float("inf"), 50), 50)

                # 4. Calibration timeout task cancels hung calibration and resumes playback
                t_ws = _FakeWS()
                t_dev = ms._DeviceConn(
                    device_id="cal_host", user_id=self.alice_rec["id"], username="alice",
                    display_name="Alice", device_name="Host", platform="web", token_version=1, ws=t_ws,
                )
                ms._DEVICES["cal_host"] = t_dev
                room = ms._RoomState(
                    code="CAL123", host_user_id=self.alice_rec["id"], host_username="alice",
                    host_display_name="Alice", host_token_version=1, host_device_id="cal_host",
                    track={"path": "DiskA/Music/ok.mp3", "source": "server"},
                    members={"cal_host"}, cal_id="cal_abc", cal_was_playing=True, cal_resume_pos=12.0,
                )
                ms._ROOMS["CAL123"] = room
                with patch.object(ms, "_CAL_TIMEOUT_SEC", 0.02):
                    await ms._calibration_timeout("CAL123", "cal_abc")
                self.assertEqual(room.cal_id, "")
                self.assertTrue(room.is_playing)
                self.assertAlmostEqual(room.position_sec, 12.0)
                self.assertTrue(any(m.get("type") == "room_calibrate_cancelled" for m in t_ws.sent_json))
                # Hard locks intact
                self.assertEqual(ms._PLAY_LEAD_SEC, 1.25)

        asyncio.run(_run())

    def test_music_autotag_control_plane_isolation_write_perm_and_db_release(self):
        (auth_mod, st_mod, at_mod), restore = _load_fresh(
            ["app.auth", "app.routers.storage", "app.routers.music_autotag"], self.stubs
        )
        self.addCleanup(restore)

        # Every endpoint uses get_control_plane_user
        for method, path, fn in at_mod.router.routes:
            sig = inspect.signature(fn)
            cu = sig.parameters["current_user"].default
            self.assertIs(cu.dependency, auth_mod.get_control_plane_user, f"{method} {path} not using get_control_plane_user")

        # _uid_from_user reads user_id / uid
        self.assertEqual(at_mod._uid_from_user({"user_id": 42}), 42)
        self.assertEqual(at_mod._uid_from_user({"uid": 77}), 77)

        st_mod._ensure_audio_tags_table(self.db_path)
        at_mod._ensure_autotag_tables(self.db_path)

        alice_cp = {"sub": "alice", "username": "alice", "uid": self.alice_rec["id"], "user_id": self.alice_rec["id"], "role": "user", "is_admin": False, "allowed_disks": ["DiskA"], "tv": 1}
        bob_cp = {"sub": "bob", "username": "bob", "uid": self.bob_rec["id"], "user_id": self.bob_rec["id"], "role": "user", "is_admin": False, "allowed_disks": ["DiskB"], "tv": 1}
        admin_cp = {"sub": "admin", "username": "admin", "uid": self.admin_rec["id"], "user_id": self.admin_rec["id"], "role": "admin", "is_admin": True, "allowed_disks": [], "tv": 1}

        # Bob cannot clear_all badges or dismiss Alice's track
        with self.assertRaises(at_mod.HTTPException) as ctx_clear:
            at_mod.dismiss_auto_tag_badge(at_mod.DismissAutoTagRequest(clear_all=True), current_user=bob_cp)
        self.assertEqual(ctx_clear.exception.status_code, 403)
        with self.assertRaises(at_mod.HTTPException) as ctx_path:
            at_mod.dismiss_auto_tag_badge(at_mod.DismissAutoTagRequest(path="DiskA/Music/ok.mp3"), current_user=bob_cp)
        self.assertEqual(ctx_path.exception.status_code, 403)

        # Create Alice's job & batch, verify Bob cannot read/undo/revert, and Alice loses write perm -> 403
        with self.db.get_db(self.db_path) as conn:
            now_ms = int(time.time() * 1000)
            conn.execute(
                "INSERT INTO music_autotag_jobs (id, user_id, scope_type, scope_label, options_json, status, created_at, updated_at) VALUES (?, ?, 'folder', 'Music', '{}', 'completed', ?, ?)",
                ("job_a", self.alice_rec["id"], now_ms, now_ms),
            )
            conn.execute(
                "INSERT INTO music_autotag_job_items (job_id, rel_path, status, confidence, best_candidate_json, checked, updated_at) VALUES (?, ?, 'high', 95, ?, 1, ?)",
                ("job_a", "DiskA/Music/ok.mp3", json.dumps({"title": "NewTitle", "artwork_url": "https://i.scdn.co/image/abc"}), now_ms),
            )
            conn.execute(
                "INSERT INTO music_meta_batches (id, user_id, batch_type, label, item_count, undone, created_at, undone_at) VALUES (?, ?, 'autotag', 'A', 1, 0, ?, 0)",
                ("bat_a", self.alice_rec["id"], now_ms),
            )
            conn.execute(
                "INSERT INTO music_meta_batch_items (batch_id, rel_path, before_meta_json, after_meta_json, before_cover_snapshot, had_cover_before, changed_cover, reverted) VALUES (?, ?, '{}', '{}', '', 0, 0, 0)",
                ("bat_a", "DiskA/Music/ok.mp3"),
            )
            conn.commit()

        # Verify SQLite connection is NOT open during _http_get_bytes_safe inside apply_autotag_job
        active_conns = {"count": 0}
        orig_get_db = at_mod.get_db

        @contextlib.contextmanager
        def tracking_get_db(*a, **kw):
            active_conns["count"] += 1
            try:
                with orig_get_db(*a, **kw) as c:
                    yield c
            finally:
                active_conns["count"] -= 1

        conns_during_http = []
        conns_during_ffmpeg = []

        def fake_http(*a, **kw):
            conns_during_http.append(active_conns["count"])
            return 200, b"\x89PNG\r\n\x1a\n" + b"0" * 32

        def fake_ffmpeg(*a, **kw):
            conns_during_ffmpeg.append(active_conns["count"])
            return True, ""

        with patch.object(at_mod, "get_db", side_effect=tracking_get_db), \
             patch.object(st_mod, "_http_get_bytes_safe", side_effect=fake_http), \
             patch.object(st_mod, "_write_audio_tags_via_ffmpeg", side_effect=fake_ffmpeg), \
             patch.object(st_mod, "_embed_cover_via_ffmpeg", side_effect=lambda *a, **kw: conns_during_ffmpeg.append(active_conns["count"])), \
             patch.object(st_mod, "_is_allowed_artwork_url", return_value=True):
            res = at_mod.apply_autotag_job(
                "job_a",
                at_mod.ApplyJobRequest(fill_empty_only=False, embed_into_file=True),
                current_user=alice_cp,
            )
        self.assertEqual(res["applied_count"], 1)
        self.assertEqual(conns_during_http, [0])
        self.assertTrue(conns_during_ffmpeg and all(v == 0 for v in conns_during_ffmpeg))

        # Bob cannot view or undo Alice's batch
        with self.assertRaises(at_mod.HTTPException) as ctx_bob:
            at_mod.undo_meta_batch("bat_a", current_user=bob_cp)
        self.assertEqual(ctx_bob.exception.status_code, 404)

        # If Alice loses write permission, undo & revert raise 403
        with patch.object(at_mod, "_check_write_perm", return_value=False):
            with self.assertRaises(at_mod.HTTPException) as ctx_undo:
                at_mod.undo_meta_batch("bat_a", current_user=alice_cp)
            self.assertEqual(ctx_undo.exception.status_code, 403)
            with self.assertRaises(at_mod.HTTPException) as ctx_rev:
                at_mod.revert_meta_batch_item("bat_a", 1, current_user=alice_cp)
            self.assertEqual(ctx_rev.exception.status_code, 403)

        # Admin can clear_all badges
        self.assertEqual(
            at_mod.dismiss_auto_tag_badge(at_mod.DismissAutoTagRequest(clear_all=True), current_user=admin_cp),
            {"status": "ok"},
        )

    def test_remote_auth_like_escape_and_ws_cleanup(self):
        (auth_mod, rem), restore = _load_fresh(["app.auth", "app.routers.remote"], self.stubs)
        self.addCleanup(restore)

        # All 6 HTTP endpoints use get_control_plane_user
        http_routes = [(m, p, fn) for m, p, fn in rem.router.routes if m != "WS"]
        self.assertEqual(len(http_routes), 6)
        for m, p, fn in http_routes:
            cu = inspect.signature(fn).parameters["current_user"].default
            self.assertIs(cu.dependency, auth_mod.get_control_plane_user, f"{m} {p} not using get_control_plane_user")

        # LIKE wildcard escaping: deleting/sharing "%" must NOT match arbitrary presets
        alice_cp = {"username": "alice", "sub": "alice"}
        rem.upsert_remote_preset({"id": "p1", "controller_type": "xbox", "name": "Mine", "payload": {"a": 1}}, current_user=alice_cp)
        rem.upsert_remote_preset({"id": "p_2", "controller_type": "xbox", "name": "Other", "payload": {"a": 2}}, current_user=alice_cp)
        del_res = rem.delete_remote_preset("%", controller_type="", current_user=alice_cp)
        self.assertEqual(del_res["deleted"], 0)
        with self.assertRaises(rem.HTTPException) as ctx_sh:
            rem.share_remote_preset("%", body=None, current_user=alice_cp)
        self.assertEqual(ctx_sh.exception.status_code, 404)
        self.assertEqual(len(rem.list_remote_presets("", current_user=alice_cp)["presets"]), 2)

        # Reconnect closes previous controller_ws, failed session_start cleans up controller_ws
        async def _run_ws():
            rem._REMOTE_AGENTS.clear()
            old_agent = _FakeWS()
            old_ctrl = _FakeWS()
            rem._REMOTE_AGENTS[("alice", "dev1")] = {
                "ws": old_agent, "device_name": "PC", "connected_at": 1, "controller_ws": old_ctrl,
            }
            new_agent = _FakeWS(messages=[self.stubs["fastapi"].WebSocketDisconnect()])
            with patch.object(rem, "_authenticate_ws", return_value=dict(self.alice_rec)):
                await rem.remote_agent_ws(new_agent, token="t", device_id="dev1", device_name="PC")
            self.assertIn(4001, old_ctrl.closed_codes)
            self.assertIn(4000, old_agent.closed_codes)

            class _BrokenAgentWS(_FakeWS):
                async def send_text(self, text):
                    raise RuntimeError("broken pipe")

            broken_agent = _BrokenAgentWS()
            rem._REMOTE_AGENTS[("alice", "dev2")] = {
                "ws": broken_agent, "device_name": "PC2", "connected_at": 1, "controller_ws": None,
            }
            ctrl_ws = _FakeWS()
            with patch.object(rem, "_authenticate_ws", return_value=dict(self.alice_rec)):
                await rem.remote_control_ws(ctrl_ws, token="t", target_device_id="dev2")
            self.assertIn(4004, ctrl_ws.closed_codes)
            self.assertIsNone(rem._REMOTE_AGENTS[("alice", "dev2")]["controller_ws"])

            # Dead agent timeout closes with 4008
            async def _hang():
                await asyncio.sleep(5)

            stale_agent = _FakeWS(on_receive=_hang)
            with patch.object(rem, "_authenticate_ws", return_value=dict(self.alice_rec)), \
                 patch.object(rem, "_AGENT_PING_INTERVAL_SEC", 0.02), \
                 patch.object(rem, "_AGENT_DEAD_TIMEOUT_SEC", 0.03):
                await rem.remote_agent_ws(stale_agent, token="t", device_id="dev3", device_name="PC3")
            self.assertIn(4008, stale_agent.closed_codes)

        asyncio.run(_run_ws())

    def test_video_player_non_ascii_semaphore_vtt_atomic_and_internal_share(self):
        (auth_mod, st_mod, vp), restore = _load_fresh(
            ["app.auth", "app.routers.storage", "app.routers.video_player"], self.stubs
        )
        self.addCleanup(restore)

        non_ascii_rel = "DiskA/Video 日本語/clip #1.mp4"
        abs_vid = os.path.join(self.storage_dir, "DiskA", "Video 日本語", "clip #1.mp4")
        os.makedirs(os.path.dirname(abs_vid), exist_ok=True)
        with open(abs_vid, "wb") as f:
            f.write(b"fake-mp4")

        # 1. Non-ASCII X-MyServer-Stream-Path percent-encoded & semaphore released on StreamingResponse init error
        class _FakeProc:
            def __init__(self):
                self.stdout = open(abs_vid, "rb")
                self.terminated = False

            def poll(self):
                return None if not self.terminated else 0

            def terminate(self):
                self.terminated = True

            def wait(self, timeout=2):
                return 0

        proc_box = {}

        def _fake_popen(*a, **kw):
            p = _FakeProc()
            proc_box["p"] = p
            return p

        with patch.object(vp, "_resolve_authorized_video_path", return_value=(self.admin_rec, non_ascii_rel, abs_vid)), \
             patch.object(vp.shutil, "which", return_value="/usr/bin/ffmpeg"), \
             patch.object(vp.subprocess, "Popen", side_effect=_fake_popen):
            resp = vp.api_stream_hybrid(path=non_ascii_rel, mode="remux", audio_index=0, start_sec=0.0, current_user={})
            self.assertEqual(resp.headers["X-MyServer-Stream-Path"], "DiskA/Video%20%E6%97%A5%E6%9C%AC%E8%AA%9E/clip%20%231.mp4")
            resp.headers["X-MyServer-Stream-Path"].encode("latin-1")
            # Consume generator to trigger cleanup
            list(resp.content)
            self.assertTrue(proc_box["p"].terminated)

        # Semaphore must not leak if StreamingResponse raises before generator starts
        with patch.object(vp, "_resolve_authorized_video_path", return_value=(self.admin_rec, non_ascii_rel, abs_vid)), \
             patch.object(vp.shutil, "which", return_value="/usr/bin/ffmpeg"), \
             patch.object(vp.subprocess, "Popen", side_effect=_fake_popen), \
             patch.object(vp, "StreamingResponse", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                vp.api_stream_hybrid(path=non_ascii_rel, mode="remux", audio_index=0, start_sec=0.0, current_user={})
        self.assertTrue(proc_box["p"].terminated)
        self.assertTrue(vp._TRANSCODE_SEMAPHORE.acquire(blocking=False))
        vp._TRANSCODE_SEMAPHORE.release()

        # 2. _extract_to_vtt_ffmpeg writes to .tmp.<pid> then os.replace
        out_vtt = os.path.join(self.tmp.name, "sub.vtt")
        seen_cmds = []

        def _fake_sub_run(cmd, **kw):
            seen_cmds.append(cmd)
            tmp_target = cmd[-1]
            with open(tmp_target, "w", encoding="utf-8") as fh:
                fh.write("WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nHi\n")
            return types.SimpleNamespace(returncode=0)

        with patch.object(vp.shutil, "which", return_value="/usr/bin/ffmpeg"), \
             patch.object(vp.subprocess, "run", side_effect=_fake_sub_run):
            ok = vp._extract_to_vtt_ffmpeg(abs_vid, out_vtt, sub_track_index=0)
        self.assertTrue(ok)
        self.assertTrue(seen_cmds[0][-1].endswith(f".tmp.{os.getpid()}"))
        self.assertTrue(os.path.isfile(out_vtt))

        # 3. internal_shares video allowed via resolve_effective_path_permission
        shared_dir = os.path.join(self.storage_dir, "DiskB", "Shared")
        os.makedirs(shared_dir, exist_ok=True)
        shared_vid = os.path.join(shared_dir, "movie.mp4")
        with open(shared_vid, "wb") as f:
            f.write(b"vid")
        self.db.upsert_internal_share(
            owner_user_id=self.bob_rec["id"],
            owner_username="bob",
            target_path="DiskB/Shared/movie.mp4",
            is_dir=False,
            grantee_user_id=self.alice_rec["id"],
            grantee_username="alice",
            role="viewer",
            db_path=self.db_path,
        )
        with patch.object(vp, "verify_active_jwt_user", return_value=dict(self.alice_rec)):
            _, rel_ok, _ = vp._resolve_authorized_video_path(
                {"sub": "alice"}, "DiskB/Shared/movie.mp4", require_exists=True
            )
            self.assertEqual(rel_ok, "DiskB/Shared/movie.mp4")

    def test_doc_scanner_ocr_admin_folder_acl_and_async_export(self):
        (auth_mod, ds), restore = _load_fresh(["app.auth", "app.routers.doc_scanner"], self.stubs)
        self.addCleanup(restore)

        # Non-admin blocked from POST /ocr/install
        with patch.object(ds, "_caller_acl", return_value=(self.alice_rec["id"], "alice", ["DiskA"], False)):
            with self.assertRaises(ds.HTTPException) as ctx_ocr:
                ds.install_doc_scanner_ocr(current_user={"sub": "alice"})
            self.assertEqual(ctx_ocr.exception.status_code, 403)

        # Custom MYSERVER_ADMIN_USERS honored
        with patch.dict(os.environ, {"MYSERVER_ADMIN_USERS": "alice"}), \
             patch.object(ds, "verify_active_jwt_user", return_value=dict(self.alice_rec)):
            _, _, _, is_adm = ds._caller_acl({"sub": "alice"})
            self.assertTrue(is_adm)

        # _validate_server_folder rejects root "" (when allowed_disks set), .trash, and maps ValueError -> 400
        with self.assertRaises(ds.HTTPException) as ctx_root:
            ds._validate_server_folder("", "alice", ["DiskA"], False)
        self.assertEqual(ctx_root.exception.status_code, 403)
        with self.assertRaises(ds.HTTPException) as ctx_trash:
            ds._validate_server_folder(".trash/sub", "alice", ["DiskA"], False)
        self.assertEqual(ctx_trash.exception.status_code, 403)
        with self.assertRaises(ds.HTTPException) as ctx_trav:
            ds._validate_server_folder("../escape", "alice", ["DiskA"], False)
        self.assertEqual(ctx_trav.exception.status_code, 400)

        # export_scanned_document enforces chunked read bound and uses asyncio.to_thread
        called_to_thread = []
        orig_to_thread = asyncio.to_thread

        async def _spy_to_thread(fn, *a, **kw):
            called_to_thread.append(getattr(fn, "__name__", str(fn)))
            return await orig_to_thread(fn, *a, **kw)

        def _fake_psp(*a, **kw):
            return ([("pdf", b"%PDF-1.4", "application/pdf")], False, "", "")
        _fake_psp.__name__ = "process_scan_pages"

        up = _FakeUpload(b"fake-img", filename="p1.jpg", content_type="image/jpeg")
        with patch.object(ds, "_caller_acl", return_value=(self.alice_rec["id"], "alice", ["DiskA"], False)), \
             patch.object(ds, "process_scan_pages", new=_fake_psp), \
             patch.object(ds.asyncio, "to_thread", side_effect=_spy_to_thread):
            res = asyncio.run(ds.export_scanned_document(
                meta_json=json.dumps({"filename": "Test", "format": "pdf", "save_mode": "local"}),
                pages=[up],
                current_user={"sub": "alice"},
            ))
        self.assertEqual(res["status"], "ok")
        self.assertIn("process_scan_pages", called_to_thread)
        self.assertTrue(all(s <= 64 * 1024 for s in up.read_calls))

        # Oversized upload rejected early without unbounded read
        big_up = _FakeUpload(b"x" * 2048, filename="big.jpg", content_type="image/jpeg")
        with patch.object(ds, "_caller_acl", return_value=(self.alice_rec["id"], "alice", ["DiskA"], False)), \
             patch.object(ds, "MAX_UPLOAD_BYTES_PER_PAGE", 100):
            with self.assertRaises(ds.HTTPException) as ctx_big:
                asyncio.run(ds.export_scanned_document(
                    meta_json=json.dumps({"filename": "Big", "format": "pdf", "save_mode": "local"}),
                    pages=[big_up],
                    current_user={"sub": "alice"},
                ))
        self.assertEqual(ctx_big.exception.status_code, 400)
        self.assertLessEqual(sum(big_up.read_calls), 101)

    def test_music_automove_clipboard_lyrics_library_vm_scheduler_and_mobile_share(self):
        (auth_mod, am, clip, lyr, mlib, vms, msh), restore = _load_fresh(
            [
                "app.auth",
                "app.routers.music_automove",
                "app.routers.clipboard",
                "app.routers.lyrics",
                "app.routers.music_library",
                "app.services.vm_scheduler",
                "app.routers.mobile_share",
            ],
            self.stubs,
        )
        self.addCleanup(restore)

        # 1. music_automove: skipped on empty paths, no "idle" row in logs, live ACL check
        am.init_automove_tables(self.db_path)
        res_skip = am.execute_automove_rule(self.alice_rec["id"], storage_root=self.storage_dir, db_path=self.db_path, notify=False)
        self.assertEqual(res_skip["status"], "skipped")
        logs_after_skip = am.get_logs_for_user(self.alice_rec["id"], db_path=self.db_path)
        self.assertEqual(logs_after_skip[0]["status"], "skipped")

        os.makedirs(os.path.join(self.storage_dir, "DiskA", "EmptyWatch"), exist_ok=True)
        os.makedirs(os.path.join(self.storage_dir, "DiskA", "DestMusic"), exist_ok=True)
        am.upsert_rule(
            self.alice_rec["id"], enabled=True, source_path="DiskA/EmptyWatch", dest_path="DiskA/DestMusic",
            interval_minutes=15, conflict_mode="replace_always", bandwidth_mbps=40,
            updated_by="alice", storage_root=self.storage_dir, db_path=self.db_path,
        )
        before_cnt = len(am.get_logs_for_user(self.alice_rec["id"], db_path=self.db_path))
        res_idle = am.execute_automove_rule(self.alice_rec["id"], storage_root=self.storage_dir, db_path=self.db_path, notify=False)
        self.assertEqual(res_idle["status"], "idle")
        self.assertEqual(len(am.get_logs_for_user(self.alice_rec["id"], db_path=self.db_path)), before_cnt)
        self.assertEqual(am.get_rule_for_user(self.alice_rec["id"], db_path=self.db_path)["last_status"], "idle")

        # Live ACL revocation blocks execution
        with patch.object(self.db, "get_user_by_id", return_value={**self.alice_rec, "allowed_disks": "[]"}), \
             patch.object(am, "get_user_by_id", return_value={**self.alice_rec, "allowed_disks": "[]"}):
            res_denied = am.execute_automove_rule(self.alice_rec["id"], storage_root=self.storage_dir, db_path=self.db_path, notify=False)
        self.assertEqual(res_denied["status"], "error")

        # _is_admin_rec uses app.config.is_admin_username
        with patch.dict(os.environ, {"MYSERVER_ADMIN_USERS": "alice"}):
            self.assertTrue(am._is_admin_rec(self.alice_rec))

        # 2. clipboard: MIME allowlist, bounded chunked read, nosniff, delete publishes SSE
        class _FakeMultipartReq:
            headers = {"content-type": "multipart/form-data"}
            def __init__(self, up): self._up = up
            async def form(self): return {"file": self._up, "device_name": "Phone"}

        events = []
        with patch.object(clip, "verify_active_jwt_user", return_value=dict(self.alice_rec)), \
             patch.object(clip, "publish_realtime_event", side_effect=lambda *a, **kw: events.append((a, kw))):
            # Reject text/html SVG upload
            bad_up = _FakeUpload(b"<svg/>", filename="x.svg", content_type="image/svg+xml")
            with self.assertRaises(clip.HTTPException) as ctx_mime:
                asyncio.run(clip.push_clipboard(_FakeMultipartReq(bad_up), current_user={"username": "alice"}))
            self.assertEqual(ctx_mime.exception.status_code, 415)

            # Accept valid PNG and verify nosniff + delete event
            ok_up = _FakeUpload(b"\x89PNG\r\n\x1a\n1234", filename="shot.png", content_type="image/png")
            pushed = asyncio.run(clip.push_clipboard(_FakeMultipartReq(ok_up), current_user={"username": "alice"}))
            cid = pushed["item"]["id"]
            self.assertTrue(all(s <= 64 * 1024 for s in ok_up.read_calls))
            img_resp = asyncio.run(clip.get_clipboard_image(cid, current_user={"username": "alice"}))
            self.assertEqual(img_resp.headers.get("X-Content-Type-Options"), "nosniff")
            asyncio.run(clip.delete_clipboard_item(cid, current_user={"username": "alice"}))
            self.assertTrue(any(kw.get("target_username") == "alice" and a[1].get("deleted_id") == cid for a, kw in events))

        # 3. lyrics: quotes slashes with safe=""
        seen_urls = []
        with patch.object(lyr, "_http_get_json", side_effect=lambda u, **kw: (seen_urls.append(u), (404, {}))[1]):
            lyr._fetch_lyrics_ovh("A/B", "AC/DC", "", 180.0, "")
        self.assertIn("AC%2FDC/A%2FB", seen_urls[0])

        # 4. music_library uses app_config.is_admin_username
        with patch.dict(os.environ, {"MYSERVER_ADMIN_USERS": "alice"}), \
             patch.object(mlib, "verify_active_jwt_user", return_value=dict(self.alice_rec)), \
             patch.object(mlib, "_scan_server_audio_tree", return_value={"tracks": []}) as mock_scan:
            mlib.scan_my_server_music_library(req=None, current_user={"sub": "alice"})
            self.assertTrue(mock_scan.call_args.args[4])

        # 5. vm_scheduler drift-compensated sleep catches up instead of fixed 25s
        sleeps = []
        clock = {"t": 100.0}

        def _slow_vms():
            clock["t"] += 38.0
            return []

        async def _fake_sleep(sec):
            sleeps.append(sec)
            vms._scheduler_running = False

        vms._scheduler_running = True
        with patch.object(vms, "get_all_managed_vms", side_effect=_slow_vms), \
             patch.object(vms.time, "monotonic", side_effect=lambda: clock["t"]), \
             patch.object(vms.asyncio, "sleep", side_effect=_fake_sleep):
            asyncio.run(vms.vm_scheduler_worker_loop())
        self.assertEqual(sleeps, [0.5])

        # Also check normal fast poll (2s elapsed -> sleeps 23s, not 25s)
        sleeps.clear()
        clock["t"] = 200.0

        def _fast_vms():
            clock["t"] += 2.0
            return []

        vms._scheduler_running = True
        with patch.object(vms, "get_all_managed_vms", side_effect=_fast_vms), \
             patch.object(vms.time, "monotonic", side_effect=lambda: clock["t"]), \
             patch.object(vms.asyncio, "sleep", side_effect=_fake_sleep):
            asyncio.run(vms.vm_scheduler_worker_loop())
        self.assertEqual(sleeps, [23.0])

        # 6. mobile_share offloads open/write/replace to asyncio.to_thread
        thread_calls = []
        orig_tt = asyncio.to_thread

        async def _spy_ms_tt(fn, *a, **kw):
            thread_calls.append(getattr(fn, "__name__", str(fn)))
            return await orig_tt(fn, *a, **kw)

        class _FakeDirectReq:
            def __init__(self, up): self._up = up
            async def form(self): return {"file": self._up, "device_name": "PC"}

        with patch.object(msh, "verify_active_jwt_user", return_value=dict(self.alice_rec)), \
             patch.object(msh, "_STAGE_DIR", os.path.join(self.tmp.name, "ms_stage")), \
             patch.object(msh, "_CHUNKS_DIR", os.path.join(self.tmp.name, "ms_chunks")), \
             patch.object(msh, "publish_realtime_event"), \
             patch.object(msh.asyncio, "to_thread", side_effect=_spy_ms_tt):
            up = _FakeUpload(b"hello-mobile", filename="demo.txt", content_type="text/plain")
            res_ms = asyncio.run(msh.direct_upload_mobile_share(_FakeDirectReq(up), current_user={"username": "alice"}))
            self.assertEqual(res_ms["status"], "ok")
            self.assertIn("open", thread_calls)
            self.assertIn("write", thread_calls)
            self.assertIn("replace", thread_calls)

            # Also verify upload_mobile_share_chunk offloads open/write/replace
            thread_calls.clear()
            msh._SESSIONS["sess1234"] = {"user": "alice", "updated_at": int(time.time())}
            up_ch = _FakeUpload(b"chunk-data", filename="part.bin", content_type="application/octet-stream")
            res_ch = asyncio.run(msh.upload_mobile_share_chunk("sess1234", chunk_index=0, file=up_ch, current_user={"username": "alice"}))
            self.assertEqual(res_ch["status"], "ok")
            self.assertIn("open", thread_calls)
            self.assertIn("write", thread_calls)
            self.assertIn("replace", thread_calls)


if __name__ == "__main__":
    unittest.main()
