import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = str(Path(__file__).resolve().parent.parent)
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app.database import (
    create_or_update_user,
    delete_music_playlist,
    get_music_library_state,
    get_user_by_username,
    init_db,
    merge_music_library_legacy,
    move_music_library_paths,
    record_music_play_event,
    remove_music_library_paths,
    set_music_favorite,
    update_music_user_state,
    upsert_music_playlist,
    _MUSIC_STATE_UNSET,
)
from app.models import (
    MusicFavoriteToggleRequest,
    MusicLibraryMergeRequest,
    MusicPlayEventRequest,
    MusicPlaylistUpsertRequest,
    MusicUserStateUpdateRequest,
)
from app.routers import music_library

try:
    from fastapi.testclient import TestClient
    from app.main import app
    from app.auth import create_access_token
    _HAS_FASTAPI = True
except ImportError:
    TestClient = None
    app = None
    create_access_token = None
    _HAS_FASTAPI = False


class MusicLibraryDbTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "music_lib.db")
        init_db(self.db_path)
        create_or_update_user("alice", "AlicePass123!", role="admin", allowed_disks=[], db_path=self.db_path)
        create_or_update_user("bob", "BobPass123!", role="user", allowed_disks=[], db_path=self.db_path)
        self.alice = get_user_by_username("alice", db_path=self.db_path)
        self.bob = get_user_by_username("bob", db_path=self.db_path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_favorites_isolation_and_validation(self):
        k, st = set_music_favorite(self.alice["id"], "server:Music/A/song1.mp3", favorite=True, db_path=self.db_path)
        self.assertEqual(k, "server:Music/A/song1.mp3")
        self.assertTrue(st)

        # Toggle off
        _, st2 = set_music_favorite(self.alice["id"], "server:Music/A/song1.mp3", favorite=None, db_path=self.db_path)
        self.assertFalse(st2)

        # Toggle back on
        _, st3 = set_music_favorite(self.alice["id"], "server:Music/A/song1.mp3", favorite=None, db_path=self.db_path)
        self.assertTrue(st3)

        # Bob is isolated
        self.assertEqual(get_music_library_state(self.bob["id"], db_path=self.db_path)["favorites"], [])
        self.assertEqual(get_music_library_state(self.alice["id"], db_path=self.db_path)["favorites"], ["server:Music/A/song1.mp3"])

        # Phone & traversal rejected
        with self.assertRaises(ValueError):
            set_music_favorite(self.alice["id"], "phone:/sdcard/x.mp3", db_path=self.db_path)
        with self.assertRaises(ValueError):
            set_music_favorite(self.alice["id"], "server:../secret.mp3", db_path=self.db_path)

    def test_playlists_crud_order_and_cross_user_protection(self):
        pl = upsert_music_playlist(
            self.alice["id"],
            name="Road Trip",
            tracks=["server:Music/z.mp3", "server:Music/a.mp3", "phone:/sdcard/local.mp3", "server:Music/z.mp3"],
            db_path=self.db_path,
        )
        # Order preserved and duplicates removed
        self.assertEqual(pl["tracks"], ["server:Music/z.mp3", "server:Music/a.mp3", "phone:/sdcard/local.mp3"])

        # Bob cannot overwrite or delete Alice's playlist
        with self.assertRaises(PermissionError):
            upsert_music_playlist(self.bob["id"], name="Hacked", tracks=[], playlist_id=pl["id"], db_path=self.db_path)
        self.assertFalse(delete_music_playlist(self.bob["id"], pl["id"], db_path=self.db_path))

        # Alice updates playlist tracks and deletes it
        pl2 = upsert_music_playlist(self.alice["id"], name="Road Trip 2", tracks=["server:Music/a.mp3"], playlist_id=pl["id"], db_path=self.db_path)
        self.assertEqual(pl2["id"], pl["id"])
        self.assertEqual(pl2["name"], "Road Trip 2")
        self.assertEqual(pl2["tracks"], ["server:Music/a.mp3"])
        self.assertTrue(delete_music_playlist(self.alice["id"], pl["id"], db_path=self.db_path))
        self.assertEqual(get_music_library_state(self.alice["id"], db_path=self.db_path)["playlists"], [])

    def test_play_events_most_played_and_recently_played_ordering(self):
        record_music_play_event(self.alice["id"], "server:Music/old.mp3", played_at=1000, db_path=self.db_path)
        record_music_play_event(self.alice["id"], "server:Music/old.mp3", played_at=2000, db_path=self.db_path)
        r3 = record_music_play_event(self.alice["id"], "server:Music/new.mp3", played_at=5000, db_path=self.db_path)
        self.assertEqual(r3["play_count"], 1)

        st = get_music_library_state(self.alice["id"], db_path=self.db_path)
        self.assertEqual(st["play_counts"]["server:Music/old.mp3"], 2)
        self.assertEqual(st["play_counts"]["server:Music/new.mp3"], 1)
        self.assertEqual([x["key"] for x in st["recently_played"]], ["server:Music/new.mp3", "server:Music/old.mp3"])

        # Bob sees nothing
        bst = get_music_library_state(self.bob["id"], db_path=self.db_path)
        self.assertEqual(bst["play_counts"], {})
        self.assertEqual(bst["recently_played"], [])

    def test_user_state_partial_update_and_audio_prefs_clamping(self):
        s1 = update_music_user_state(
            self.alice["id"],
            last_played={"key": "server:Music/a.mp3", "time": 42.5, "updated_at": 10000},
            server_folders=["Music/FLAC", "/Music/FLAC/", "../bad"],
            audio_prefs={
                "eq_enabled": False,
                "eq_preset": "Bass Boost",
                "eq_bands": [20, -25, 3, 0, 1],
                "bass_boost": 99,
                "playback_speed": 1.3,
                "repeat_idx": 5,
                "is_shuffle": True,
                "quality_idx": 2,
                "replay_gain": False,
                "skip_silence": True,
                "gapless": False,
                "crossfade": True,
            },
            db_path=self.db_path,
        )
        self.assertEqual(s1["server_folders"], ["Music/FLAC"])
        ap = s1["audio_prefs"]
        self.assertFalse(ap["eq_enabled"])
        self.assertEqual(ap["eq_preset"], "Bass Boost")
        self.assertEqual(ap["eq_bands"], [12, -12, 3, 0, 1])
        self.assertEqual(ap["bass_boost"], 12)
        self.assertEqual(ap["playback_speed"], 1.25)
        self.assertEqual(ap["repeat_idx"], 2)
        self.assertTrue(ap["is_shuffle"])
        self.assertEqual(ap["quality_idx"], 2)
        self.assertFalse(ap["replay_gain"])
        self.assertTrue(ap["skip_silence"])
        self.assertFalse(ap["gapless"])
        self.assertTrue(ap["crossfade"])

        # Partial update only touches last_played; audio_prefs and server_folders preserved
        s2 = update_music_user_state(
            self.alice["id"],
            last_played=None,
            server_folders=_MUSIC_STATE_UNSET,
            audio_prefs=_MUSIC_STATE_UNSET,
            db_path=self.db_path,
        )
        self.assertIsNone(s2["last_played"])
        self.assertEqual(s2["server_folders"], ["Music/FLAC"])
        self.assertEqual(s2["audio_prefs"]["eq_preset"], "Bass Boost")

    def test_legacy_merge_idempotency(self):
        payload = {
            "favorites": ["server:Music/fav1.mp3", "phone:/sdcard/ignore.mp3"],
            "playlists": [{"id": "pl-local-1", "name": "Chill", "tracks": ["server:Music/fav1.mp3"]}],
            "play_counts": {"server:Music/fav1.mp3": 4},
            "recently_played": {"server:Music/fav1.mp3": 9000},
            "last_played": {"key": "server:Music/fav1.mp3", "time": 12},
            "server_folders": ["Music"],
            "audio_prefs": {"eq_preset": "Warm", "is_shuffle": True},
        }
        m1 = merge_music_library_legacy(self.alice["id"], payload, db_path=self.db_path)
        m2 = merge_music_library_legacy(self.alice["id"], payload, db_path=self.db_path)
        self.assertEqual(m1["favorites"], ["server:Music/fav1.mp3"])
        self.assertEqual(len(m2["playlists"]), 1)
        self.assertEqual(m2["play_counts"]["server:Music/fav1.mp3"], 4)
        self.assertEqual(m2["audio_prefs"]["eq_preset"], "Warm")

    def test_move_and_remove_music_library_paths(self):
        set_music_favorite(self.alice["id"], "server:Music/AlbumOld/t1.mp3", favorite=True, db_path=self.db_path)
        pl = upsert_music_playlist(self.alice["id"], name="Mix", tracks=["server:Music/AlbumOld/t1.mp3", "server:Music/Keep/t2.mp3"], db_path=self.db_path)
        record_music_play_event(self.alice["id"], "server:Music/AlbumOld/t1.mp3", played_at=5000, db_path=self.db_path)
        update_music_user_state(
            self.alice["id"],
            last_played={"key": "server:Music/AlbumOld/t1.mp3", "time": 33},
            server_folders=["Music/AlbumOld"],
            db_path=self.db_path,
        )

        # Move directory
        move_music_library_paths("Music/AlbumOld", "Music/AlbumNew", is_dir=True, db_path=self.db_path)
        st = get_music_library_state(self.alice["id"], db_path=self.db_path)
        self.assertEqual(st["favorites"], ["server:Music/AlbumNew/t1.mp3"])
        self.assertEqual(st["playlists"][0]["tracks"], ["server:Music/AlbumNew/t1.mp3", "server:Music/Keep/t2.mp3"])
        self.assertEqual(st["play_counts"].get("server:Music/AlbumNew/t1.mp3"), 1)
        self.assertEqual(st["last_played"]["key"], "server:Music/AlbumNew/t1.mp3")
        self.assertEqual(st["server_folders"], ["Music/AlbumNew"])

        # Remove directory
        remove_music_library_paths("Music/AlbumNew", is_dir=True, db_path=self.db_path)
        st2 = get_music_library_state(self.alice["id"], db_path=self.db_path)
        self.assertEqual(st2["favorites"], [])
        self.assertEqual(st2["playlists"][0]["tracks"], ["server:Music/Keep/t2.mp3"])
        self.assertEqual(st2["play_counts"], {})
        self.assertIsNone(st2["last_played"])
        self.assertEqual(st2["server_folders"], [])

    def test_router_handlers_direct_with_auth_patch(self):
        with patch("app.database.DB_PATH", self.db_path), patch("app.routers.music_library.verify_active_jwt_user", return_value=self.alice):
            res_fav = music_library.toggle_my_music_favorite(
                MusicFavoriteToggleRequest(track_key="server:Music/one.mp3", favorite=True),
                current_user=self.alice,
            )
            self.assertTrue(res_fav["is_favorite"])
            res_pl = music_library.upsert_my_music_playlist(
                MusicPlaylistUpsertRequest(name="API Mix", tracks=["server:Music/one.mp3"]),
                current_user=self.alice,
            )
            pl_id = res_pl["playlist"]["id"]
            res_ev = music_library.record_my_music_play_event(
                MusicPlayEventRequest(track_key="server:Music/one.mp3", played_at=123456),
                current_user=self.alice,
            )
            self.assertEqual(res_ev["play_count"], 1)
            res_st = music_library.update_my_music_user_state(
                MusicUserStateUpdateRequest(audio_prefs={"eq_preset": "Vocal", "repeat_idx": 1}),
                current_user=self.alice,
            )
            self.assertEqual(res_st["audio_prefs"]["eq_preset"], "Vocal")
            self.assertEqual(res_st["audio_prefs"]["repeat_idx"], 1)
            full = music_library.get_my_music_library_state(current_user=self.alice)
            self.assertEqual(full["favorites"], ["server:Music/one.mp3"])
            self.assertEqual(full["playlists"][0]["id"], pl_id)
            self.assertTrue(music_library.delete_my_music_playlist(pl_id, current_user=self.alice)["deleted"])


@unittest.skipUnless(_HAS_FASTAPI, "fastapi not installed in this environment")
class MusicLibraryHttpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "http_lib.db")
        init_db(self.db_path)
        create_or_update_user("alice", "AlicePass123!", role="admin", allowed_disks=[], db_path=self.db_path)
        create_or_update_user("bob", "BobPass123!", role="user", allowed_disks=[], db_path=self.db_path)
        self.alice = get_user_by_username("alice", db_path=self.db_path)
        self.bob = get_user_by_username("bob", db_path=self.db_path)
        self.a_hdr = {"Authorization": "Bearer " + create_access_token("alice", "admin", self.alice["id"], [], token_version=1)}
        self.b_hdr = {"Authorization": "Bearer " + create_access_token("bob", "user", self.bob["id"], [], token_version=1)}
        self.db_patch = patch("app.database.DB_PATH", self.db_path)
        self.db_patch.start()
        self.client = TestClient(app)

    def tearDown(self):
        self.db_patch.stop()
        self.tmp.cleanup()

    def test_http_endpoints_and_isolation(self):
        r = self.client.post("/api/v1/music-library/favorites/toggle", json={"track_key": "server:Music/x.mp3", "favorite": True}, headers=self.a_hdr)
        self.assertEqual(r.status_code, 200)
        pl_res = self.client.post("/api/v1/music-library/playlists", json={"name": "AliceList", "tracks": ["server:Music/x.mp3"]}, headers=self.a_hdr)
        self.assertEqual(pl_res.status_code, 200)
        pl_id = pl_res.json()["playlist"]["id"]
        # Bob cannot modify Alice's playlist
        forb = self.client.put(f"/api/v1/music-library/playlists/{pl_id}", json={"name": "Nope"}, headers=self.b_hdr)
        self.assertEqual(forb.status_code, 403)
        # Bob's state is empty
        b_state = self.client.get("/api/v1/music-library/state", headers=self.b_hdr).json()
        self.assertEqual(b_state["favorites"], [])
        self.assertEqual(b_state["playlists"], [])


class AudioMetadataUpdateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.storage_dir = Path(self.tmp.name) / "storage"
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        self.music_dir = self.storage_dir / "Music"
        self.music_dir.mkdir(parents=True, exist_ok=True)
        self.track_path = self.music_dir / "demo.mp3"
        # Minimal dummy file (>16 bytes)
        self.track_path.write_bytes(b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\x00" * 128)
        self.db_path = str(Path(self.tmp.name) / "meta.db")
        init_db(self.db_path)
        create_or_update_user("admin1", "AdminPass123!", role="admin", allowed_disks=[], db_path=self.db_path)
        create_or_update_user("viewer1", "ViewerPass123!", role="user", allowed_disks=["OtherDisk"], db_path=self.db_path)
        self.admin = get_user_by_username("admin1", db_path=self.db_path)
        self.viewer = get_user_by_username("viewer1", db_path=self.db_path)
        self.admin_jwt = {"sub": "admin1", "username": "admin1", "user_id": self.admin["id"], "role": "admin", "allowed_disks": [], "token_version": 1}
        self.viewer_jwt = {"sub": "viewer1", "username": "viewer1", "user_id": self.viewer["id"], "role": "user", "allowed_disks": ["OtherDisk"], "token_version": 1}

    def tearDown(self):
        self.tmp.cleanup()

    def test_legacy_table_migration_override_validation_and_acl(self):
        from app.database import get_db
        from app.routers import storage as st_mod

        # Create legacy audio_track_tags table without extra columns
        with get_db(self.db_path) as conn:
            conn.execute(
                """
                CREATE TABLE audio_track_tags (
                    rel_path TEXT PRIMARY KEY,
                    file_size INTEGER NOT NULL,
                    mtime_ms INTEGER NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    artist TEXT NOT NULL DEFAULT '',
                    album TEXT NOT NULL DEFAULT '',
                    album_artist TEXT NOT NULL DEFAULT '',
                    track_no INTEGER NOT NULL DEFAULT 0,
                    disc_no INTEGER NOT NULL DEFAULT 0,
                    year INTEGER NOT NULL DEFAULT 0,
                    updated_at INTEGER NOT NULL
                )
                """
            )
            conn.commit()
        st_mod._AUDIO_TAGS_DB_READY.discard(self.db_path)

        with patch.object(st_mod, "_storage_dir", return_value=str(self.storage_dir)), \
             patch.object(st_mod, "_db_path", return_value=self.db_path), \
             patch("app.database.DB_PATH", self.db_path), \
             patch.object(st_mod.shutil, "which", return_value=None):
            # Reject invalid year
            bad_req = st_mod.AudioMetaUpdateRequest(path="Music/demo.mp3", title="T", year=1800)
            with self.assertRaises(st_mod.HTTPException) as ctx:
                st_mod.update_audio_metadata(bad_req, current_user=self.admin_jwt)
            self.assertEqual(ctx.exception.status_code, 400)

            # Reject unauthorized viewer
            v_req = st_mod.AudioMetaUpdateRequest(path="Music/demo.mp3", title="Hack")
            with self.assertRaises(st_mod.HTTPException) as ctx:
                st_mod.update_audio_metadata(v_req, current_user=self.viewer_jwt)
            self.assertEqual(ctx.exception.status_code, 403)

            # Save override cleanly (ffmpeg absent -> SQLite override preserved)
            ok_req = st_mod.AudioMetaUpdateRequest(
                path="Music/demo.mp3",
                title="Nocturne",
                artist="Chopin",
                album="Romantic Piano",
                album_artist="Various",
                track_no=4,
                disc_no=1,
                year=1998,
                genre="Classical",
                composer="Frederic Chopin",
                comment="Studio master",
                lyrics="Line 1\nLine 2",
                write_file_tags=True,
            )
            res = st_mod.update_audio_metadata(ok_req, current_user=self.admin_jwt)
            self.assertEqual(res["status"], "ok")
            self.assertFalse(res["file_tags_written"])
            self.assertTrue(res["tags"]["is_override"])
            self.assertEqual(res["tags"]["genre"], "Classical")

            # Batch read still returns override even if file mtime changes
            batch = st_mod.get_audio_metadata_batch(
                st_mod.AudioMetaBatchRequest(paths=["Music/demo.mp3"]),
                current_user=self.admin_jwt,
            )
            item = batch["items"]["Music/demo.mp3"]
            self.assertEqual(item["title"], "Nocturne")
            self.assertEqual(item["composer"], "Frederic Chopin")
            self.assertTrue(item["is_override"])

            # Reset clears override back to file tags
            rst = st_mod.update_audio_metadata(
                st_mod.AudioMetaUpdateRequest(path="Music/demo.mp3", reset_to_file=True),
                current_user=self.admin_jwt,
            )
            self.assertFalse(rst["tags"]["is_override"])
            self.assertEqual(rst["tags"]["title"], "")

    def test_ffmpeg_atomic_tag_write_command(self):
        from app.routers import storage as st_mod
        captured = {}

        def fake_run(cmd, capture_output, text, timeout, check):
            captured["cmd"] = cmd
            out_path = cmd[-1]
            Path(out_path).write_bytes(b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\x01" * 160)
            class _P:
                returncode = 0
                stderr = ""
            return _P()

        with patch.object(st_mod.shutil, "which", return_value="/usr/bin/ffmpeg"), \
             patch.object(st_mod.subprocess, "run", side_effect=fake_run):
            ok, note = st_mod._write_audio_tags_via_ffmpeg(
                str(self.track_path),
                {"title": "Sky", "artist": "Ada", "album": "Stars", "genre": "Ambient", "year": 2025, "track_no": 2, "disc_no": 1},
            )
        self.assertTrue(ok)
        self.assertEqual(note, "ok")
        cmd = captured["cmd"]
        self.assertIn("-map", cmd)
        self.assertIn("-c", cmd)
        self.assertIn("copy", cmd)
        self.assertIn("-id3v2_version", cmd)
        self.assertIn("title=Sky", cmd)
        self.assertIn("genre=Ambient", cmd)
        self.assertEqual(self.track_path.read_bytes()[-1:], b"\x01")

    def test_online_lookup_and_artwork_override_validation(self):
        import base64
        import json as _json
        from app.routers import storage as st_mod

        fake_itunes = _json.dumps({
            "results": [{
                "trackName": "Nocturne",
                "artistName": "Chopin",
                "collectionName": "Nocturnes",
                "primaryGenreName": "Classical",
                "releaseDate": "1998-01-01T00:00:00Z",
                "trackNumber": 2,
                "discNumber": 1,
                "trackTimeMillis": 240000,
                "artworkUrl100": "https://is1-ssl.mzstatic.com/image/thumb/100x100bb.jpg",
            }]
        }).encode("utf-8")
        fake_mb = _json.dumps({
            "recordings": [{
                "title": "Nocturne Op.9",
                "artist-credit": [{"name": "Frederic Chopin", "joinphrase": ""}],
                "releases": [{"id": "abcd-1234", "title": "Complete", "date": "2001-05-01"}],
                "length": 242000,
            }]
        }).encode("utf-8")

        def fake_fetch(url, timeout=6.0, max_bytes=4000000, headers=None, restrict_artwork_hosts=False):
            if "itunes.apple.com" in url:
                return 200, fake_itunes
            if "musicbrainz.org" in url:
                return 200, fake_mb
            if restrict_artwork_hosts and not st_mod._is_allowed_artwork_url(url):
                return 400, b""
            return 404, b""

        fake_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
        with patch.object(st_mod, "_storage_dir", return_value=str(self.storage_dir)), \
             patch.object(st_mod, "_db_path", return_value=self.db_path), \
             patch("app.database.DB_PATH", self.db_path), \
             patch.object(st_mod, "_http_get_bytes_safe", side_effect=fake_fetch), \
             patch.object(st_mod.shutil, "which", return_value=None):
            # Works with Title only
            lk = st_mod.lookup_audio_metadata_online(
                st_mod.AudioMetaOnlineLookupRequest(title="Nocturne (Official Video)"),
                current_user=self.admin_jwt,
            )
            self.assertEqual(lk["status"], "ok")
            self.assertEqual(lk["query_used"], "Nocturne")
            self.assertEqual(len(lk["candidates"]), 2)
            self.assertIn("600x600bb", lk["candidates"][0]["artwork_url"])
            self.assertEqual(lk["candidates"][1]["artwork_url"], "https://coverartarchive.org/release/abcd-1234/front-500")

            # SSRF URL rejection
            with self.assertRaises(st_mod.HTTPException) as ctx:
                st_mod.update_audio_artwork(
                    st_mod.AudioArtworkUpdateRequest(path="Music/demo.mp3", artwork_url="http://127.0.0.1:8000/secret.jpg"),
                    current_user=self.admin_jwt,
                )
            self.assertEqual(ctx.exception.status_code, 400)

            with self.assertRaises(st_mod.HTTPException) as ctx:
                st_mod.update_audio_artwork(
                    st_mod.AudioArtworkUpdateRequest(path="Music/demo.mp3", artwork_url="https://evil.example/a.jpg"),
                    current_user=self.admin_jwt,
                )
            self.assertEqual(ctx.exception.status_code, 400)

            # Invalid magic bytes rejected
            bad_b64 = base64.b64encode(b"<html>not an image</html>").decode("ascii")
            with self.assertRaises(st_mod.HTTPException) as ctx:
                st_mod.update_audio_artwork(
                    st_mod.AudioArtworkUpdateRequest(path="Music/demo.mp3", artwork_base64=bad_b64),
                    current_user=self.admin_jwt,
                )
            self.assertEqual(ctx.exception.status_code, 400)

            # Viewer ACL rejected
            ok_b64 = "data:image/png;base64," + base64.b64encode(fake_png).decode("ascii")
            with self.assertRaises(st_mod.HTTPException) as ctx:
                st_mod.update_audio_artwork(
                    st_mod.AudioArtworkUpdateRequest(path="Music/demo.mp3", artwork_base64=ok_b64),
                    current_user=self.viewer_jwt,
                )
            self.assertEqual(ctx.exception.status_code, 403)

            # Valid PNG saved & served with accurate MIME even without Pillow/ffmpeg
            sv = st_mod.update_audio_artwork(
                st_mod.AudioArtworkUpdateRequest(path="Music/demo.mp3", artwork_base64=ok_b64, embed_into_file=True),
                current_user=self.admin_jwt,
            )
            self.assertEqual(sv["status"], "ok")
            self.assertFalse(sv["embedded"])
            thumb_dir = str(Path(self.tmp.name) / "thumbs")
            p_out, mime_out, etag = st_mod._generate_thumbnail_to_disk("Music/demo.mp3", str(self.track_path), 256, thumb_dir)
            self.assertTrue(Path(p_out).is_file())
            self.assertEqual(mime_out, "image/png")
            self.assertTrue(etag.startswith("ovr-"))

            # Remove artwork deletes override
            rm = st_mod.update_audio_artwork(
                st_mod.AudioArtworkUpdateRequest(path="Music/demo.mp3", remove_artwork=True),
                current_user=self.admin_jwt,
            )
            self.assertTrue(rm["removed"])
            self.assertFalse(Path(st_mod._audio_cover_override_path("Music/demo.mp3")).exists())


if __name__ == "__main__":
    unittest.main()
