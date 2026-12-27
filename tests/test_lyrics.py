import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = str(Path(__file__).resolve().parent.parent)
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app.database import create_or_update_user, get_user_by_username, init_db
from app.routers import lyrics as lyrics_mod


class LyricsEngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.storage_dir = Path(self.tmp.name) / "storage"
        self.music_dir = self.storage_dir / "Music"
        self.music_dir.mkdir(parents=True, exist_ok=True)
        self.track_path = self.music_dir / "Demo Song.mp3"
        self.track_path.write_bytes(b"ID3" + b"\x00" * 64)
        self.db_path = str(Path(self.tmp.name) / "lyrics.db")
        init_db(self.db_path)
        create_or_update_user("admin1", "AdminPass123!", role="admin", allowed_disks=[], db_path=self.db_path)
        self.admin = get_user_by_username("admin1", db_path=self.db_path)
        self.admin_jwt = {
            "sub": "admin1", "username": "admin1", "user_id": self.admin["id"],
            "role": "admin", "allowed_disks": [], "token_version": 1,
        }
        lyrics_mod._LYRICS_DB_READY.discard(self.db_path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_ttml_to_lrc_and_xxe_safety(self):
        ttml = """<?xml version="1.0"?>
        <tt xmlns="http://www.w3.org/ns/ttml"><body><div>
          <p begin="00:01:02.500"><span>Hello</span> <span>world</span></p>
          <p begin="12.3s">Opening line</p>
        </div></body></tt>"""
        lrc, synced = lyrics_mod._ttml_to_lrc(ttml)
        self.assertTrue(synced)
        self.assertIn("[00:12.30]Opening line", lrc)
        self.assertIn("[01:02.50]Hello world", lrc)
        bad, synced_bad = lyrics_mod._ttml_to_lrc("<!DOCTYPE foo><tt><p begin='1s'>x</p></tt>")
        self.assertFalse(synced_bad)
        self.assertEqual(bad, "")

    def test_query_cleanup_and_waterfall_lookup_select_timing(self):
        self.assertEqual(
            lyrics_mod._build_default_query("Shania Yan (256k) [Official Video]", "Artist feat. Guest"),
            "Artist Shania Yan",
        )

        def fake_dispatch(pid, title, artist, album, duration, query, genius_token):
            if pid == "lrclib":
                return lyrics_mod._found("lrclib", "[00:05.00]Line A\n[00:10.00]Line B", "Line A\nLine B", True, "Demo Song", "Tester", 180.0)
            if pid == "kugou":
                return lyrics_mod._found("kugou", "[00:06.00]KuGou A", "KuGou A", True, "Demo Song", "Tester", 180.0)
            return lyrics_mod._miss(pid)

        with patch.object(lyrics_mod, "_db_path", return_value=self.db_path), \
             patch.object(lyrics_mod, "_storage_dir", return_value=str(self.storage_dir)), \
             patch("app.database.DB_PATH", self.db_path), \
             patch("app.routers.lyrics.verify_active_jwt_user", return_value=self.admin), \
             patch.object(lyrics_mod, "_dispatch_provider", side_effect=fake_dispatch):
            res = lyrics_mod.lookup_lyrics(
                lyrics_mod.LyricsLookupRequest(
                    track_key="server:Music/Demo Song.mp3",
                    path="Music/Demo Song.mp3",
                    title="Demo Song (128k)",
                    artist="Tester",
                    duration=180.0,
                ),
                current_user=self.admin_jwt,
            )
            self.assertEqual(res["status"], "ok")
            self.assertTrue(res["is_synced"])
            self.assertIn(res["active_provider"], ("lrclib", "kugou"))

            # Switch provider to KuGou
            sel = lyrics_mod.select_lyrics_provider(
                lyrics_mod.LyricsSelectRequest(track_key="server:Music/Demo Song.mp3", path="Music/Demo Song.mp3", provider="kugou"),
                current_user=self.admin_jwt,
            )
            self.assertEqual(sel["active_provider"], "kugou")
            self.assertIn("KuGou A", sel["lyrics_text"])

            # Save timing offset and verify clamping
            tm = lyrics_mod.save_lyrics_timing(
                lyrics_mod.LyricsTimingRequest(track_key="server:Music/Demo Song.mp3", offset_ms=99999),
                current_user=self.admin_jwt,
            )
            self.assertEqual(tm["offset_ms"], 5000)

            # Config never leaks plaintext genius token
            cfg = lyrics_mod.update_lyrics_config(
                lyrics_mod.LyricsConfigUpdateRequest(
                    auto_fetch=True,
                    save_lrc_sidecar=False,
                    enabled_providers=["lrclib", "kugou", "genius"],
                    genius_token="secret-xyz",
                ),
                current_user=self.admin_jwt,
            )
            self.assertTrue(cfg["has_genius_token"])
            self.assertNotIn("genius_token", cfg)
            self.assertEqual(cfg["enabled_providers"], ["lrclib", "kugou", "genius"])

            # Sidecar .lrc read works when present
            (self.music_dir / "Local.mp3").write_bytes(b"ID3" + b"\x00" * 32)
            (self.music_dir / "Local.lrc").write_text("[00:01.00]From sidecar", encoding="utf-8")
            sc = lyrics_mod.lookup_lyrics(
                lyrics_mod.LyricsLookupRequest(track_key="server:Music/Local.mp3", path="Music/Local.mp3", title="Local", artist="Me"),
                current_user=self.admin_jwt,
            )
            self.assertEqual(sc["source_type"], "sidecar")
            self.assertEqual(sc["active_provider"], "sidecar_lrc")
            self.assertIn("From sidecar", sc["lyrics_text"])

    def test_roman_text_legacy_migration_and_return(self):
        from app.database import get_db

        # Simulate legacy cache table created without roman_text column
        with get_db(self.db_path) as conn:
            conn.execute(
                """
                CREATE TABLE music_lyrics_cache (
                    track_key TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    query_text TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'not_found',
                    is_synced INTEGER NOT NULL DEFAULT 0,
                    lrc_text TEXT NOT NULL DEFAULT '',
                    plain_text TEXT NOT NULL DEFAULT '',
                    matched_title TEXT NOT NULL DEFAULT '',
                    matched_artist TEXT NOT NULL DEFAULT '',
                    matched_duration REAL NOT NULL DEFAULT 0,
                    is_selected INTEGER NOT NULL DEFAULT 0,
                    fetched_at INTEGER NOT NULL,
                    expires_at INTEGER NOT NULL,
                    PRIMARY KEY (track_key, provider)
                )
                """
            )
            conn.commit()
        lyrics_mod._LYRICS_DB_READY.discard(self.db_path)

        def fake_dispatch(pid, title, artist, album, duration, query, genius_token):
            if pid == "netease":
                r = lyrics_mod._found("netease", "[00:01.00]你好世界", "你好世界", True, "NI", "Artist", 120.0)
                r["roman_text"] = "[00:01.00]ni hao shi jie"
                return r
            return lyrics_mod._miss(pid)

        with patch.object(lyrics_mod, "_db_path", return_value=self.db_path), \
             patch.object(lyrics_mod, "_storage_dir", return_value=str(self.storage_dir)), \
             patch("app.database.DB_PATH", self.db_path), \
             patch("app.routers.lyrics.verify_active_jwt_user", return_value=self.admin), \
             patch.object(lyrics_mod, "_dispatch_provider", side_effect=fake_dispatch):
            res = lyrics_mod.lookup_lyrics(
                lyrics_mod.LyricsLookupRequest(
                    track_key="server:Music/Demo Song.mp3",
                    path="Music/Demo Song.mp3",
                    title="NI",
                    artist="Artist",
                ),
                current_user=self.admin_jwt,
            )
            self.assertEqual(res["active_provider"], "netease")
            self.assertEqual(res["roman_text"], "[00:01.00]ni hao shi jie")

            sel = lyrics_mod.select_lyrics_provider(
                lyrics_mod.LyricsSelectRequest(track_key="server:Music/Demo Song.mp3", path="Music/Demo Song.mp3", provider="netease"),
                current_user=self.admin_jwt,
            )
            self.assertEqual(sel["roman_text"], "[00:01.00]ni hao shi jie")


if __name__ == "__main__":
    unittest.main()
