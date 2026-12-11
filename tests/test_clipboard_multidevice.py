import hashlib
import os
import sys
import time
import types
import unittest


def _load_clipboard_module():
    try:
        from app.routers import clipboard as clip_mod
        return clip_mod, True
    except ModuleNotFoundError:
        # Lightweight stub so tests also run in minimal environments without fastapi installed.
        fastapi_mod = types.ModuleType("fastapi")
        responses_mod = types.ModuleType("fastapi.responses")

        class _FakeRoute:
            def __init__(self, path, method):
                self.path = path
                self.methods = {method}

        class _FakeRouter:
            def __init__(self, prefix="", tags=None):
                self.prefix = prefix
                self.routes = []

            def _add(self, method, path):
                def _dec(fn):
                    self.routes.append(_FakeRoute(f"{self.prefix}{path}", method))
                    return fn
                return _dec

            def post(self, path): return self._add("POST", path)
            def get(self, path): return self._add("GET", path)
            def delete(self, path): return self._add("DELETE", path)

        class _FakeHTTPException(Exception):
            def __init__(self, status_code=400, detail=""):
                super().__init__(detail)
                self.status_code = status_code
                self.detail = detail

        fastapi_mod.APIRouter = _FakeRouter
        fastapi_mod.Depends = lambda x: x
        fastapi_mod.File = lambda *a, **kw: None
        fastapi_mod.Form = lambda *a, **kw: None
        fastapi_mod.HTTPException = _FakeHTTPException
        fastapi_mod.Request = object
        fastapi_mod.UploadFile = object
        responses_mod.Response = object
        sys.modules["fastapi"] = fastapi_mod
        sys.modules["fastapi.responses"] = responses_mod
        prev_auth = sys.modules.get("app.auth")
        auth_mod = types.ModuleType("app.auth")
        auth_mod.get_current_user = lambda: {}
        auth_mod.publish_realtime_event = lambda *a, **kw: None
        auth_mod.verify_active_jwt_user = lambda *a, **kw: None
        sys.modules["app.auth"] = auth_mod
        try:
            from app.routers import clipboard as clip_mod
        finally:
            if prev_auth is None:
                sys.modules.pop("app.auth", None)
            else:
                sys.modules["app.auth"] = prev_auth
            sys.modules.pop("fastapi", None)
            sys.modules.pop("fastapi.responses", None)
        return clip_mod, False


clip_mod, _HAS_FASTAPI = _load_clipboard_module()


