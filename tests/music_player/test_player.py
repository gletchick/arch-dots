"""Isolated tests for the Quickshell music player state and sync behavior."""
import hashlib
import importlib.util
import math
import os
import struct
import sys
import tempfile
import threading
import unittest
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PLAYER_DIR = ROOT / ".config/hypr/scripts/quickshell/music/sync_player"
sys.path.insert(0, str(PLAYER_DIR))

from store import Store, entity_hash, field
from player import PlayQueue

_spec = importlib.util.spec_from_file_location("music_player_service", PLAYER_DIR / "service.py")
service = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(service)


class FakeMpv:
    def __init__(self, _runtime, on_event):
        self.on_event = on_event
        self.commands = []
        self.loaded = []
        self.closed = False

    def command(self, *args):
        self.commands.append(args)

    def load(self, path, position=0):
        self.loaded.append((path, position))

    def equalizer(self, bands):
        self.commands.append(("equalizer", list(bands)))

    def close(self):
        self.closed = True


class FakeRemote:
    """Small deterministic sync server that implements the service's Remote surface."""
    def __init__(self):
        self.entities = {"tracks": {}, "playlists": {}}
        self.plans = {"tracks": [], "playlists": []}
        self.calls = []
        self.fail_once = set()
        self.conflicts = set()
        self.replace_results = {}
        self.import_operation_ids = []
        self.import_polls = {}

    def close(self):
        pass

    @staticmethod
    def remote_item(kind, item, version=1):
        result = dict(item)
        result.update(version=version, status=3 if kind == "tracks" else 0,
                      content_hash=item.get("content_hash") or entity_hash(kind, item))
        result.pop("path", None)
        return result

    def sync_plan(self, kind, entities):
        self.calls.append(("plan", kind, list(entities)))
        if self.plans[kind]:
            return self.plans[kind].pop(0)
        result = []
        local = {x["entity_id"]: x for x in entities}
        for key in set(local) | set(self.entities[kind]):
            state = local.get(key)
            if key in self.conflicts and state:
                action = 6
            elif state and (not state["base_hash"] or state["change"] in (2, 3, 4)):
                action = 2 if key not in self.entities[kind] else 5
            elif key in self.entities[kind] and not state:
                action = 3
            elif key in self.entities[kind] and state and state["current_hash"] != self.entities[kind][key]["content_hash"]:
                action = 3
            else:
                continue
            result.append(dict(entity_id=key, action=action))
        return result

    def create_track(self, item, operation):
        self.calls.append(("create_track", item["id"], operation))
        if ("create", item["id"]) in self.fail_once:
            self.fail_once.remove(("create", item["id"]))
            raise RuntimeError("temporary offline")
        result = self.remote_item("tracks", item)
        self.entities["tracks"][item["id"]] = result
        return result

    def upload_track(self, key, path):
        item = self.remote_item("tracks", self.entities["tracks"][key])
        item["status"] = 3
        self.entities["tracks"][key] = item
        self.calls.append(("upload_track", key))
        return item

    def update_track(self, item, operation):
        self.calls.append(("update_track", item["id"], operation))
        if ("update", item["id"]) in self.fail_once:
            self.fail_once.remove(("update", item["id"]))
            raise RuntimeError("temporary offline")
        result = self.remote_item("tracks", item, item.get("version", 0) + 1)
        self.entities["tracks"][item["id"]] = result
        return result

    def create_playlist(self, item, operation):
        self.calls.append(("create_playlist", item["id"], operation))
        result = self.remote_item("playlists", item)
        self.entities["playlists"][item["id"]] = result
        return result

    def replace_playlist(self, item, operation):
        self.calls.append(("replace_playlist", item["id"], operation))
        if operation in self.replace_results:
            return dict(self.replace_results[operation])
        result = self.remote_item("playlists", item, item.get("version", 0) + 1)
        self.entities["playlists"][item["id"]] = result
        self.replace_results[operation] = dict(result)
        if ("replace_after_commit", item["id"]) in self.fail_once:
            self.fail_once.remove(("replace_after_commit", item["id"]))
            raise RuntimeError("replace response lost after commit")
        return result

    def get_track(self, key):
        result = dict(self.entities["tracks"][key])
        if key in self.import_polls:
            self.import_polls[key] += 1
            if self.import_polls[key] >= 2:
                result["status"] = 3
                self.entities["tracks"][key]["status"] = 3
        return result

    def import_url(self, url, item, operation):
        self.import_operation_ids.append(operation)
        result = self.remote_item("tracks", item, 1)
        result["status"] = 1
        self.entities["tracks"][item["id"]] = result
        self.import_polls[item["id"]] = 0
        return result

    def get_playlist(self, key):
        return dict(self.entities["playlists"][key])

    def delete_track(self, key, operation, version=0):
        self.calls.append(("delete_track", key, operation, version))
        self.entities["tracks"].pop(key, None)

    def delete_playlist(self, key, operation, version=0):
        self.calls.append(("delete_playlist", key, operation, version))
        self.entities["playlists"].pop(key, None)


