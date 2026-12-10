#!/usr/bin/env python3
"""Music Sync user daemon, Unix socket protocol and Quickshell stdio bridge."""
import concurrent.futures
import fcntl
import hashlib
import json
import math
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import unquote, urlparse

# The installer normally uses Arch packages. A private venv is also supported.
DATA = Path(os.environ.get('QS_MUSIC_DATA_DIR', Path(os.environ.get('XDG_DATA_HOME', Path.home()/'.local/share'))/'quickshell/music-sync'))
VENV = DATA/'venv/bin/python3'
if __name__ == '__main__' and sys.prefix == sys.base_prefix and VENV.exists():
    os.execv(str(VENV), [str(VENV), str(Path(__file__).resolve()), *sys.argv[1:]])
sys.path.insert(0, str(Path(__file__).resolve().parent))
from store import Store, atomic_json, entity_hash, uid
from player import Mpv, PlayQueue

RUNTIME = Path(os.environ.get('QS_MUSIC_RUNTIME_DIR', Path(os.environ.get('XDG_RUNTIME_DIR', '/run/user/'+str(os.getuid())))/'quickshell-music-sync'))
FORMATS = {'.mp3', '.m4a', '.flac', '.ogg', '.opus', '.wav', '.aac', '.wma', '.aiff', '.aif', '.webm'}


def finite(value, low=0, high=1):
    value = float(value)
    if not math.isfinite(value):
        raise ValueError('Некорректное числовое значение')
    return max(low, min(high, value))


def local_path(value):
    value = str(value)
    if value.startswith('file://'):
        parsed = urlparse(value)
        if parsed.netloc not in ('', 'localhost'):
            raise ValueError('Поддерживаются только локальные файлы')
        value = unquote(parsed.path)
    return Path(value).expanduser().resolve()


def text(value, required=False):
    value = str(value or '').strip()[:4096]
    if required and not value:
        raise ValueError('Заполните название')
    return value


