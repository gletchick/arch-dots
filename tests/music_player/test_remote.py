"""In-process gRPC contract tests for the Music Sync client."""
import base64
import hashlib
import json
import sys
import tempfile
import threading
import unittest
from concurrent import futures
from pathlib import Path

import grpc
from google.protobuf import empty_pb2

ROOT = Path(__file__).resolve().parents[2]
PLAYER_DIR = ROOT / ".config/hypr/scripts/quickshell/music/sync_player"
sys.path.insert(0, str(PLAYER_DIR / "proto"))
sys.path.insert(0, str(PLAYER_DIR))
from auth import auth_pb2
from library import track_pb2, track_service_pb2
from remote import Remote, RemoteError


def access_token(subject, label):
    payload = base64.urlsafe_b64encode(json.dumps({"sub": subject}).encode()).decode().rstrip("=")
    return f"header.{payload}.{label}"


def unary(handler, request_type, response_type):
    return grpc.unary_unary_rpc_method_handler(
        handler,
        request_deserializer=request_type.FromString,
        response_serializer=lambda value: value.SerializeToString(),
    )


def stream(handler, request_type, response_type):
    return grpc.unary_stream_rpc_method_handler(
        handler,
        request_deserializer=request_type.FromString,
        response_serializer=lambda value: value.SerializeToString(),
    )


class SyncGrpcServer:
    def __init__(self):
        self.lock = threading.Lock()
        self.login_requests = []
        self.refresh_requests = []
        self.track_tokens = []
        self.download_tokens = []
        self.download_data = b"fixture audio data\x00\xff"
        self.bad_digest = False
        self.refresh_count = 0
        self.server = grpc.server(futures.ThreadPoolExecutor(max_workers=4))
        auth_handlers = {
            "Login": unary(self.login, auth_pb2.LoginRequest, auth_pb2.TokensResponse),
            "Register": unary(self.register, auth_pb2.RegisterRequest, auth_pb2.TokensResponse),
            "RefreshToken": unary(self.refresh, auth_pb2.RefreshTokenRequest, auth_pb2.TokensResponse),
            "Logout": unary(self.logout, auth_pb2.LogoutRequest, empty_pb2.Empty),
        }
        track_handlers = {
            "GetTrack": unary(self.get_track, track_service_pb2.GetTrackRequest, track_pb2.TrackProto),
            "DownloadTrack": stream(self.download_track, track_service_pb2.DownloadTrackRequest,
                                     track_service_pb2.DownloadTrackResponse),
        }
        self.server.add_generic_rpc_handlers((
            grpc.method_handlers_generic_handler("com.gletchick.auth.AuthService", auth_handlers),
            grpc.method_handlers_generic_handler("com.gletchick.library.TrackService", track_handlers),
        ))
        self.port = self.server.add_insecure_port("127.0.0.1:0")
        self.server.start()

    @property
    def target(self):
        return f"127.0.0.1:{self.port}"

    @staticmethod
    def bearer(context):
        values = dict(context.invocation_metadata())
        return values.get("authorization", "")

    def token_response(self, label):
        return auth_pb2.TokensResponse(access_token=access_token("account-α", label),
                                       refresh_token=f"refresh-{label}", device_id="device-1")

    def login(self, request, context):
        self.login_requests.append((request.username, request.password, request.device_name))
        return self.token_response("fresh")

    def register(self, request, context):
        return self.token_response("fresh")

    def refresh(self, request, context):
        self.refresh_requests.append(request.refresh_token)
        self.refresh_count += 1
        return self.token_response(f"rotated-{self.refresh_count}")

    def logout(self, request, context):
        return empty_pb2.Empty()

    def get_track(self, request, context):
        bearer = self.bearer(context)
        self.track_tokens.append(bearer)
        if bearer.endswith("expired"):
            context.abort(grpc.StatusCode.UNAUTHENTICATED, "server detail must not reach UI")
        return track_pb2.TrackProto(id=request.track_id, name="Тест", artist="Исполнитель",
                                    status=track_pb2.TRACK_STATUS_READY, version=4,
                                    content_hash="hash-1")

    def download_track(self, request, context):
        bearer = self.bearer(context)
        self.download_tokens.append(bearer)
        if bearer.endswith("expired"):
            context.abort(grpc.StatusCode.UNAUTHENTICATED, "expired")
        digest = hashlib.sha256(self.download_data).hexdigest()
        if self.bad_digest:
            digest = "0" * 64
        yield track_service_pb2.DownloadTrackResponse(metadata=track_service_pb2.TrackFileMetadata(
            file_name="audio.wav", content_type="audio/wav", size_bytes=len(self.download_data), sha256=digest))
        yield track_service_pb2.DownloadTrackResponse(chunk=self.download_data)

    def close(self):
        self.server.stop(0).wait()