class StoreAndHashTests(unittest.TestCase):
    def test_hash_uses_utf8_byte_length_prefixes_and_track_file_bytes(self):
        with tempfile.TemporaryDirectory() as temp:
            audio = Path(temp) / "audio.bin"
            audio.write_bytes(b"abc\x00music")
            item = {"name": "Трек 🎵", "artist": "Исполнитель", "album": "", "duration_seconds": 12,
                    "path": str(audio)}
            expected = hashlib.sha256()
            for value in (item["name"], item["artist"], "", "12"):
                encoded = value.encode("utf-8")
                expected.update(struct.pack(">I", len(encoded)))
                expected.update(encoded)
            expected.update(audio.read_bytes())
            self.assertEqual(field("я"), struct.pack(">I", 2) + "я".encode())
            self.assertEqual(entity_hash("tracks", item), expected.hexdigest())

    def test_store_persists_entities_settings_history_and_deletes(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "account" / "library.sqlite3"
            store = Store(path)
            store.put("tracks", {"id": "a", "name": "A"})
            store.put("tracks", {"id": "b", "name": "B", "deleted": True})
            store.save_setting("queue", {"ids": ["a"]})
            store.save_history({"id": "h", "played_at": 10, "track_id": "a"})
            self.assertEqual(store.get("tracks", "a")["name"], "A")
            self.assertEqual([x["id"] for x in store.all("tracks")], ["a"])
            self.assertEqual(len(store.all("tracks", deleted=True)), 2)
            self.assertEqual(store.setting("queue"), {"ids": ["a"]})
            self.assertEqual(store.history()[0]["id"], "h")
            store.close()
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)