class TestClipboardMultiDeviceAndTTL(unittest.TestCase):
    def setUp(self):
        self.user_k = "test_clip_user"
        with clip_mod._CLIP_LOCK:
            old = clip_mod._CLIP_STORE.pop(self.user_k, [])
        for it in old:
            clip_mod._remove_file_safe(it.get("file_path"))

    def tearDown(self):
        with clip_mod._CLIP_LOCK:
            old = clip_mod._CLIP_STORE.pop(self.user_k, [])
        for it in old:
            clip_mod._remove_file_safe(it.get("file_path"))

    def test_public_item_includes_device_id_and_content_hash(self):
        text = "hello multi-device"
        h = hashlib.sha256(text.encode("utf-8")).hexdigest()
        item = {
            "id": "abc123",
            "kind": "text",
            "text": text,
            "device_name": "Pixel 8",
            "device_id": "dev-uuid-1",
            "content_hash": h,
            "created_at": int(time.time()),
        }
        pub = clip_mod._public_item(item)
        self.assertEqual(pub["device_id"], "dev-uuid-1")
        self.assertEqual(pub["device_name"], "Pixel 8")
        self.assertEqual(pub["content_hash"], h)

    def test_public_item_backward_compatible_without_device_id(self):
        item = {
            "id": "legacy1",
            "kind": "text",
            "text": "legacy",
            "device_name": "Android",
            "created_at": int(time.time()),
        }
        pub = clip_mod._public_item(item)
        self.assertEqual(pub["device_id"], "")
        self.assertEqual(pub["content_hash"], "")

    def test_ttl_24h_prunes_expired_items_and_deletes_file(self):
        now = int(time.time())
        expired_file = os.path.join(clip_mod._CLIP_MEDIA_DIR, f"{self.user_k}_expired_test.bin")
        with open(expired_file, "wb") as f:
            f.write(b"fake-png-bytes")

        expired_item = {
            "id": "exp1",
            "kind": "image",
            "file_path": expired_file,
            "device_name": "Laptop A",
            "device_id": "dev-a",
            "content_hash": "deadbeef",
            "created_at": now - clip_mod._CLIP_TTL_SECONDS - 10,
        }
        fresh_item = {
            "id": "fresh1",
            "kind": "text",
            "text": "still valid",
            "device_name": "Laptop B",
            "device_id": "dev-b",
            "content_hash": "cafebabe",
            "created_at": now - 60,
        }
        with clip_mod._CLIP_LOCK:
            clip_mod._CLIP_STORE[self.user_k] = [fresh_item, expired_item]
            clip_mod._prune_expired_locked(self.user_k, now_ts=now)
            remaining = list(clip_mod._CLIP_STORE[self.user_k])

        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0]["id"], "fresh1")
        self.assertFalse(os.path.exists(expired_file))

    def test_clear_history_route_precedes_clip_id_delete_route(self):
        delete_paths = [
            r.path for r in clip_mod.router.routes
            if hasattr(r, "methods") and "DELETE" in r.methods
        ]
        self.assertIn("/api/v1/clipboard/history", delete_paths)
        self.assertIn("/api/v1/clipboard/{clip_id}", delete_paths)
        self.assertLess(
            delete_paths.index("/api/v1/clipboard/history"),
            delete_paths.index("/api/v1/clipboard/{clip_id}"),
        )

    def test_clipboard_sse_events_isolated_to_owner_username(self):
        if not _HAS_FASTAPI:
            return
        import asyncio
        from unittest import mock
        from app import auth as auth_mod

        q_alice = asyncio.Queue()
        q_bob = asyncio.Queue()
        auth_mod.subscribe_realtime_events("sub-alice", q_alice, loop=None, meta={"username": "alice", "device_id": "d-a"})
        auth_mod.subscribe_realtime_events("sub-bob", q_bob, loop=None, meta={"username": "bob", "device_id": "d-b"})
        try:
            class _FakeReq:
                headers = {"content-type": "application/json"}

                async def json(self):
                    return {"kind": "text", "text": "rahasia-alice", "device_name": "PC-Alice", "device_id": "pc-a"}

            with mock.patch.object(clip_mod, "verify_active_jwt_user", return_value=None):
                res = asyncio.run(clip_mod.push_clipboard(_FakeReq(), current_user={"username": "Alice", "sub": "Alice"}))
            self.assertEqual(res["status"], "ok")
            self.assertEqual(q_alice.qsize(), 1)
            self.assertEqual(q_bob.qsize(), 0)
            evt = q_alice.get_nowait()
            self.assertEqual(evt["data"]["user"], "alice")
            self.assertEqual(evt["data"]["item"]["text"], "rahasia-alice")

            with mock.patch.object(clip_mod, "verify_active_jwt_user", return_value=None):
                asyncio.run(clip_mod.clear_clipboard_history(current_user={"username": "Alice", "sub": "Alice"}))
            self.assertEqual(q_alice.qsize(), 1)
            self.assertEqual(q_bob.qsize(), 0)
        finally:
            auth_mod.unsubscribe_realtime_events("sub-alice")
            auth_mod.unsubscribe_realtime_events("sub-bob")
            with clip_mod._CLIP_LOCK:
                clip_mod._CLIP_STORE.pop("alice", None)


if __name__ == "__main__":
    unittest.main()