class Engine:
    def __init__(self, data=DATA, runtime=RUNTIME, player_factory=Mpv):
        self.data, self.runtime = Path(data), Path(runtime)
        self.data.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.runtime.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.lock = threading.RLock()
        self.config = dict(server='music.gletchick.com:443', tls=True, device_name=socket.gethostname(), auto_download=True)
        self.config.update(self.read_json('config.json'))
        self.session = self.read_json('session.json')
        if self.session.get('server') != self.config['server']:
            self.session = {}
        self.error = ''
        self.sync_state = dict(busy=False, status='Локальная библиотека', error='', last_sync=0, downloads=[])
        self.worker = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix='music-actions')
        self.playback = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix='music-playback')
        self.downloader = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix='music-downloads')
        self.pending = 0
        self.downloads = {}
        self.download_locks = {}
        self.remote_client = None
        self.epoch = 0
        self.player = player_factory(self.runtime, self.on_player_event)
        self.status, self.position, self.duration = 'Stopped', 0., 0.
        self.history_event = None
        self.sample_position, self.sample_time = None, None
        self.last_save = 0
        self.last_sync_attempt = 0
        self.closed = False
        self.activate_store()

    def read_json(self, name):
        try:
            return json.loads((self.data/name).read_text())
        except (OSError, ValueError):
            return {}

    def activate_store(self):
        self.epoch += 1
        subject = self.session.get('subject') or 'guest'
        self.account_key = hashlib.sha256((self.config['server']+'\0'+subject).encode()).hexdigest()
        self.account_dir = self.data/'accounts'/self.account_key
        self.media_dir = self.account_dir/'audio'
        self.media_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.store = Store(self.account_dir/'library.sqlite3')
        self.queue = PlayQueue(self.store.setting('queue', {}))
        self.position = self.store.setting('position', 0)
        self.volume = self.store.setting('volume', .8)
        self.last_volume = self.store.setting('last_volume', self.volume or .8)
        self.bands = self.store.setting('equalizer', [0]*10)
        track = self.store.get('tracks', self.queue.current) if self.queue.current else None
        self.duration = track.get('duration_seconds') or 0 if track else 0
        self.status = 'Paused' if track else 'Stopped'
        self.loaded = False
        self.remote_client = None
        self.downloads = {}

    def save_session(self, session):
        with self.lock:
            session = dict(session)
            if session:
                session['server'] = self.config['server']
            self.session = session
            atomic_json(self.data/'session.json', session)

    def remote(self):
        with self.lock:
            if self.closed:
                raise RuntimeError('Сервис останавливается')
            if self.remote_client is None:
                from remote import Remote
                epoch = self.epoch
                def save_active_session(session):
                    with self.lock:
                        if epoch != self.epoch or self.closed:
                            raise RuntimeError('Операция отменена после смены аккаунта')
                        self.save_session(session)
                self.remote_client = Remote(dict(self.config), self.session, save_active_session)
            return self.remote_client

    def snapshot(self):
        with self.lock:
            tracks = sorted(self.store.all('tracks'), key=lambda t: t.get('created_at', 0), reverse=True)
            for track in tracks:
                track['available'] = bool(track.get('path') and Path(track['path']).is_file())
            track_map = {t['id']: t for t in tracks}
            current = track_map.get(self.queue.current, {})
            queue = [dict(track_map.get(key, dict(id=key, name='Удалённый трек', available=False)), queue_index=i) for i, key in enumerate(self.queue.ids)]
            conflicts = [dict(item, kind=kind) for kind in ('tracks', 'playlists') for item in self.store.all(kind, deleted=True) if item.get('conflict')]
            return dict(tracks=tracks, playlists=self.store.all('playlists'), history=self.store.history(), queue=queue,
                        current=current, index=self.queue.index, status=self.status, position=self.position,
                        duration=self.duration, volume=self.volume, mode=self.queue.mode, equalizer=self.bands,
                        account=dict(username=self.session.get('username', ''), authenticated=bool(self.session.get('refresh_token')),
                                     device_name=self.config['device_name']), config=dict(self.config),
                        sync=dict(self.sync_state, conflicts=conflicts, downloads=list(self.downloads.values())), error=self.error)

    def submit(self, command):
        if not isinstance(command, dict) or not isinstance(command.get('action'), str):
            return
        fast = {'toggle', 'pause', 'resume', 'seek', 'volume', 'mute', 'mode', 'equalizer', 'dismiss_error'}
        with self.lock:
            if self.closed:
                return
            if command['action'] in fast:
                try:
                    self.dispatch(command)
                except Exception as error:
                    self.set_error(error)
                return
            if self.pending >= 128:
                self.error = 'Слишком много ожидающих команд'
                return
            self.pending += 1
            epoch = self.epoch
        playback_actions = {'play', 'load', 'next', 'previous', 'advance', 'enqueue', 'queue_move', 'queue_remove', 'queue_clear', 'queue_jump', 'stop'}
        executor = self.playback if command['action'] in playback_actions else self.worker
        executor.submit(self.execute, command, epoch)

    def execute(self, command, epoch=None):
        try:
            if epoch is not None and (epoch != self.epoch or self.closed):
                return
            self.error = ''
            self.dispatch(command, epoch)
        except Exception as error:
            self.set_error(error)
        finally:
            with self.lock:
                self.pending -= 1

    def set_error(self, error):
        # Do not expose arbitrary gRPC details, subprocess output or credentials.
        if isinstance(error, (ValueError, RuntimeError, FileNotFoundError)):
            self.error = str(error)[:500]
        else:
            self.error = 'Не удалось выполнить действие ('+type(error).__name__+')'

    def persist(self):
        with self.lock:
            self.store.save_setting('queue', self.queue.snapshot())
            self.store.save_setting('position', self.position)
            self.store.save_setting('volume', self.volume)
            self.store.save_setting('last_volume', self.last_volume)
            self.store.save_setting('equalizer', self.bands)
            self.save_history()

    def changed(self, kind, item):
        item['content_hash'] = entity_hash(kind, item)
        item['change'] = 4 if item.get('deleted') else (1 if item.get('base_hash') == item['content_hash'] else (3 if item.get('base_hash') else 2))
        item['operation_id'] = uid()
        item.pop('replace_operation_id', None)
        item.pop('metadata_operation_id', None)
        item.pop('conflict', None)
        self.store.put(kind, item)

    def require(self, kind, key):
        item = self.store.get(kind, key)
        if not item or item.get('deleted'):
            raise ValueError('Элемент не найден')
        return item

    def dispatch(self, c, expected_epoch=None):
        action = c['action']
        if action in ('toggle', 'pause', 'resume'):
            with self.lock:
                if action == 'pause' or (action == 'toggle' and self.status == 'Playing'):
                    self.save_history()
                    self.player.command('set_property', 'pause', True)
                    self.status = 'Paused' if self.queue.current else 'Stopped'
                    self.sample_position = None
                elif self.loaded:
                    self.player.command('set_property', 'pause', False)
                    self.status = 'Playing'
                    self.sample_position = None
                elif self.queue.current:
                    self.submit(dict(action='load', position=self.position))
            return
        if action == 'dismiss_error':
            self.error = ''
        elif action == 'seek':
            with self.lock:
                self.position = finite(c['position'], 0, self.duration or 86400)
                self.sample_position = None
                self.player.command('seek', self.position, 'absolute+exact')
        elif action in ('volume', 'mute'):
            with self.lock:
                self.volume = finite(c['value']) if action == 'volume' else (0 if self.volume > 0 else self.last_volume)
                if self.volume > 0:
                    self.last_volume = self.volume
                self.player.command('set_property', 'volume', self.volume*100)
                self.store.save_setting('volume', self.volume)
                self.store.save_setting('last_volume', self.last_volume)
        elif action == 'mode':
            with self.lock:
                self.queue.set_mode(c['value'])
                self.persist()
        elif action == 'equalizer':
            with self.lock:
                if len(c['bands']) != 10:
                    raise ValueError('Ожидается десять полос эквалайзера')
                self.bands = [finite(x, -12, 12) for x in c['bands']]
                self.player.equalizer(self.bands)
                self.persist()
        elif action == 'play':
            ids = c.get('ids', [])
            if not isinstance(ids, list) or not ids or len(ids) > 100000:
                raise ValueError('Выберите треки для воспроизведения')
            with self.lock:
                if expected_epoch is not None and expected_epoch != self.epoch:
                    return
                for key in ids:
                    self.require('tracks', key)
                self.save_history()
                self.queue.set(ids, int(c.get('index', 0)))
                self.persist()
            self.load(expected_epoch=expected_epoch)
        elif action == 'load':
            self.load(c.get('position', 0), expected_epoch)
        elif action in ('next', 'previous', 'advance'):
            with self.lock:
                if expected_epoch is not None and expected_epoch != self.epoch:
                    return
                self.save_history()
                if action == 'previous' and self.queue.current and self.position > 3:
                    self.position, self.sample_position = 0, None
                    self.player.command('seek', 0, 'absolute+exact')
                    self.persist()
                    return
                advanced = self.queue.advance(auto=bool(c.get('auto')), previous=action == 'previous')
                if not advanced:
                    if not c.get('auto'):
                        return
                    self.stop()
                    self.persist()
                    return
            self.load(expected_epoch=expected_epoch)
        elif action in ('enqueue', 'queue_move', 'queue_remove', 'queue_jump', 'stop', 'queue_clear'):
            with self.lock:
                if expected_epoch is not None and expected_epoch != self.epoch:
                    return
                removed = False
                jump = action == 'queue_jump'
                if action == 'enqueue':
                    self.require('tracks', c['id'])
                    self.queue.append(c['id'])
                elif action == 'queue_move':
                    self.queue.move(int(c['index']), int(c['to']))
                elif action == 'queue_remove':
                    removed = self.queue.remove(int(c['index']))
                elif action == 'queue_jump':
                    index = int(c['index'])
                    if not 0 <= index < len(self.queue.ids):
                        raise ValueError('Трек отсутствует в очереди')
                    self.queue.index = index
                elif action == 'stop':
                    self.stop()
                elif action == 'queue_clear':
                    self.stop()
                    self.queue.set([])
                if removed and not self.queue.current:
                    self.stop()
                self.persist()
            if (removed or jump) and self.queue.current:
                self.load(expected_epoch=expected_epoch)
        elif action == 'import':
            self.import_files(c.get('paths', []))
        elif action == 'import_url':
            if urlparse(c.get('url', '')).scheme not in ('http', 'https'):
                raise ValueError('Укажите HTTP/HTTPS ссылку на аудио')
            item = dict(id=uid(), name=text(c.get('name'), True), artist=text(c.get('artist')),
                        album=text(c.get('album')), server_import=True, import_url=c['url'],
                        operation_id=uid(), change=1, created_at=time.time())
            if not self.session.get('refresh_token'):
                raise ValueError('Войдите в аккаунт для импорта по ссылке')
            self.store.put('tracks', item)
            result = self.remote().import_url(c['url'], item, item['operation_id'])
            self.store.put('tracks', dict(item, **result))
            self.sync_once()
        elif action == 'track_update':
            item = self.require('tracks', c['id'])
            if not item.get('path') or not Path(item['path']).is_file():
                self.download(c['id'])
                item = self.require('tracks', c['id'])
            for key in ('name', 'artist', 'album'):
                item[key] = text(c.get(key), key == 'name')
            self.changed('tracks', item)
        elif action == 'track_delete':
            item = self.require('tracks', c['id'])
            with self.lock:
                for i in reversed(range(len(self.queue.ids))):
                    if self.queue.ids[i] == item['id']:
                        if self.queue.current == item['id']:
                            self.stop()
                        self.queue.remove(i)
                for playlist in self.store.all('playlists'):
                    if item['id'] in playlist.get('track_ids', []):
                        playlist['track_ids'] = [x for x in playlist['track_ids'] if x != item['id']]
                        self.changed('playlists', playlist)
                item['deleted'] = True
                item['change'], item['operation_id'] = 4, uid()
                self.store.put('tracks', item)
                if not item.get('base_hash') and not item.get('server_import') and not item.get('pending_upload'):
                    self.remove_local('tracks', item['id'])
                self.persist()
        elif action == 'download':
            self.download(c['id'])
        elif action == 'playlist_create':
            self.changed('playlists', dict(id=uid(), name=text(c.get('name'), True), track_ids=[], created_at=time.time()))
        elif action.startswith('playlist_'):
            item = self.require('playlists', c['id'])
            ids = item.setdefault('track_ids', [])
            if action == 'playlist_delete':
                item['deleted'] = True
            elif action == 'playlist_rename':
                item['name'] = text(c.get('name'), True)
            elif action == 'playlist_add':
                self.require('tracks', c['track_id'])
                if c['track_id'] not in ids:
                    ids.append(c['track_id'])
            elif action == 'playlist_remove':
                item['track_ids'] = [key for key in ids if key != c['track_id']]
            elif action == 'playlist_move':
                a, b = int(c['index']), int(c['to'])
                if not (0 <= a < len(ids) and 0 <= b < len(ids)):
                    raise ValueError('Неверная позиция в плейлисте')
                ids.insert(b, ids.pop(a))
            else:
                raise ValueError('Неизвестное действие плейлиста')
            self.changed('playlists', item)
            if item.get('deleted') and not item.get('base_hash') and not item.get('pending_upload'):
                self.remove_local('playlists', item['id'])
        elif action in ('login', 'register'):
            if self.session.get('refresh_token'):
                raise ValueError('Сначала выйдите из текущего аккаунта')
            self.config['device_name'] = text(c.get('device_name')) or self.config['device_name']
            atomic_json(self.data/'config.json', self.config)
            remote = self.remote()
            session = remote.login(text(c.get('username'), True), c.get('password', ''), register=action == 'register')
            session['username'] = text(c['username'])
            self.switch_account(session)
            self.sync_once()
        elif action == 'logout':
            try:
                self.remote().logout()
            except Exception:
                pass
            self.switch_account({})
            self.sync_state.update(status='Локальная библиотека', error='', last_sync=0)
        elif action == 'settings':
            server = text(c.get('server', self.config['server']), True)
            if any(ch in server for ch in ('/', '@', ' ', '\n')) or ':' not in server:
                raise ValueError('Адрес сервера: hostname:port')
            if (server != self.config['server'] or bool(c.get('tls', self.config['tls'])) != self.config['tls']) and self.session.get('refresh_token'):
                raise ValueError('Перед сменой сервера или TLS выйдите из аккаунта')
            with self.lock:
                old_server = self.config['server']
                self.config.update(server=server, tls=bool(c.get('tls', self.config['tls'])),
                                   auto_download=bool(c.get('auto_download', self.config['auto_download'])),
                                   device_name=text(c.get('device_name')) or self.config['device_name'])
                atomic_json(self.data/'config.json', self.config)
                if self.remote_client:
                    self.remote_client.close()
                self.remote_client = None
            if old_server != server:
                self.switch_account({})
        elif action == 'sync':
            self.sync_once()
        elif action == 'resolve_conflict':
            self.resolve_conflict(c['kind'], c['id'], c['choice'])
        elif action == 'history_clear':
            with self.lock:
                self.store.clear_history()
                self.history_event = None
        else:
            raise ValueError('Неизвестная команда плеера')

    def stop(self):
        with self.lock:
            self.save_history()
            self.history_event = None
            self.sample_position = None
            self.player.command('stop')
            self.status, self.loaded, self.position = 'Stopped', False, 0

    def switch_account(self, session):
        with self.lock:
            if self.remote_client:
                self.remote_client.close()
            self.stop()
            self.persist()
            self.save_session(session)
            self.store.close()
            self.activate_store()

    def load(self, position=0, expected_epoch=None):
        with self.lock:
            if expected_epoch is not None and expected_epoch != self.epoch:
                return
            self.stop()
            epoch, key = self.epoch, self.queue.current
            item = self.require('tracks', key)
        if not item.get('path') or not Path(item['path']).is_file():
            self.download(item['id'])
            if epoch != self.epoch:
                return
            item = self.require('tracks', item['id'])
        with self.lock:
            if epoch != self.epoch or key != self.queue.current or self.closed:
                return
            self.save_history()
            self.history_event = dict(id=uid(), track_id=item['id'], name=item['name'], artist=item.get('artist', ''),
                                      album=item.get('album', ''), played_at=time.time(), listened_seconds=0)
            self.history_saved = 0
            self.sample_position = None
            self.position, self.duration = finite(position, 0, 86400), item.get('duration_seconds') or 0
            self.player.load(item['path'], self.position)
            self.player.command('set_property', 'volume', self.volume*100)
            self.player.equalizer(self.bands)
            self.loaded, self.status = True, 'Playing'
            self.persist()

    def on_player_event(self, event):
        with self.lock:
            if self.closed:
                return
            if event.get('request_id') == 1001 and event.get('error') != 'success':
                self.error = 'mpv не смог применить эквалайзер'
            elif event.get('event') == 'property-change':
                name, value = event.get('name'), event.get('data')
                if name == 'time-pos' and isinstance(value, (int, float)):
                    now = time.monotonic()
                    if self.sample_position is not None and self.status == 'Playing' and self.history_event:
                        progress = value-self.sample_position
                        elapsed = now-self.sample_time
                        if 0 < progress <= elapsed+1.5:
                            self.history_event['listened_seconds'] += min(progress, elapsed)
                            if self.history_event['listened_seconds']-getattr(self, 'history_saved', 0) >= 5:
                                self.save_history()
                    self.position = max(0, value)
                    self.sample_position, self.sample_time = value, now
                elif name == 'duration' and isinstance(value, (int, float)):
                    self.duration = max(0, value)
                elif name == 'pause' and self.loaded:
                    self.status = 'Paused' if value else 'Playing'
                    self.sample_position = None
                    self.save_history()
                elif name == 'volume' and isinstance(value, (int, float)):
                    self.volume = finite(value/100)
            elif event.get('event') == 'end-file':
                self.save_history()
                self.sample_position = None
                if event.get('reason') == 'eof' and self.loaded:
                    self.submit(dict(action='advance', auto=True))
                elif event.get('reason') == 'error':
                    self.status, self.loaded = 'Stopped', False
                    self.error = 'mpv не смог воспроизвести файл'
            elif event.get('event') == 'disconnected':
                self.status, self.loaded = 'Stopped', False
                self.error = 'Потеряно соединение с mpv; запустите трек снова'

    def save_history(self):
        if self.history_event and self.history_event['listened_seconds'] >= 10:
            self.store.save_history(self.history_event)
            self.history_saved = self.history_event['listened_seconds']

    def import_files(self, paths):
        if not isinstance(paths, list) or len(paths) > 10000:
            raise ValueError('Некорректный список файлов')
        seen = {t.get('file_hash') for t in self.store.all('tracks')}
        count, failed = 0, 0
        for value in paths:
            root = local_path(value)
            if not root.exists():
                raise FileNotFoundError('Путь не найден: '+str(root))
            files = root.rglob('*') if root.is_dir() else [root]
            for source in files:
                if not source.is_file() or source.suffix.lower() not in FORMATS:
                    continue
                if self.closed:
                    return
                self.sync_state['status'] = 'Импорт: '+source.name
                try:
                    # Copy once into owned storage. Hash the bytes being copied,
                    # not a source that another program could change afterward.
                    temp = self.media_dir/(uid()+'.part')
                    digest = hashlib.sha256()
                    try:
                        with source.open('rb') as src, temp.open('wb') as dst:
                            for chunk in iter(lambda: src.read(1024*1024), b''):
                                digest.update(chunk)
                                dst.write(chunk)
                        file_hash = digest.hexdigest()
                        if file_hash in seen:
                            continue
                        result = subprocess.run(['ffprobe', '-v', 'error', '-show_format', '-show_streams', '-of', 'json', str(temp)],
                                                capture_output=True, timeout=30, check=True)
                        info = json.loads(result.stdout)
                        tags = {k.lower(): v for k, v in info.get('format', {}).get('tags', {}).items()}
                        stream_tags = next((s.get('tags', {}) for s in info.get('streams', []) if s.get('codec_type') == 'audio'), {})
                        tags = dict({k.lower(): v for k, v in stream_tags.items()}, **tags)
                        key = uid()
                        dest = self.media_dir/(key+source.suffix.lower())
                        duration = info.get('format', {}).get('duration')
                        item = dict(id=key, name=text(tags.get('title')) or source.stem,
                                    artist=text(tags.get('artist')), album=text(tags.get('album')),
                                    duration_seconds=int(float(duration)) if duration else None,
                                    path=str(dest), file_hash=file_hash, created_at=time.time(), version=0)
                        os.replace(temp, dest)
                        self.extract_art(item)
                        self.changed('tracks', item)
                        seen.add(file_hash)
                        count += 1
                    finally:
                        temp.unlink(missing_ok=True)
                except (OSError, ValueError, subprocess.SubprocessError):
                    failed += 1
        self.sync_state['status'] = f'Импортировано: {count}; ошибок: {failed}'
        if failed:
            self.error = f'Не удалось импортировать файлов: {failed}'

    def extract_art(self, item, media=None):
        art = (media or self.media_dir)/(hashlib.sha256(item['id'].encode()).hexdigest()+'.jpg')
        try:
            result = subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-i', item['path'],
                                     '-map', '0:v:0', '-frames:v', '1', '-vf', 'scale=512:512:force_original_aspect_ratio=decrease',
                                     str(art)], capture_output=True, timeout=30)
            if result.returncode == 0 and art.is_file():
                item['art'] = art.as_uri()
        except (OSError, subprocess.SubprocessError):
            pass

    def download(self, key):
        item = self.require('tracks', key)
        if item.get('path') and Path(item['path']).is_file():
            return
        if not self.session.get('refresh_token'):
            raise ValueError('Войдите в аккаунт для скачивания треков')
        with self.lock:
            lock = self.download_locks.setdefault((self.account_key, key), threading.Lock())
            account, store, remote, media = self.epoch, self.store, self.remote(), self.media_dir
        with lock:
            if account != self.epoch:
                return
            item = self.require('tracks', key)
            if item.get('path') and Path(item['path']).is_file():
                return
            dest = media/(hashlib.sha256(key.encode()).hexdigest()+'.audio')
            def progress(received, total):
                with self.lock:
                    if account == self.epoch:
                        self.downloads[key] = dict(id=key, name=item['name'], received=received, total=total,
                                                   progress=received/total if total else 0, status='Скачивание')
            try:
                remote.download_track(key, dest, progress)
                downloaded = dict(item, path=str(dest))
                with dest.open('rb') as audio:
                    downloaded['file_hash'] = hashlib.file_digest(audio, 'sha256').hexdigest()
                self.extract_art(downloaded, media)
                with self.lock:
                    if account != self.epoch or self.closed:
                        return
                    latest = store.get('tracks', key)
                    if not latest or latest.get('deleted'):
                        dest.unlink(missing_ok=True)
                        return
                    for field_name in ('path', 'file_hash', 'art'):
                        if field_name in downloaded:
                            latest[field_name] = downloaded[field_name]
                    store.put('tracks', latest)
                    self.downloads.pop(key, None)
            except Exception:
                with self.lock:
                    if account == self.epoch:
                        self.downloads[key] = dict(id=key, name=item['name'], status='Ошибка; нажмите скачать для повтора', progress=0)
                raise

    def auto_download(self, key, account):
        if account != self.epoch or self.closed:
            return
        try:
            self.download(key)
        except Exception as error:
            with self.lock:
                if account == self.epoch:
                    self.set_error(error)

    def adopt(self, kind, remote):
        with self.lock:
            old = self.store.get(kind, remote['id']) or {}
            remote = dict(remote)
            if kind == 'tracks':
                for key in ('album', 'duration_seconds'):
                    remote.setdefault(key, None)
                remote.setdefault('content_hash', '')
            item = dict(old, **remote)
            if (kind == 'tracks' and old.get('path') and Path(old['path']).is_file()
                    and old.get('content_hash') != remote.get('content_hash')
                    and entity_hash(kind, item) != remote.get('content_hash')):
                for field_name in ('path', 'art', 'file_hash'):
                    item.pop(field_name, None)
            item.update(base_hash=remote.get('content_hash') or '', change=1, deleted=False)
            item.pop('conflict', None)
            item.pop('operation_id', None)
            item.pop('replace_operation_id', None)
            item.pop('server_import', None)
            item.pop('import_url', None)
            item.pop('pending_upload', None)
            item.pop('metadata_operation_id', None)
            item.setdefault('created_at', time.time())
            self.store.put(kind, item)
            return item

    def remove_local(self, kind, key):
        with self.lock:
            item = self.store.get(kind, key)
            if not item:
                return
            if kind == 'tracks':
                if self.queue.current == key:
                    self.stop()
                for i in reversed(range(len(self.queue.ids))):
                    if self.queue.ids[i] == key:
                        self.queue.remove(i)
                for field_name in ('path', 'art'):
                    value = item.get(field_name)
                    if value:
                        path = local_path(value)
                        if path.is_relative_to(self.media_dir):
                            path.unlink(missing_ok=True)
                self.persist()
            self.store.delete(kind, key)

    def upload(self, kind, item):
        remote = self.remote()
        operation = item.get('operation_id') or uid()
        item['operation_id'] = operation
        if not item.get('base_hash') and not item.get('deleted'):
            item['pending_upload'] = True
        self.store.put(kind, item)
        if item.get('deleted'):
            try:
                (remote.delete_track if kind == 'tracks' else remote.delete_playlist)(item['id'], operation, int(item.get('version', 0)))
            except Exception as error:
                if getattr(error, 'code', '') != 'NOT_FOUND':
                    raise
            self.remove_local(kind, item['id'])
            return
        if kind == 'tracks':
            if not item.get('base_hash'):
                try:
                    result = remote.create_track(item, operation)
                except Exception as error:
                    if getattr(error, 'code', '') != 'ALREADY_EXISTS':
                        raise
                    result = remote.get_track(item['id'])
                fields = ('name', 'artist', 'album', 'duration_seconds')
                if any((result.get(k) or '') != (item.get(k) or '') for k in fields):
                    item['metadata_operation_id'] = item.get('metadata_operation_id') or uid()
                    self.store.put(kind, item)
                    metadata = dict(item, version=result.get('version', 0))
                    result = remote.update_track(metadata, item['metadata_operation_id'])
                if result.get('status') != 3:
                    if not item.get('path'):
                        raise RuntimeError('Нет файла для загрузки на сервер')
                    result = remote.upload_track(item['id'], item['path'])
            else:
                result = remote.update_track(item, operation)
        else:
            if not item.get('base_hash'):
                if not item.get('replace_operation_id'):
                    try:
                        result = remote.create_playlist(item, operation)
                    except Exception as error:
                        if getattr(error, 'code', '') != 'ALREADY_EXISTS':
                            raise
                        result = remote.get_playlist(item['id'])
                    # Keep both the expected version and ID across interrupted replacements.
                    item['version'] = result['version']
                    item['replace_operation_id'] = uid()
                    self.store.put(kind, item)
                result = remote.replace_playlist(item, item['replace_operation_id'])
            else:
                result = remote.replace_playlist(item, operation)
            result['track_ids'] = item.get('track_ids', [])
        self.adopt(kind, result)

    def sync_once(self):
        if not self.session.get('refresh_token'):
            raise ValueError('Войдите в аккаунт для синхронизации')
        remote = self.remote()
        self.last_sync_attempt = time.monotonic()
        self.sync_state.update(busy=True, status='Синхронизация', error='')
        try:
            # URL imports are asynchronous on the server. Keep their stable
            # operation IDs and never advertise their metadata as a local upload.
            for item in self.store.all('tracks', deleted=True):
                if not item.get('server_import'):
                    continue
                if item.get('deleted'):
                    self.upload('tracks', item)
                    continue
                try:
                    result = remote.get_track(item['id'])
                except Exception as error:
                    if getattr(error, 'code', '') != 'NOT_FOUND':
                        raise
                    result = remote.import_url(item['import_url'], item, item['operation_id'])
                if result.get('status') == 3:
                    self.adopt('tracks', result)
                else:
                    self.store.put('tracks', dict(item, **result))
                    if result.get('status') == 4:
                        self.error = 'Сервер не смог импортировать: '+item['name']
            for kind in ('tracks', 'playlists'):
                # Resume our own interrupted create/upload before asking for a
                # three-way plan: its partially created server row is not a
                # concurrent edit from another device.
                for pending in self.store.all(kind, deleted=True):
                    if pending.get('pending_upload') and not pending.get('conflict'):
                        try:
                            self.upload(kind, pending)
                        except Exception as error:
                            if getattr(error, 'code', '') not in ('ABORTED', 'FAILED_PRECONDITION'):
                                raise
                            pending['conflict'] = True
                            self.store.put(kind, pending)
                rows = [x for x in self.store.all(kind, deleted=True) if not x.get('server_import')]
                pending_ids = {x['id'] for x in self.store.all(kind, deleted=True) if x.get('server_import')}
                entities = [dict(entity_id=x['id'], current_hash=x.get('content_hash') or '', base_hash=x.get('base_hash') or '',
                                 change=x.get('change', 1)) for x in rows]
                operations = remote.sync_plan(kind, entities)
                for operation in operations:
                    key, action = operation['entity_id'], operation['action']
                    if key in pending_ids:
                        continue
                    item = self.store.get(kind, key)
                    self.sync_state['status'] = 'Синхронизация: '+(item or {}).get('name', key)
                    try:
                        if action == 2 or action == 5:
                            if item and not item.get('conflict'):
                                self.upload(kind, item)
                        elif action in (3, 7):
                            if item and item.get('conflict'):
                                continue
                            if action == 7 and item and item.get('deleted'):
                                self.remove_local(kind, key)
                            else:
                                result = (remote.get_track if kind == 'tracks' else remote.get_playlist)(key)
                                self.adopt(kind, result)
                        elif action == 4:
                            self.remove_local(kind, key)
                        elif action == 6 and item:
                            item['conflict'] = True
                            self.store.put(kind, item)
                    except Exception as error:
                        if getattr(error, 'code', '') in ('ABORTED', 'FAILED_PRECONDITION') and item:
                            item['conflict'] = True
                            self.store.put(kind, item)
                        else:
                            raise
            self.sync_state.update(last_sync=time.time(), status='Синхронизировано')
            if self.config['auto_download']:
                for item in self.store.all('tracks'):
                    if item.get('status') == 3 and not (item.get('path') and Path(item['path']).is_file()):
                        if item['id'] not in self.downloads:
                            self.downloads[item['id']] = dict(id=item['id'], name=item['name'], status='В очереди', progress=0)
                            self.downloader.submit(self.auto_download, item['id'], self.epoch)
        except Exception as error:
            self.set_error(error)
            self.sync_state.update(error=self.error, status='Синхронизация отложена')
        finally:
            self.sync_state['busy'] = False

    def resolve_conflict(self, kind, key, choice):
        if kind not in ('tracks', 'playlists') or choice not in ('local', 'server'):
            raise ValueError('Некорректное разрешение конфликта')
        item = self.store.get(kind, key)
        if not item or not item.get('conflict'):
            return
        remote = self.remote()
        try:
            result = (remote.get_track if kind == 'tracks' else remote.get_playlist)(key)
        except Exception as error:
            if getattr(error, 'code', '') != 'NOT_FOUND':
                raise
            result = None
        if choice == 'server':
            if result:
                self.adopt(kind, result)
            else:
                self.remove_local(kind, key)
        else:
            if result:
                item['version'], item['base_hash'] = result['version'], result.get('content_hash') or ''
            else:
                if item.get('deleted'):
                    self.remove_local(kind, key)
                    return
                # A server tombstone cannot be recreated with the same UUID.
                old_key = item['id']
                item['id'], item['version'], item['base_hash'] = uid(), 0, ''
                item.pop('replace_operation_id', None)
                self.store.delete(kind, old_key)
                if kind == 'tracks':
                    for playlist in self.store.all('playlists'):
                        if old_key in playlist.get('track_ids', []):
                            playlist['track_ids'] = [item['id'] if x == old_key else x for x in playlist['track_ids']]
                            self.changed('playlists', playlist)
                    with self.lock:
                        self.queue.ids = [item['id'] if x == old_key else x for x in self.queue.ids]
            item.pop('conflict', None)
            item['operation_id'] = uid()
            self.store.put(kind, item)
            self.upload(kind, item)
        self.sync_once()

    def tick(self):
        if time.monotonic()-self.last_save >= 5:
            self.persist()
            self.last_save = time.monotonic()
        if self.session.get('refresh_token') and not self.pending and time.monotonic()-self.last_sync_attempt >= 60:
            self.last_sync_attempt = time.monotonic()
            self.submit(dict(action='sync'))

    def close(self):
        with self.lock:
            self.closed = True
            self.persist()
        if self.remote_client:
            self.remote_client.close()
        self.player.close()
        self.worker.shutdown(wait=True, cancel_futures=True)
        self.playback.shutdown(wait=True, cancel_futures=True)
        self.downloader.shutdown(wait=True, cancel_futures=True)
        self.store.close()


