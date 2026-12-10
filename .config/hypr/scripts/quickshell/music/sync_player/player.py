"""Queue semantics and mpv JSON IPC. No shell interpolation or user mpv config."""
import json
import random
import socket
import subprocess
import threading
import time


class PlayQueue:
    def __init__(self, saved=None):
        saved = saved or {}
        self.ids = saved.get('ids', [])
        self.index = saved.get('index', -1)
        self.mode = saved.get('mode', 'sequential')
        if not 0 <= self.index < len(self.ids):
            self.index = 0 if self.ids else -1
        self.order = saved.get('order', list(range(len(self.ids))))
        if sorted(self.order) != list(range(len(self.ids))):
            self.rebuild()

    @property
    def current(self):
        return self.ids[self.index] if 0 <= self.index < len(self.ids) else None

    def snapshot(self):
        return dict(ids=self.ids[:], index=self.index, mode=self.mode, order=self.order[:])

    def rebuild(self):
        self.order = list(range(len(self.ids)))
        if self.mode == 'shuffle' and self.ids:
            self.order.remove(self.index)
            random.shuffle(self.order)
            self.order.insert(0, self.index)

    def set(self, ids, index=0):
        self.ids = list(ids)
        self.index = max(0, min(index, len(ids)-1)) if ids else -1
        self.rebuild()

    def set_mode(self, mode):
        if mode not in ('sequential', 'shuffle', 'repeat_one'):
            raise ValueError('Неизвестный режим воспроизведения')
        self.mode = mode
        self.rebuild()

    def advance(self, auto=False, previous=False):
        if not self.ids:
            return False
        if auto and self.mode == 'repeat_one':
            return True
        pos = self.order.index(self.index)
        step = -1 if previous else 1
        if 0 <= pos + step < len(self.order):
            self.index = self.order[pos + step]
            return True
        if self.mode == 'sequential':
            return previous
        if self.mode == 'shuffle' and not previous:
            last = self.index
            random.shuffle(self.order)
            if len(self.order) > 1 and self.order[0] == last:
                self.order[0], self.order[1] = self.order[1], self.order[0]
        self.index = self.order[-1 if previous else 0]
        return True

    def append(self, key):
        self.ids.append(key)
        self.order.append(len(self.ids)-1)
        if self.index < 0:
            self.index = 0

    def remove(self, index):
        if not 0 <= index < len(self.ids):
            raise ValueError('Трек отсутствует в очереди')
        current_removed = index == self.index
        self.ids.pop(index)
        self.order = [i-1 if i > index else i for i in self.order if i != index]
        if index < self.index:
            self.index -= 1
        elif current_removed:
            self.index = min(index, len(self.ids)-1)
        return current_removed

    def move(self, index, to):
        if not (0 <= index < len(self.ids) and 0 <= to < len(self.ids)):
            raise ValueError('Неверная позиция очереди')
        positions = list(range(len(self.ids)))
        positions.insert(to, positions.pop(index))
        self.ids = [self.ids[i] for i in positions]
        self.index = positions.index(self.index)
        self.order = [positions.index(i) for i in self.order]


class Mpv:
    def __init__(self, runtime, on_event):
        self.path = runtime / 'mpv.sock'
        self.on_event = on_event
        self.process = None
        self.sock = None
        self.lock = threading.RLock()
        self.closing = False

    def start(self):
        with self.lock:
            if self.sock and self.process and self.process.poll() is None:
                return
            self.path.unlink(missing_ok=True)
            args = ['mpv', '--no-config', '--idle=yes', '--no-video', '--audio-display=no',
                    '--terminal=no', '--input-terminal=no', '--pause=yes',
                    '--input-ipc-server=' + str(self.path)]
            self.process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for _ in range(100):
                try:
                    self.sock = socket.socket(socket.AF_UNIX)
                    self.sock.connect(str(self.path))
                    break
                except OSError:
                    self.sock.close()
                    self.sock = None
                    if self.process.poll() is not None:
                        raise RuntimeError('mpv завершился при запуске')
                    time.sleep(.02)
            if not self.sock:
                raise RuntimeError('Не удалось подключиться к mpv')
            self.closing = False
            threading.Thread(target=self.read, args=(self.sock,), daemon=True).start()
            for i, prop in enumerate(('time-pos', 'duration', 'pause', 'idle-active', 'volume')):
                self.command('observe_property', i+1, prop)

    def command(self, *args, request_id=0):
        with self.lock:
            if self.sock:
                self.sock.sendall((json.dumps({'command': list(args), 'request_id': request_id})+'\n').encode())

    def read(self, sock):
        try:
            with sock.makefile('rb') as stream:
                for line in stream:
                    self.on_event(json.loads(line))
        except (OSError, ValueError):
            pass
        finally:
            if not self.closing:
                self.on_event({'event': 'disconnected'})

    def load(self, path, position=0):
        self.start()
        self.command('loadfile', path, 'replace', -1, {'start': str(max(0, position))})
        self.command('set_property', 'pause', False)

    def equalizer(self, bands):
        filters = [f'equalizer=f={f}:t=o:w=1:g={v}' for f, v in zip((32,64,125,250,500,1000,2000,4000,8000,16000), bands) if v]
        self.command('set_property', 'af', [{'name': 'lavfi', 'params': {'graph': ','.join(filters)}}] if filters else [], request_id=1001)

    def close(self):
        self.closing = True
        try:
            self.command('quit')
        except OSError:
            pass
        if self.process:
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.terminate()
                self.process.wait(timeout=3)
        if self.sock:
            self.sock.close()
            self.sock = None
