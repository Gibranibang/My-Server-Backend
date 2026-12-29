import importlib
import os
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_ROOT not in sys.path:
    sys.path.insert(0, BACKEND_ROOT)


FULL_SYNCED_LRC = "\n".join([
    "[00:10.00] Line one of the song",
    "[00:25.00] Line two of the song",
    "[00:40.00] Line three of the song",
    "[00:55.00] Line four of the song",
    "[01:10.00] Line five of the song",
    "[01:30.00] Line six of the song",
    "[01:50.00] Line seven of the song",
    "[02:10.00] Line eight of the song",
    "[02:35.00] Line nine closing chorus",
])

INCOMPLETE_SYNCED_LRC = "\n".join([
    "[00:05.00] First line only",
    "[00:12.00] Second line only",
    "[00:19.00] Third line truncated...",
])

PLAIN_UNSYNCED_LYRICS = "\n".join([
    "Verse one plain text line",
    "Verse two plain text line",
    "Chorus one plain text line",
    "Chorus two plain text line",
    "Verse three plain text line",
    "Verse four plain text line",
    "Bridge one plain text line",
    "Bridge two plain text line",
    "Outro line plain text",
])


class _FakeReq:
    def __init__(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)


class TestLyricsSmartFilter(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmp.name, "lyrics.db")
        self.storage_dir = os.path.join(self._tmp.name, "storage")
        os.makedirs(self.storage_dir, exist_ok=True)
        self.audio_path = os.path.join(self.storage_dir, "song.mp3")
        with open(self.audio_path, "wb") as f:
            f.write(b"ID3")

        self.db_mod = importlib.import_module("app.database")
        self._orig_db = self.db_mod.DB_PATH
        self.db_mod.DB_PATH = self.db_path
        self.db_mod.init_db(self.db_path)
        self.user = self.db_mod.create_or_update_user(
            "lyricuser", "StrongPass1!", role="admin", allowed_disks=[], db_path=self.db_path
        )

        # Fake storage module helpers referenced inside lookup_lyrics / select_lyrics_provider
        fake_storage = types.ModuleType("app.routers.storage")
        fake_storage._resolve_authenticated_acl = lambda u, a, b: ("lyricuser", [], True)
        fake_storage._resolve_storage_or_400 = lambda root, p: (p, os.path.join(root, p))
        fake_storage._resolve_thumb_permission_cached = lambda *a, **kw: True
        fake_storage._resolve_caller_user_record = lambda u, e: self.user
        fake_storage.resolve_effective_path_permission = lambda *a, **kw: {"level": "owner"}

        self._patches = [
            patch.dict(sys.modules, {"app.routers.storage": fake_storage}),
        ]
        for p in self._patches:
            p.start()

        sys.modules.pop("app.routers.lyrics", None)
        self.lyr = importlib.import_module("app.routers.lyrics")
        self.lyr._db_path = lambda: self.db_path
        self.lyr._storage_dir = lambda: self.storage_dir
        self.lyr.verify_active_jwt_user = lambda *a, **kw: self.user
        self.lyr._LYRICS_DB_READY.clear()
        self.lyr._ensure_lyrics_tables(self.db_path)

    def tearDown(self):
        sys.modules.pop("app.routers.lyrics", None)
        for p in reversed(self._patches):
            p.stop()
        self.db_mod.DB_PATH = self._orig_db
        self._tmp.cleanup()

    def _set_embedded(self, text):
        with self.db_mod.get_db(self.db_path) as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS audio_track_tags (rel_path TEXT PRIMARY KEY, lyrics TEXT NOT NULL DEFAULT '')"
            )
            conn.execute(
                "INSERT OR REPLACE INTO audio_track_tags (rel_path, lyrics) VALUES ('song.mp3', ?)",
                (text,),
            )
            conn.commit()

    def _make_lookup_req(self, **kw):
        defaults = dict(
            track_key="tk_song_1",
            path="song.mp3",
            title="Test Song",
            artist="Test Artist",
            album="",
            duration=180.0,
            query="",
            force=False,
            enabled_providers=["lrclib"],
            save_lrc=False,
        )
        defaults.update(kw)
        return _FakeReq(**defaults)

    def test_evaluate_lyrics_quality_distinguishes_complete_vs_incomplete_vs_plain(self):
        q_full = self.lyr._evaluate_lyrics_quality(FULL_SYNCED_LRC, "", True, 180.0)
        q_inc = self.lyr._evaluate_lyrics_quality(INCOMPLETE_SYNCED_LRC, "", True, 180.0)
        q_plain = self.lyr._evaluate_lyrics_quality("", PLAIN_UNSYNCED_LYRICS, False, 180.0)
        self.assertTrue(q_full["is_complete_synced"])
        self.assertEqual(q_full["quality_tier"], 3)
        self.assertFalse(q_inc["is_complete_synced"])
        self.assertTrue(q_inc["truncated"])
        self.assertFalse(q_plain["is_complete_synced"])
        self.assertEqual(q_plain["quality_tier"], 1)

    def test_unsynced_embedded_auto_upgrades_to_complete_synced_provider(self):
        self._set_embedded(PLAIN_UNSYNCED_LYRICS)
        online_calls = []

        def fake_dispatch(pid, *args):
            online_calls.append(pid)
            return self.lyr._found("lrclib", FULL_SYNCED_LRC, PLAIN_UNSYNCED_LYRICS, True, "Test Song", "Test Artist", 180.0)

        with patch.object(self.lyr, "_dispatch_provider", side_effect=fake_dispatch):
            res = self.lyr.lookup_lyrics(self._make_lookup_req(), current_user={"sub": "lyricuser"})

        self.assertIn("lrclib", online_calls)
        self.assertEqual(res["active_provider"], "lrclib")
        self.assertTrue(res["is_synced"])
        emb_p = next(p for p in res["providers"] if p["id"] == "embedded")
        self.assertEqual(emb_p["note"], "Unsynced")

    def test_incomplete_synced_embedded_auto_upgrades_and_manual_select_pins_it(self):
        self._set_embedded(INCOMPLETE_SYNCED_LRC)
        online_calls = []

        def fake_dispatch(pid, *args):
            online_calls.append(pid)
            return self.lyr._found("lrclib", FULL_SYNCED_LRC, PLAIN_UNSYNCED_LYRICS, True, "Test Song", "Test Artist", 180.0)

        with patch.object(self.lyr, "_dispatch_provider", side_effect=fake_dispatch):
            res1 = self.lyr.lookup_lyrics(self._make_lookup_req(), current_user={"sub": "lyricuser"})
        self.assertEqual(res1["active_provider"], "lrclib")
        emb_p = next(p for p in res1["providers"] if p["id"] == "embedded")
        self.assertEqual(emb_p["note"], "Incomplete")

        # User manually switches to embedded -> must persist as manual pin
        sel = self.lyr.select_lyrics_provider(
            _FakeReq(track_key="tk_song_1", path="song.mp3", provider="embedded", save_lrc=False),
            current_user={"sub": "lyricuser"},
        )
        self.assertEqual(sel["active_provider"], "embedded")

        online_calls.clear()
        with patch.object(self.lyr, "_dispatch_provider", side_effect=fake_dispatch):
            res2 = self.lyr.lookup_lyrics(self._make_lookup_req(), current_user={"sub": "lyricuser"})
        self.assertEqual(res2["active_provider"], "embedded")
        self.assertEqual(online_calls, [])

    def test_complete_synced_embedded_fast_paths_without_online_lookup(self):
        self._set_embedded(FULL_SYNCED_LRC)
        with patch.object(self.lyr, "_dispatch_provider") as mock_disp:
            res = self.lyr.lookup_lyrics(self._make_lookup_req(), current_user={"sub": "lyricuser"})
        self.assertEqual(res["active_provider"], "embedded")
        self.assertTrue(res["is_synced"])
        mock_disp.assert_not_called()


if __name__ == "__main__":
    unittest.main()