def prepare_runtime():
    RUNTIME.mkdir(parents=True, exist_ok=True, mode=0o700)
    if RUNTIME.stat().st_uid != os.getuid():
        raise RuntimeError('Каталог IPC принадлежит другому пользователю')
    RUNTIME.chmod(0o700)


def serve_client(connection, engine):
    stopped = threading.Event()
    def receive():
        try:
            with connection.makefile('rb') as source:
                while not stopped.is_set():
                    line = source.readline(1024*1024+1)
                    if not line or len(line) > 1024*1024:
                        break
                    try:
                        engine.submit(json.loads(line))
                    except (ValueError, TypeError):
                        break
        except OSError:
            pass
        stopped.set()
    threading.Thread(target=receive, daemon=True).start()
    try:
        while not stopped.is_set() and not engine.closed:
            message = json.dumps(engine.snapshot(), ensure_ascii=False, allow_nan=False)+'\n'
            connection.sendall(message.encode())
            stopped.wait(.5)
    except (OSError, ValueError):
        pass
    finally:
        stopped.set()
        try:
            connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        connection.close()


def daemon():
    os.umask(0o077)
    prepare_runtime()
    lock_file = (RUNTIME/'daemon.lock').open('w')
    try:
        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return
    path = RUNTIME/'service.sock'
    path.unlink(missing_ok=True)
    listener = socket.socket(socket.AF_UNIX)
    listener.bind(str(path))
    listener.listen(8)
    listener.settimeout(.5)
    engine = Engine()
    stop = threading.Event()
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: stop.set())
    try:
        from mpris import Mpris
        mpris = Mpris(engine)
        mpris.start()
    except (ImportError, RuntimeError):
        engine.error = 'MPRIS недоступен: установите python-gobject и проверьте D-Bus сессии'
        mpris = None
    try:
        while not stop.is_set():
            try:
                connection, _ = listener.accept()
                threading.Thread(target=serve_client, args=(connection, engine), daemon=True).start()
            except socket.timeout:
                pass
            engine.tick()
    finally:
        listener.close()
        if mpris:
            mpris.close()
        engine.close()
        path.unlink(missing_ok=True)


