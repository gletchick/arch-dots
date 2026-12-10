"""Real daemon + mpv + MPRIS lifecycle in disposable account storage."""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SERVICE = ROOT/'.config/hypr/scripts/quickshell/music/sync_player/service.py'


@unittest.skipUnless(shutil.which('mpv') and shutil.which('ffprobe') and os.environ.get('DBUS_SESSION_BUS_ADDRESS'), 'mpv/ffprobe and session D-Bus required')
class RuntimeTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='qs-music-runtime-')
        self.root = Path(self.temp.name)
        self.env = dict(os.environ, QS_MUSIC_DATA_DIR=str(self.root/'data'), QS_MUSIC_RUNTIME_DIR=str(self.root/'run'),
                        QS_MUSIC_MPRIS_NAME='org.mpris.MediaPlayer2.quickshell_test_'+str(os.getpid()), PYTHONDONTWRITEBYTECODE='1')
        self.player = 'quickshell_test_'+str(os.getpid())
        self.source = self.root/'Тестовый трек.wav'
        with wave.open(str(self.source), 'wb') as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(8000)
            audio.writeframes(b'\0\0'*8000*18)
        self.log = (self.root/'daemon.log').open('w+')
        self.process = None
        self.connection = None
        self.state = {}
        self.start_daemon()

    def start_daemon(self):
        self.process = subprocess.Popen([sys.executable, str(SERVICE), 'daemon'], env=self.env,
                                        stdin=subprocess.DEVNULL, stdout=self.log, stderr=self.log)
        for _ in range(100):
            try:
                self.connection = socket.socket(socket.AF_UNIX)
                self.connection.connect(str(self.root/'run/service.sock'))
                break
            except OSError:
                self.connection.close()
                if self.process.poll() is not None:
                    self.log.seek(0)
                    self.fail(self.log.read())
                time.sleep(.05)
        else:
            self.fail('daemon socket did not appear')
        connection = self.connection
        def read():
            try:
                with connection.makefile('rb') as stream:
                    for line in stream:
                        self.state = json.loads(line)
            except OSError:
                pass
        self.reader = threading.Thread(target=read, daemon=True)
        self.reader.start()
        self.wait_for(lambda s: 'tracks' in s)

    def stop_daemon(self):
        if self.connection:
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self.connection.close()
            self.reader.join(2)
            self.connection = None
        if self.process and self.process.poll() is None:
            self.process.terminate()
            self.process.wait(timeout=15)

    def tearDown(self):
        self.stop_daemon()
        self.log.close()
        self.temp.cleanup()

    def wait_for(self, predicate, timeout=15):
        until = time.monotonic()+timeout
        while time.monotonic() < until:
            if predicate(self.state):
                return self.state
            if self.process.poll() is not None:
                self.log.seek(0)
                self.fail('daemon exited: '+self.log.read())
            time.sleep(.05)
        self.log.seek(0)
        self.fail('state predicate timed out: '+json.dumps(self.state, ensure_ascii=False)+'\n'+self.log.read())

    def send(self, action, **params):
        self.connection.sendall((json.dumps(dict(action=action, **params))+'\n').encode())

    def ctl(self, *args):
        return subprocess.check_output(['playerctl', '--player='+self.player, *args], text=True, timeout=5).strip()

    def test_playback_history_mpris_and_restore(self):
        self.send('import', paths=[self.source.as_uri()])
        state = self.wait_for(lambda s: len(s.get('tracks', [])) == 1)
        track = state['tracks'][0]
        self.assertTrue(track['available'])
        self.assertTrue(Path(track['path']).is_relative_to(self.root/'data'))
        self.send('import', paths=[str(self.source)])
        self.send('playlist_create', name='Интеграционный тест')
        state = self.wait_for(lambda s: len(s.get('playlists', [])) == 1)
        playlist = state['playlists'][0]
        self.send('playlist_add', id=playlist['id'], track_id=track['id'])
        self.wait_for(lambda s: s['playlists'][0].get('track_ids') == [track['id']])
        self.send('volume', value=0)
        self.send('equalizer', bands=[2, 0, 0, 0, 0, 0, 0, 0, 0, 0])
        self.send('play', ids=[track['id']], index=0)
        self.wait_for(lambda s: s.get('status') == 'Playing' and s.get('position', 0) > .3)
        # Verify the actual filter graph, not just persisted slider values.
        with socket.socket(socket.AF_UNIX) as ipc:
            ipc.settimeout(3)
            ipc.connect(str(self.root/'run/mpv.sock'))
            ipc.sendall(b'{"command":["get_property","af"],"request_id":99}\n')
            with ipc.makefile('rb') as reply_stream:
                filters = json.loads(reply_stream.readline())
        self.assertEqual(filters['error'], 'success')
        self.assertEqual(filters['data'][0]['name'], 'lavfi')
        self.assertIn('equalizer=f=32:t=o:w=1:g=2', filters['data'][0]['params']['graph'])
        self.assertFalse(self.state['error'])
        self.assertEqual(self.ctl('status'), 'Playing')
        self.assertEqual(self.ctl('metadata', 'xesam:title'), 'Тестовый трек')
        self.ctl('pause')
        self.wait_for(lambda s: s.get('status') == 'Paused')
        self.ctl('position', '5')
        self.wait_for(lambda s: 4.9 <= s.get('position', 0) <= 5.2)
        self.assertEqual(self.state['history'], [], 'seek must not count as listening')
        self.ctl('play')
        self.wait_for(lambda s: s.get('status') == 'Playing')
        # A detached UI must not stop playback or its history tracker.
        self.connection.shutdown(socket.SHUT_RDWR)
        self.connection.close()
        self.connection = None
        self.reader.join(2)
        time.sleep(10.8)
        self.assertEqual(self.process.poll(), None)
        self.connection = socket.socket(socket.AF_UNIX)
        self.connection.connect(str(self.root/'run/service.sock'))
        self.connection.settimeout(4)
        with self.connection.makefile('rb') as stream:
            state = json.loads(stream.readline())
        self.assertTrue(state['history'], '10 actual seconds must be recorded with UI detached')
        self.assertGreaterEqual(state['history'][0]['listened_seconds'], 10)
        self.assertLess(state['history'][0]['listened_seconds'], 14, '5 second seek must not be credited')
        self.send('pause')
        time.sleep(.7)
        self.stop_daemon()
        self.state = {}
        self.start_daemon()
        self.assertEqual(self.state['status'], 'Paused')
        self.assertEqual(self.state['current']['id'], track['id'])
        self.assertGreater(self.state['position'], 14)
        self.assertEqual(len(self.state['tracks']), 1, 'duplicate bytes must not duplicate library')
        self.assertEqual(self.state['volume'], 0)
        self.assertEqual(self.state['equalizer'][0], 2)
        self.assertEqual(self.state['playlists'][0]['track_ids'], [track['id']])
        self.send('history_clear')
        self.wait_for(lambda s: not s['history'])
        self.send('track_delete', id=track['id'])
        self.wait_for(lambda s: not s['tracks'] and not s['queue'])
        self.assertTrue(self.source.exists(), 'import source belongs to user and must survive deletion')


if __name__ == '__main__':
    unittest.main(verbosity=2)