class RemoteGrpcTests(unittest.TestCase):
    def setUp(self):
        self.server = SyncGrpcServer()
        self.saved = []

    def tearDown(self):
        self.server.close()

    def remote(self, session=None):
        return Remote({"server": self.server.target, "tls": False, "device_name": "Test device"},
                      session or {}, lambda value: self.saved.append(dict(value)))

    def test_login_extracts_account_and_persists_rotating_session(self):
        remote = self.remote()
        try:
            session = remote.login("alice", "test-password")
            self.assertEqual(self.server.login_requests, [("alice", "test-password", "Test device")])
            self.assertEqual(session["subject"], "account-α")
            self.assertEqual(session["refresh_token"], "refresh-fresh")
            self.assertEqual(self.saved[-1], session)
            self.assertEqual(remote.get_track("track-1")["name"], "Тест")
            self.assertEqual(self.server.track_tokens, [f"Bearer {session['access_token']}"])
        finally:
            remote.close()

    def test_unary_unauthenticated_refreshes_and_retries_with_rotated_tokens(self):
        initial = {"access_token": "old.expired", "refresh_token": "refresh-old", "subject": "account-α"}
        remote = self.remote(initial)
        try:
            result = remote.get_track("track-2")
            self.assertEqual(result["id"], "track-2")
            self.assertEqual(self.server.refresh_requests, ["refresh-old"])
            self.assertEqual(self.server.refresh_count, 1)
            self.assertEqual(remote.session["refresh_token"], "refresh-rotated-1")
            self.assertEqual(remote.session["subject"], "account-α")
            self.assertEqual(self.saved[-1], remote.session)
            self.assertTrue(self.server.track_tokens[0].endswith("expired"))
            self.assertEqual(self.server.track_tokens[1], f"Bearer {remote.session['access_token']}")
        finally:
            remote.close()

    def test_download_refreshes_stream_and_verifies_content_before_replace(self):
        initial = {"access_token": "old.expired", "refresh_token": "refresh-old", "subject": "account-α"}
        remote = self.remote(initial)
        with tempfile.TemporaryDirectory(prefix="qs-music-remote-") as temp:
            target = Path(temp) / "track.audio"
            target.write_bytes(b"old destination")
            progress = []
            try:
                info = remote.download_track("track-3", target, lambda got, total: progress.append((got, total)))
                self.assertEqual(target.read_bytes(), self.server.download_data)
                self.assertEqual(info["sha256"], hashlib.sha256(self.server.download_data).hexdigest())
                self.assertEqual(progress[-1], (len(self.server.download_data), len(self.server.download_data)))
                self.assertEqual(self.server.refresh_requests, ["refresh-old"])
                self.assertEqual(self.server.download_tokens[0], "Bearer old.expired")
                self.assertEqual(self.server.download_tokens[1], f"Bearer {remote.session['access_token']}")

                self.server.bad_digest = True
                target.write_bytes(b"preserve this on invalid stream")
                with self.assertRaises(RemoteError):
                    remote.download_track("track-3", target)
                self.assertEqual(target.read_bytes(), b"preserve this on invalid stream")
                self.assertEqual(list(Path(temp).glob("*.part")), [])
            finally:
                remote.close()


if __name__ == "__main__":
    unittest.main()