def connect_service():
    prepare_runtime()
    def connect():
        connection = socket.socket(socket.AF_UNIX)
        try:
            connection.connect(str(RUNTIME/'service.sock'))
        except OSError:
            connection.close()
            raise
        return connection
    try:
        return connect()
    except OSError:
        pass
    if not os.environ.get('QS_MUSIC_RUNTIME_DIR'):
        try:
            subprocess.run(['systemctl', '--user', 'start', 'quickshell-music.service'], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            pass
    for _ in range(10):
        try:
            return connect()
        except OSError:
            time.sleep(.1)
    # Also works before running install.sh. flock prevents duplicate daemons.
    DATA.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (DATA/'daemon.log').open('a') as log:
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()), 'daemon'], stdin=subprocess.DEVNULL,
                         stdout=log, stderr=log, start_new_session=True)
    for _ in range(50):
        try:
            return connect()
        except OSError:
            time.sleep(.1)
    raise RuntimeError('Не удалось запустить музыкальный сервис')


def bridge():
    connection = connect_service()
    def forward():
        try:
            for line in sys.stdin:
                if len(line) <= 1024*1024:
                    connection.sendall(line.encode())
        except OSError:
            pass
        finally:
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
    threading.Thread(target=forward, daemon=True).start()
    try:
        with connection.makefile('rb') as source:
            for line in source:
                sys.stdout.buffer.write(line)
                sys.stdout.buffer.flush()
    except (BrokenPipeError, OSError):
        pass
    finally:
        connection.close()


if __name__ == '__main__':
    try:
        if len(sys.argv) > 1 and sys.argv[1] == 'daemon':
            daemon()
        elif len(sys.argv) > 1 and sys.argv[1] == 'command':
            with connect_service() as connection:
                connection.sendall((sys.stdin.readline().strip()+'\n').encode())
        else:
            bridge()
    except (RuntimeError, OSError) as error:
        print(json.dumps(dict(error=str(error)), ensure_ascii=False), flush=True)
        sys.exit(1)
