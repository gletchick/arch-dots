"""Remote gRPC client for the Sync Player services."""
from __future__ import annotations

import base64
import hashlib
import os
import sys
import tempfile
import threading
from pathlib import Path
from typing import Callable, Iterable

try:
    import grpc
except ImportError as exc:  # Keep the shell usable when optional dependencies are absent.
    grpc = None
    _GRPC_IMPORT_ERROR = exc
else:
    _GRPC_IMPORT_ERROR = None

_HERE = Path(__file__).resolve().parent
_PROTO_DIR = _HERE / "proto"
if str(_PROTO_DIR) not in sys.path:
    sys.path.insert(0, str(_PROTO_DIR))

try:
    from auth import auth_pb2
    from library import track_pb2, track_service_pb2, playlist_service_pb2
    from sync import sync_pb2
    from google.protobuf import empty_pb2
except ImportError as exc:
    _PROTO_IMPORT_ERROR = exc
else:
    _PROTO_IMPORT_ERROR = None


class RemoteError(RuntimeError):
    """Safe user-facing error; server-provided details and credentials are omitted."""
    def __init__(self, message: str, code: str | None = None):
        super().__init__(message)
        self.code = code


class Remote:
    UNARY_TIMEOUT = 20.0
    STREAM_TIMEOUT = 180.0
    MAX_DOWNLOAD_BYTES = 2 * 1024 * 1024 * 1024
    CHUNK_SIZE = 64 * 1024

    def __init__(self, config: dict, session: dict | None,
                 save_session: Callable[[dict], None]):
        if grpc is None:
            raise RemoteError("Не установлен пакет grpcio. Установите зависимости музыкального плеера.") from _GRPC_IMPORT_ERROR
        if _PROTO_IMPORT_ERROR is not None:
            raise RemoteError("Не найдены protobuf-модули. Сначала сгенерируйте их командой protoc.") from _PROTO_IMPORT_ERROR
        self.config = config or {}
        self.session = dict(session or {})
        self.save_session = save_session or (lambda _session: None)
        self._refresh_lock = threading.Lock()
        target = str(self.config.get("server") or "music.gletchick.com:443").strip()
        if not target:
            raise RemoteError("Не задан адрес музыкального сервера.")
        channel_options = (("grpc.max_receive_message_length", 32 * 1024 * 1024),)
        if self.config.get("tls", True):
            self.channel = grpc.secure_channel(target, grpc.ssl_channel_credentials(), options=channel_options)
        else:
            self.channel = grpc.insecure_channel(target, options=channel_options)

    def close(self):
        self.channel.close()

    def _rpc(self, service: str, method: str, request_type, response_type,
             request, *, streaming=None, timeout=None, authenticated=True, access_token=None):
        path = f"/{service}/{method}"
        call_factory = {
            None: self.channel.unary_unary,
            "upload": self.channel.stream_unary,
            "download": self.channel.unary_stream,
        }.get(streaming)
        if call_factory is None:
            raise ValueError("unsupported gRPC streaming mode")
        call = call_factory(
            path, request_serializer=lambda value: value.SerializeToString(),
            response_deserializer=response_type.FromString)
        request_access_token = (access_token if access_token is not None else self.session.get("access_token")) if authenticated else None
        metadata = (("authorization", f"Bearer {request_access_token}"),) if request_access_token else ()
        if authenticated and not request_access_token:
            raise RemoteError("Требуется войти в аккаунт музыкального сервиса.")
        try:
            return call(request, timeout=timeout or (self.STREAM_TIMEOUT if streaming else self.UNARY_TIMEOUT),
                        metadata=metadata)
        except grpc.RpcError as exc:
            if authenticated and streaming is None and exc.code() == grpc.StatusCode.UNAUTHENTICATED:
                self._refresh(request_access_token)
                try:
                    return call(request, timeout=timeout or (self.STREAM_TIMEOUT if streaming else self.UNARY_TIMEOUT),
                                metadata=self._metadata())
                except grpc.RpcError as retry_exc:
                    raise self._safe_error(retry_exc) from None
            raise self._safe_error(exc) from None

    def _metadata(self):
        token = self.session.get("access_token")
        if not token:
            raise RemoteError("Требуется войти в аккаунт музыкального сервиса.")
        return (("authorization", f"Bearer {token}"),)

    @staticmethod
    def _safe_error(exc):
        code = exc.code() if hasattr(exc, "code") else None
        messages = {
            grpc.StatusCode.UNAUTHENTICATED: "Сессия истекла. Войдите в аккаунт повторно.",
            grpc.StatusCode.PERMISSION_DENIED: "Сервер запретил эту операцию для текущего аккаунта.",
            grpc.StatusCode.NOT_FOUND: "Запрошенная запись не найдена.",
            grpc.StatusCode.ALREADY_EXISTS: "Запись с таким идентификатором уже существует.",
            grpc.StatusCode.INVALID_ARGUMENT: "Сервер отклонил некорректные данные.",
            grpc.StatusCode.ABORTED: "Данные изменились на другом устройстве. Обновите библиотеку и повторите действие.",
            grpc.StatusCode.UNAVAILABLE: "Музыкальный сервер сейчас недоступен.",
            grpc.StatusCode.DEADLINE_EXCEEDED: "Истекло время ожидания ответа музыкального сервера.",
            grpc.StatusCode.RESOURCE_EXHAUSTED: "Операция превышает допустимый размер.",
        }
        return RemoteError(messages.get(code, "Не удалось выполнить запрос к музыкальному серверу."),
                           code.name if code is not None else None)

    def _refresh(self, failed_access_token=None):
        with self._refresh_lock:
            previous = dict(self.session)
            if (failed_access_token is not None
                    and previous.get("access_token") != failed_access_token):
                return
            if not self.session.get("refresh_token"):
                raise RemoteError("Сессия истекла. Войдите в аккаунт повторно.")
            request = auth_pb2.RefreshTokenRequest(refresh_token=self.session["refresh_token"])
            response = self._rpc("com.gletchick.auth.AuthService", "RefreshToken",
                                 auth_pb2.RefreshTokenRequest, auth_pb2.TokensResponse,
                                 request, authenticated=False)
            refreshed = self._session_from_response(response)
            previous_subject = previous.get("subject") or self._subject(previous.get("access_token", ""))
            if not previous_subject or refreshed["subject"] != previous_subject:
                raise RemoteError("Сервер вернул сессию другого аккаунта.")
            merged = dict(previous)
            merged.update(refreshed)
            self.session = merged
            self.save_session(dict(self.session))

    @staticmethod
    def _subject(token: str) -> str:
        try:
            segment = token.split(".")[1]
            segment += "=" * (-len(segment) % 4)
            return str(__import__("json").loads(base64.urlsafe_b64decode(segment)).get("sub", ""))
        except Exception:
            return ""

    def _session_from_response(self, response):
        result = {"access_token": response.access_token,
                  "refresh_token": response.refresh_token,
                  "device_id": response.device_id,
                  "subject": self._subject(response.access_token)}
        if not result["subject"]:
            raise RemoteError("Сервер вернул некорректную сессию.")
        return result

    def login(self, username: str, password: str, register: bool = False) -> dict:
        device_name = str(self.config.get("device_name") or "Quickshell")
        request = (auth_pb2.RegisterRequest(username=username, password=password, device_name=device_name)
                   if register else auth_pb2.LoginRequest(username=username, password=password, device_name=device_name))
        method = "Register" if register else "Login"
        response = self._rpc("com.gletchick.auth.AuthService", method,
                             type(request), auth_pb2.TokensResponse, request, authenticated=False)
        self.session = self._session_from_response(response)
        self.save_session(dict(self.session))
        return dict(self.session)

    def logout(self):
        token = self.session.get("refresh_token")
        if token:
            request = auth_pb2.LogoutRequest(refresh_token=token)
            self._rpc("com.gletchick.auth.AuthService", "Logout", auth_pb2.LogoutRequest,
                      empty_pb2.Empty, request, authenticated=False)
        self.session = {}
        self.save_session({})

    def _track_dict(self, value):
        result = {"id": value.id, "name": value.name, "artist": value.artist,
                  "version": value.version, "status": int(value.status)}
        for field in ("album", "duration_seconds", "content_hash"):
            try:
                if value.HasField(field):
                    result[field] = getattr(value, field)
            except ValueError:
                item = getattr(value, field)
                if item:
                    result[field] = item
        return result

    @staticmethod
    def _set_track_metadata(builder, track):
        builder.name = str(track.get("name", ""))
        builder.artist = str(track.get("artist", ""))
        if track.get("album") is not None:
            builder.album = str(track["album"])
        if track.get("duration_seconds") is not None:
            builder.duration_seconds = int(track["duration_seconds"])

    def list_tracks(self) -> list[dict]:
        response = self._rpc("com.gletchick.library.TrackService", "ListTracks",
                             empty_pb2.Empty, track_service_pb2.ListTracksResponse,
                             empty_pb2.Empty())
        return [self._track_dict(track) for track in response.tracks]

    def get_track(self, track_id: str) -> dict:
        response = self._rpc("com.gletchick.library.TrackService", "GetTrack",
                             track_service_pb2.GetTrackRequest, track_pb2.TrackProto,
                             track_service_pb2.GetTrackRequest(track_id=str(track_id)))
        return self._track_dict(response)

    def create_track(self, track: dict, operation_id: str) -> dict:
        request = track_service_pb2.CreateTrackRequest(track_id=str(track["id"]), operation_id=operation_id)
        self._set_track_metadata(request.metadata, track)
        response = self._rpc("com.gletchick.library.TrackService", "CreateTrack",
                             track_service_pb2.CreateTrackRequest, track_pb2.TrackProto, request)
        return self._track_dict(response)

    def update_track(self, track: dict, operation_id: str) -> dict:
        request = track_service_pb2.UpdateTrackRequest(track_id=str(track["id"]), operation_id=operation_id)
        self._set_track_metadata(request.metadata, track)
        if int(track.get("version", 0)) > 0:
            request.expected_version = int(track["version"])
        response = self._rpc("com.gletchick.library.TrackService", "UpdateTrack",
                             track_service_pb2.UpdateTrackRequest, track_pb2.TrackProto, request)
        return self._track_dict(response)

    def delete_track(self, track_id: str, operation_id: str, version: int = 0):
        request = track_service_pb2.DeleteTrackRequest(track_id=str(track_id), operation_id=operation_id)
        if int(version) > 0:
            request.expected_version = int(version)
        self._rpc("com.gletchick.library.TrackService", "DeleteTrack",
                  track_service_pb2.DeleteTrackRequest, empty_pb2.Empty, request)

    def upload_track(self, track_id: str, path: str) -> dict:
        source = Path(path)
        if not source.is_file():
            raise RemoteError("Аудиофайл не найден.")
        def chunks():
            yield track_service_pb2.UploadTrackRequest(track_id=str(track_id))
            with source.open("rb") as stream:
                while True:
                    data = stream.read(self.CHUNK_SIZE)
                    if not data:
                        break
                    yield track_service_pb2.UploadTrackRequest(chunk=data)
        failed_access_token = self.session.get("access_token")
        try:
            response = self._rpc("com.gletchick.library.TrackService", "UploadTrack",
                                 track_service_pb2.UploadTrackRequest, track_pb2.TrackProto,
                                 chunks(), streaming="upload", access_token=failed_access_token)
            return self._track_dict(response)
        except RemoteError as exc:
            if exc.code != "UNAUTHENTICATED":
                raise
            self._refresh(failed_access_token)
            failed_access_token = self.session.get("access_token")
            response = self._rpc("com.gletchick.library.TrackService", "UploadTrack",
                                 track_service_pb2.UploadTrackRequest, track_pb2.TrackProto,
                                 chunks(), streaming="upload", access_token=failed_access_token)
            return self._track_dict(response)

    def download_track(self, track_id: str, path: str, progress=None) -> dict:
        request = track_service_pb2.DownloadTrackRequest(track_id=str(track_id))
        failed_access_token = self.session.get("access_token")
        for attempt in range(2):
            try:
                return self._download_once(request, path, progress, failed_access_token)
            except grpc.RpcError as exc:
                if attempt == 0 and exc.code() == grpc.StatusCode.UNAUTHENTICATED:
                    self._refresh(failed_access_token)
                    failed_access_token = self.session.get("access_token")
                    continue
                raise self._safe_error(exc) from None
            except RemoteError as exc:
                if attempt == 0 and exc.code == "UNAUTHENTICATED":
                    self._refresh(failed_access_token)
                    failed_access_token = self.session.get("access_token")
                    continue
                raise

    def _download_once(self, request, path, progress, access_token):
        destination = Path(path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=f".{destination.name}.", suffix=".part",
                                         dir=destination.parent)
        output = None
        responses = None
        try:
            output = os.fdopen(fd, "wb")
            fd = None
            responses = self._rpc("com.gletchick.library.TrackService", "DownloadTrack",
                                  track_service_pb2.DownloadTrackRequest,
                                  track_service_pb2.DownloadTrackResponse, request, streaming="download",
                                  access_token=access_token)
            metadata = None
            total = 0
            seen_chunk = False
            digest = hashlib.sha256()
            for message in responses:
                if message.HasField("metadata"):
                    if metadata is not None or seen_chunk:
                        raise RemoteError("Сервер прислал повторные метаданные аудиофайла.")
                    metadata = message.metadata
                    if metadata.size_bytes < 0 or metadata.size_bytes > self.MAX_DOWNLOAD_BYTES:
                        raise RemoteError("Размер аудиофайла превышает допустимый предел.")
                    continue
                if not message.HasField("chunk"):
                    raise RemoteError("Сервер прислал некорректный блок аудиофайла.")
                if metadata is None:
                    raise RemoteError("Сервер прислал аудиоданные без метаданных.")
                chunk = message.chunk
                seen_chunk = True
                total += len(chunk)
                if total > self.MAX_DOWNLOAD_BYTES or total > metadata.size_bytes:
                    raise RemoteError("Сервер прислал аудиофайл некорректного размера.")
                output.write(chunk)
                digest.update(chunk)
                if progress:
                    progress(total, metadata.size_bytes)
            if metadata is None or total != metadata.size_bytes or digest.hexdigest().lower() != metadata.sha256.lower():
                raise RemoteError("Скачанный аудиофайл не прошёл проверку целостности.")
            output.flush()
            os.fsync(output.fileno())
            output.close()
            os.replace(temp_name, destination)
            try:
                dir_fd = os.open(destination.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
            except OSError:
                pass
            return {"file_name": metadata.file_name, "content_type": metadata.content_type,
                    "size_bytes": metadata.size_bytes, "sha256": metadata.sha256}
        except Exception:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            raise
        finally:
            if output is not None and not output.closed:
                try:
                    output.close()
                except OSError:
                    pass
            elif fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
            if responses is not None and hasattr(responses, "cancel"):
                responses.cancel()

    def import_url(self, url: str, track: dict, operation_id: str) -> dict:
        request = track_service_pb2.ImportTrackFromUrlRequest(url=url, track_id=str(track["id"]),
                                                               operation_id=operation_id)
        self._set_track_metadata(request.metadata, track)
        response = self._rpc("com.gletchick.library.TrackService", "ImportTrackFromUrl",
                             track_service_pb2.ImportTrackFromUrlRequest, track_pb2.TrackProto, request)
        return self._track_dict(response)

    @staticmethod
    def _playlist_dict(value):
        return {"id": value.id, "name": value.name, "version": value.version,
                "content_hash": value.content_hash}

    def list_playlists(self) -> list[dict]:
        response = self._rpc("com.gletchick.library.PlaylistService", "ListPlaylists",
                             empty_pb2.Empty, playlist_service_pb2.ListPlaylistsResponse,
                             empty_pb2.Empty())
        return [self._playlist_dict(item) for item in response.playlists]

    def get_playlist(self, playlist_id: str) -> dict:
        response = self._rpc("com.gletchick.library.PlaylistService", "GetPlaylist",
                             playlist_service_pb2.GetPlaylistRequest, playlist_service_pb2.PlaylistDetails,
                             playlist_service_pb2.GetPlaylistRequest(playlist_id=str(playlist_id)))
        result = self._playlist_dict(response.playlist)
        result["track_ids"] = [entry.track.id for entry in sorted(response.tracks, key=lambda entry: (entry.position, entry.track.id))]
        return result

    def create_playlist(self, playlist: dict, operation_id: str) -> dict:
        response = self._rpc("com.gletchick.library.PlaylistService", "CreatePlaylist",
                             playlist_service_pb2.CreatePlaylistRequest, playlist_service_pb2.PlaylistProto,
                             playlist_service_pb2.CreatePlaylistRequest(name=str(playlist["name"]),
                                 playlist_id=str(playlist["id"]), operation_id=operation_id))
        return self._playlist_dict(response)

    def replace_playlist(self, playlist: dict, operation_id: str) -> dict:
        request = playlist_service_pb2.ReplacePlaylistRequest(playlist_id=str(playlist["id"]),
                    name=str(playlist["name"]), track_ids=[str(i) for i in playlist.get("track_ids", [])],
                    operation_id=operation_id)
        if int(playlist.get("version", 0)) > 0:
            request.expected_version = int(playlist["version"])
        response = self._rpc("com.gletchick.library.PlaylistService", "ReplacePlaylist",
                             playlist_service_pb2.ReplacePlaylistRequest, playlist_service_pb2.PlaylistProto, request)
        return self._playlist_dict(response)

    def delete_playlist(self, playlist_id: str, operation_id: str, version: int = 0):
        request = playlist_service_pb2.DeletePlaylistRequest(playlist_id=str(playlist_id), operation_id=operation_id)
        if int(version) > 0:
            request.expected_version = int(version)
        self._rpc("com.gletchick.library.PlaylistService", "DeletePlaylist",
                  playlist_service_pb2.DeletePlaylistRequest, empty_pb2.Empty, request)

    def sync_plan(self, kind: str, entities: Iterable[dict]) -> list[dict]:
        normalized = str(kind).lower()
        method = {"track": "GetTrackSyncPlan", "tracks": "GetTrackSyncPlan",
                  "playlist": "GetPlaylistSyncPlan", "playlists": "GetPlaylistSyncPlan"}.get(normalized)
        if not method:
            raise RemoteError("Неизвестный тип данных для синхронизации.")
        request = sync_pb2.GetSyncPlanRequest(entities=[sync_pb2.LocalEntityState(
            entity_id=str(item["entity_id"]), current_hash=str(item.get("current_hash", "")),
            base_hash=str(item.get("base_hash", "")), change=int(item.get("change", 0))) for item in entities])
        response = self._rpc("com.gletchick.sync.SyncService", method,
                             sync_pb2.GetSyncPlanRequest, sync_pb2.SyncPlan, request)
        return [{"entity_id": op.entity_id, "action": int(op.action), "server_hash": op.server_hash}
                for op in response.operations]

    def check_hashes(self, tracks_hash: str, playlists_hash: str) -> dict:
        request = sync_pb2.CheckSyncHashesRequest(tracks_hash=tracks_hash, playlists_hash=playlists_hash)
        response = self._rpc("com.gletchick.sync.SyncService", "CheckSyncHashes",
                             sync_pb2.CheckSyncHashesRequest, sync_pb2.CheckSyncHashesResponse, request)
        return {"tracks_changed": response.tracks_changed, "playlists_changed": response.playlists_changed}