class PlayQueueTests(unittest.TestCase):
    def test_sequential_repeat_and_empty_boundaries(self):
        queue = PlayQueue()
        self.assertFalse(queue.advance())
        queue.set(["a", "b"], 0)
        self.assertTrue(queue.advance())
        self.assertEqual(queue.current, "b")
        self.assertFalse(queue.advance(auto=True))
        self.assertTrue(queue.advance(previous=True))
        queue.set_mode("repeat_one")
        self.assertTrue(queue.advance(auto=True))
        self.assertEqual(queue.current, "a")
        with self.assertRaises(ValueError):
            queue.set_mode("bogus")

    def test_shuffle_visits_saved_order_and_persists_it(self):
        queue = PlayQueue()
        queue.set(["a", "b", "c", "d"], 2)
        queue.set_mode("shuffle")
        saved = queue.snapshot()
        self.assertEqual(saved["order"][0], saved["index"])
        restored = PlayQueue(saved)
        visited = [restored.current]
        for _ in range(3):
            self.assertTrue(restored.advance())
            visited.append(restored.current)
        self.assertEqual(set(visited), {"a", "b", "c", "d"})
        self.assertEqual(restored.snapshot()["order"], saved["order"])

    def test_duplicate_ids_move_and_remove_keep_current_identity(self):
        queue = PlayQueue()
        queue.set(["same", "x", "same", "z"], 2)
        self.assertEqual(queue.current, "same")
        queue.move(2, 0)
        self.assertEqual(queue.current, "same")
        self.assertEqual(queue.ids, ["same", "same", "x", "z"])
        self.assertTrue(queue.remove(0))
        self.assertEqual(queue.current, "same")
        queue.remove(0)
        self.assertEqual(queue.current, "x")


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.engine = service.Engine(root / "data", root / "runtime", player_factory=FakeMpv)
        self.engine.store.close()
        self.remote = FakeRemote()
        self.engine.session = {"subject": "account-a", "refresh_token": "fake-refresh", "access_token": "fake-access"}
        self.engine.activate_store()
        self.engine.remote_client = self.remote
        self.engine.config["auto_download"] = False

    def tearDown(self):
        self.engine.close()
        self.temp.cleanup()

    def add_track(self, key, name, local=False):
        item = dict(id=key, name=name, artist="artist", album="album", duration_seconds=2,
                    version=0, created_at=1)
        if local:
            path = self.engine.media_dir / (key + ".wav")
            with wave.open(str(path), "wb") as audio:
                audio.setnchannels(1)
                audio.setsampwidth(2)
                audio.setframerate(8000)
                audio.writeframes(b"\0\0" * 80)
            item["path"] = str(path)
        self.engine.changed("tracks", item)
        return item

    def test_stale_enqueue_after_account_switch_cannot_mutate_new_queue(self):
        old_epoch = self.engine.epoch
        entered = threading.Event()
        release = threading.Event()
        completed = threading.Event()
        original_dispatch = self.engine.dispatch

        def delayed_dispatch(command, expected_epoch=None):
            try:
                if command.get("action") == "enqueue" and expected_epoch == old_epoch:
                    entered.set()
                    if not release.wait(5):
                        raise TimeoutError("dispatch barrier timed out")
                original_dispatch(command, expected_epoch)
            finally:
                completed.set()

        self.engine.dispatch = delayed_dispatch
        try:
            self.engine.submit({"action": "enqueue", "id": "shared-track"})
            self.assertTrue(entered.wait(5), "enqueue did not reach the dispatch barrier")
            self.engine.switch_account({"subject": "account-b", "refresh_token": "other"})
            # A matching track makes a stale command observable if its epoch guard is missing.
            self.add_track("shared-track", "Account B track")
            release.set()
            self.assertTrue(completed.wait(5), "stale enqueue did not finish")
            self.assertEqual(self.engine.queue.ids, [])
            self.assertEqual(self.engine.pending, 0)
        finally:
            release.set()
            completed.wait(5)
            self.engine.dispatch = original_dispatch

    def test_noop_metadata_edit_keeps_synced_track_change_none(self):
        track = self.add_track("synced-track", "Synced name", local=True)
        item = self.engine.store.get("tracks", track["id"])
        item.update(base_hash=item["content_hash"], version=7, change=1)
        self.engine.store.put("tracks", item)

        self.engine.dispatch({"action": "track_update", "id": track["id"],
                              "name": "Synced name", "artist": "artist", "album": "album"})

        updated = self.engine.store.get("tracks", track["id"])
        self.assertEqual(updated["content_hash"], updated["base_hash"])
        self.assertEqual(updated["change"], 1)

    def test_mute_restores_and_persists_last_nonzero_volume(self):
        self.engine.dispatch({"action": "volume", "value": 0.35})
        self.engine.dispatch({"action": "mute"})
        self.assertEqual(self.engine.volume, 0)
        self.assertEqual(self.engine.last_volume, 0.35)
        self.engine.dispatch({"action": "mute"})
        self.assertEqual(self.engine.volume, 0.35)
        self.engine.dispatch({"action": "volume", "value": 0})
        self.engine.dispatch({"action": "mute"})
        self.assertEqual(self.engine.volume, 0.35)
        self.assertEqual(self.engine.store.setting("last_volume"), 0.35)

    def test_queue_jump_preserves_saved_shuffle_order(self):
        ids = ["jump-a", "jump-b", "jump-c"]
        for key in ids:
            self.add_track(key, key, local=True)
        self.engine.dispatch({"action": "play", "ids": ids, "index": 0})
        self.engine.queue.set_mode("shuffle")
        saved_order = self.engine.queue.order[:]

        self.engine.dispatch({"action": "queue_jump", "index": 2})

        self.assertEqual(self.engine.queue.current, "jump-c")
        self.assertEqual(self.engine.queue.order, saved_order)
        self.assertEqual(self.engine.player.loaded[-1][0], self.engine.store.get("tracks", "jump-c")["path"])

    def test_previous_after_three_seconds_seeks_without_advancing_queue(self):
        ids = ["previous-a", "previous-b"]
        for key in ids:
            self.add_track(key, key, local=True)
        self.engine.dispatch({"action": "play", "ids": ids, "index": 1})
        load_count = len(self.engine.player.loaded)
        self.engine.position = 3.01

        self.engine.dispatch({"action": "previous"})

        self.assertEqual(self.engine.queue.index, 1)
        self.assertEqual(self.engine.queue.current, "previous-b")
        self.assertEqual(self.engine.position, 0)
        self.assertEqual(len(self.engine.player.loaded), load_count)
        self.assertIn(("seek", 0, "absolute+exact"), self.engine.player.commands)

    def test_manual_next_at_sequential_end_keeps_current_track_playing(self):
        ids = ["next-a", "next-b"]
        for key in ids:
            self.add_track(key, key, local=True)
        self.engine.dispatch({"action": "play", "ids": ids, "index": 1})
        load_count = len(self.engine.player.loaded)
        stop_count = self.engine.player.commands.count(("stop",))

        self.engine.dispatch({"action": "next"})

        self.assertEqual(self.engine.queue.current, "next-b")
        self.assertEqual(self.engine.status, "Playing")
        self.assertTrue(self.engine.loaded)
        self.assertEqual(len(self.engine.player.loaded), load_count)
        self.assertEqual(self.engine.player.commands.count(("stop",)), stop_count)

    def test_import_audio_fixture_and_playback_queue_history(self):
        source = Path(self.temp.name) / "fixture.wav"
        with wave.open(str(source), "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(8000)
            audio.writeframes(b"\0\0" * 800)
        # Avoid requiring external ffprobe/ffmpeg while still exercising the copied audio.
        original_run, original_art = service.subprocess.run, self.engine.extract_art
        class ProbeResult:
            stdout = '{"format":{"duration":"1.0","tags":{"title":"Тест"}},"streams":[{"codec_type":"audio"}]}'.encode()
        service.subprocess.run = lambda *a, **k: ProbeResult()
        self.engine.extract_art = lambda item: None
        try:
            self.engine.import_files([str(source)])
        finally:
            service.subprocess.run = original_run
            self.engine.extract_art = original_art
        tracks = self.engine.store.all("tracks")
        self.assertEqual(len(tracks), 1)
        self.assertEqual(tracks[0]["name"], "Тест")
        self.assertTrue(Path(tracks[0]["path"]).is_file())
        self.engine.dispatch({"action": "play", "ids": [tracks[0]["id"]]})
        self.assertEqual(self.engine.player.loaded[-1][0], tracks[0]["path"])
        self.assertEqual(self.engine.status, "Playing")
        self.engine.history_event["listened_seconds"] = 12
        self.engine.save_history()
        self.assertEqual(self.engine.store.history()[0]["track_id"], tracks[0]["id"])

    def test_offline_changes_retry_idempotency_conflicts_and_account_isolation(self):
        track = self.add_track("track-1", "Локальная", local=True)
        self.engine.session["refresh_token"] = "fake"
        self.remote.fail_once.add(("create", track["id"]))
        self.engine.sync_once()
        pending = self.engine.store.get("tracks", track["id"])
        self.assertFalse(self.remote.entities["tracks"])
        self.assertTrue(pending["operation_id"])
        first_operation = pending["operation_id"]
        self.engine.sync_once()
        server_track = self.remote.entities["tracks"][track["id"]]
        self.assertEqual(server_track["name"], "Локальная")
        self.assertEqual(self.engine.store.get("tracks", track["id"])["base_hash"], server_track["content_hash"])
        create_calls = [c for c in self.remote.calls if c[0] == "create_track"]
        self.assertEqual([c[2] for c in create_calls], [first_operation, first_operation])
        # Idempotent pass emits an empty plan and does not repeat the upload/create.
        call_count = len([c for c in self.remote.calls if c[0] == "create_track"])
        self.engine.sync_once()
        self.assertEqual(len([c for c in self.remote.calls if c[0] == "create_track"]), call_count)

        modified = dict(self.engine.store.get("tracks", track["id"]), name="Изменено офлайн")
        self.engine.changed("tracks", modified)
        self.remote.fail_once.add(("update", track["id"]))
        self.engine.sync_once()
        retry_operation = self.engine.store.get("tracks", track["id"])["operation_id"]
        self.engine.sync_once()
        update_calls = [c for c in self.remote.calls if c[0] == "update_track"]
        self.assertEqual([c[2] for c in update_calls], [retry_operation, retry_operation])
        self.assertEqual(self.remote.entities["tracks"][track["id"]]["name"], "Изменено офлайн")

        self.remote.conflicts.add(track["id"])
        self.engine.changed("tracks", dict(self.engine.store.get("tracks", track["id"]), name="Локальная правка"))
        self.engine.sync_once()
        self.assertTrue(self.engine.store.get("tracks", track["id"])["conflict"])

        old_dir = self.engine.account_dir
        self.engine.switch_account({"subject": "account-b", "refresh_token": "other"})
        self.assertNotEqual(self.engine.account_dir, old_dir)
        self.assertIsNone(self.engine.store.get("tracks", track["id"]))
        self.assertTrue((old_dir / "library.sqlite3").exists())

    def test_lost_playlist_replace_reply_retries_same_operation_id(self):
        playlist = {"id": "playlist-lost-reply", "name": "Retry playlist", "track_ids": ["remote-track"],
                    "version": 0, "created_at": 1}
        self.engine.changed("playlists", playlist)
        self.remote.fail_once.add(("replace_after_commit", playlist["id"]))
        self.engine.sync_once()
        pending = self.engine.store.get("playlists", playlist["id"])
        self.assertTrue(pending["pending_upload"])
        replace_id = pending["replace_operation_id"]
        self.assertEqual(self.remote.entities["playlists"][playlist["id"]]["track_ids"], ["remote-track"])
        self.engine.sync_once()
        calls = [call for call in self.remote.calls if call[0] == "replace_playlist"]
        self.assertEqual([call[2] for call in calls], [replace_id, replace_id])
        self.assertNotIn("pending_upload", self.engine.store.get("playlists", playlist["id"]))

    def test_url_import_stays_pending_until_server_reports_ready(self):
        self.engine.dispatch({"action": "import_url", "url": "https://example.invalid/audio", "name": "URL track"})
        pending = self.engine.store.all("tracks")[0]
        key = pending["id"]
        operation = pending["operation_id"]
        self.assertTrue(pending["server_import"])
        self.assertEqual(pending["status"], 1)
        first_track_plan = next(call[2] for call in self.remote.calls if call[0] == "plan" and call[1] == "tracks")
        self.assertNotIn(key, [item["entity_id"] for item in first_track_plan])
        self.engine.sync_once()
        ready = self.engine.store.get("tracks", key)
        self.assertEqual(ready["status"], 3)
        self.assertNotIn("server_import", ready)
        self.assertEqual(self.remote.import_operation_ids, [operation])

    def test_remote_tombstone_delete_uses_remote_identifier_contract(self):
        item = self.add_track("delete-me", "Удаляемый", local=True)
        remote_item = self.remote.remote_item("tracks", item)
        remote_item["content_hash"] = item["content_hash"]
        remote_item["version"] = 8
        self.remote.entities["tracks"][item["id"]] = remote_item
        item.update(base_hash=remote_item["content_hash"], version=8, change=1)
        self.engine.store.put("tracks", item)
        self.engine.dispatch({"action": "track_delete", "id": item["id"]})
        tombstone = self.engine.store.get("tracks", item["id"])
        self.assertTrue(tombstone["deleted"])
        self.engine.sync_once()
        self.assertNotIn(item["id"], self.remote.entities["tracks"])
        deletion = [call for call in self.remote.calls if call[0] == "delete_track"]
        self.assertEqual(len(deletion), 1)
        self.assertEqual(deletion[0][1], item["id"])
        self.assertEqual(deletion[0][3], 8)
        self.assertIsNone(self.engine.store.get("tracks", item["id"]))

    def test_playlist_content_hash_and_sync_operation_reuse(self):
        first = self.add_track("a", "A", local=True)
        playlist = {"id": "playlist-1", "name": "Мои песни", "track_ids": [first["id"], "REMOTE"],
                    "version": 0, "created_at": 1}
        self.engine.changed("playlists", playlist)
        self.engine.sync_once()
        self.assertIn("playlist-1", self.remote.entities["playlists"])
        calls = [x for x in self.remote.calls if x[0] == "replace_playlist"]
        self.assertEqual(len(calls), 1)
        self.engine.sync_once()
        self.assertEqual(len([x for x in self.remote.calls if x[0] == "replace_playlist"]), 1)

    def test_invalid_finite_numbers_and_remote_url_are_rejected(self):
        for value in (math.nan, math.inf, -math.inf):
            with self.assertRaises(ValueError):
                service.finite(value)
        with self.assertRaises(ValueError):
            self.engine.dispatch({"action": "import_url", "url": "file:///etc/passwd", "name": "x"})


if __name__ == "__main__":
    unittest.main()
