#!/usr/bin/env python3
"""Isolated integration tests. Real rsync, local SSH transport stub, no real history/VPS."""
import fcntl
import json
import os
from pathlib import Path
import runpy
import selectors
import signal
import time
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
import uuid

SCRIPT = Path(__file__).with_name('codex-sync')
MODULE = runpy.run_path(str(SCRIPT))


def fixture(tid, message='isolated codex-sync test'):
    turn_id = str(uuid.uuid5(uuid.UUID(tid), 'test-turn'))
    rows = [
        {'timestamp': '2026-12-08T10:00:00Z', 'type': 'session_meta', 'payload': {
            'id': tid, 'timestamp': '2026-12-08T10:00:00Z', 'cwd': '/other-machine/project',
            'originator': 'codex_cli_rs', 'cli_version': '0.166.0', 'source': 'cli',
            'model_provider': 'openai', 'history_mode': 'paginated'}},
        {'timestamp': '2026-12-08T10:00:00Z', 'type': 'event_msg', 'payload': {
            'type': 'task_started', 'turn_id': turn_id, 'root_turn_id': turn_id,
            'started_at': 1796724000, 'model_context_window': 258400, 'collaboration_mode_kind': 'default'}},
        {'timestamp': '2026-12-08T10:00:01Z', 'type': 'event_msg', 'payload': {
            'type': 'user_message', 'message': message, 'images': [], 'local_images': [], 'text_elements': []}},
        {'timestamp': '2026-12-08T10:00:01Z', 'type': 'response_item', 'payload': {
            'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': message}]}},
        {'timestamp': '2026-12-08T10:00:02Z', 'type': 'response_item', 'payload': {
            'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': 'Test reply'}]}},
        {'timestamp': '2026-12-08T10:00:03Z', 'type': 'event_msg', 'payload': {
            'type': 'agent_message', 'message': 'Test reply'}},
        {'timestamp': '2026-12-08T10:00:04Z', 'type': 'event_msg', 'payload': {
            'type': 'task_complete', 'turn_id': turn_id, 'root_turn_id': turn_id,
            'last_agent_message': 'Test reply', 'started_at': 1796724000,
            'completed_at': 1796724004, 'duration_ms': 4000}},
    ]
    # Paginated Codex persists UI items as item_completed events.
    for item in [
        {'type': 'UserMessage', 'id': 'test-user', 'client_id': None,
         'content': [{'type': 'text', 'text': message, 'text_elements': []}]},
        {'type': 'AgentMessage', 'id': 'test-agent',
         'content': [{'type': 'Text', 'text': 'Test reply'}], 'phase': 'final_answer'},
    ]:
        rows.insert(-1, {'timestamp': '2026-12-08T10:00:03Z', 'type': 'event_msg', 'payload': {
            'type': 'item_completed', 'thread_id': tid, 'turn_id': turn_id, 'item': item,
            'started_at_ms': 1796724001000, 'completed_at_ms': 1796724003000}})
    return ''.join(json.dumps({**r, 'ordinal': i}) + '\n' for i, r in enumerate(rows)).encode()


def extension(text):
    return (json.dumps({'ordinal': 9, 'timestamp': '2026-12-08T10:00:02Z', 'type': 'event_msg',
                        'payload': {'type': 'agent_message', 'message': text}}) + '\n').encode()


def check_native_resume(home, tid):
    """Resume the imported paginated thread without submitting a model turn."""
    with tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(['codex', 'app-server', '--stdio'], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=err, start_new_session=True,
                                env={**os.environ, 'CODEX_HOME': str(home)})
        selector = selectors.DefaultSelector()
        selector.register(proc.stdout, selectors.EVENT_READ)
        buffer = b''
        def call(request_id, method, params):
            nonlocal buffer
            proc.stdin.write((json.dumps({'id': request_id, 'method': method, 'params': params}) + '\n').encode())
            proc.stdin.flush()
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                while b'\n' in buffer:
                    line, buffer = buffer.split(b'\n', 1)
                    obj = json.loads(line)
                    if obj.get('id') == request_id:
                        if 'error' in obj:
                            raise AssertionError(obj['error'])
                        return obj['result']
                if selector.select(1):
                    chunk = os.read(proc.stdout.fileno(), 65536)
                    if not chunk:
                        raise AssertionError('app-server closed stdout')
                    buffer += chunk
            raise AssertionError('app-server timeout')
        try:
            call(1, 'initialize', {'clientInfo': {'name': 'codex-sync-test', 'version': '1'}})
            proc.stdin.write(b'{"method":"initialized"}\n')
            proc.stdin.flush()
            call(2, 'thread/resume', {'threadId': tid, 'cwd': str(home), 'excludeTurns': True})
            turns = call(3, 'thread/turns/list', {'threadId': tid})
            items = call(4, 'thread/items/list', {'threadId': tid})
            assert turns['data'], 'Imported turn not reconstructed'
            assert 'Test reply' in json.dumps(items), items
            assert 'isolated codex-sync test' in json.dumps(items), items
        finally:
            selector.close()
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            proc.stdin.close()
            proc.stdout.close()


class SyncTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='codex-sync-test-')
        self.root = Path(self.tmp.name)
        self.a, self.b, self.vps = [self.root / x for x in ('a', 'b', 'vps')]
        for p in (self.a, self.b, self.vps):
            p.mkdir()
        self.bin = self.root/'bin'
        self.bin.mkdir()
        # rsync invokes ssh with options followed by host and remote command.
        ssh = self.bin/'ssh'
        ssh.write_text('''#!/usr/bin/env python3
import os,subprocess,sys
args=sys.argv[1:]
while args and args[0].startswith('-'):
    option=args.pop(0)
    if option in ('-p','-o','-l'): args.pop(0)
args.pop(0)
sys.exit(subprocess.call(' '.join(args), shell=True, cwd=os.environ['TEST_VPS']))
''')
        ssh.chmod(0o755)
        self.ssh_transport = ssh.read_text()
        self.tid = str(uuid.uuid4())
        self.rel = Path('sessions/2026/12/08')/f'rollout-2026-12-08T10-00-00-{self.tid}.jsonl'
        self.put(self.a, fixture(self.tid))

    def tearDown(self):
        self.tmp.cleanup()

    def put(self, home, data, rel=None):
        path = home / (rel or self.rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def env(self, home):
        return {**os.environ, 'HOME': str(home/'user'), 'CODEX_HOME': str(home), 'XDG_STATE_HOME': str(home/'state'),
                'CODEX_SYNC_CONFIG': str(self.root/'absent.json'), 'TEST_VPS': str(self.vps),
                'PATH': str(self.bin)+':'+os.environ['PATH']}

    def sync(self, home, *args, expected=0):
        result = subprocess.run(['python3', str(SCRIPT), *args], env=self.env(home),
                                capture_output=True, text=True, timeout=90)
        self.assertEqual(result.returncode, expected, result.stdout+result.stderr)
        return result.stdout

    def test_roundtrip_archive_index_and_idempotence(self):
        archived_id = str(uuid.uuid4())
        archived_rel = Path('archived_sessions')/f'rollout-2026-12-08T09-00-00-{archived_id}.jsonl'
        self.put(self.a, fixture(archived_id), archived_rel)
        self.put(self.a, b'SECRET', Path('auth.json'))
        self.put(self.a, b'LOCAL DB', Path('state_5.sqlite'))
        self.sync(self.a, 'push')
        self.assertEqual(sum(p.is_file() for p in self.vps.rglob('*.jsonl')), 2)
        self.assertFalse(any(p.name in ('auth.json','state_5.sqlite') for p in self.vps.rglob('*')))
        self.sync(self.b, 'pull')
        self.assertEqual((self.b/self.rel).read_bytes(), fixture(self.tid))
        self.assertEqual((self.b/archived_rel).read_bytes(), fixture(archived_id))
        db = sqlite3.connect(f'file:{self.b}/state_5.sqlite?mode=ro', uri=True)
        self.assertEqual(db.execute('select archived from threads where id=?', (self.tid,)).fetchone(), (0,))
        self.assertEqual(db.execute('select archived from threads where id=?', (archived_id,)).fetchone(), (1,))
        db.close()
        self.sync(self.b)
        self.assertEqual(sum(p.is_file() for p in self.vps.rglob('*.jsonl')), 2)
        self.assertEqual((self.vps/'.local/share/codex-sync').stat().st_mode & 0o777, 0o700)
        self.assertIn('Сервер доступен', self.sync(self.b, 'status'))
        check_native_resume(self.b, self.tid)

    def test_longer_conflict_deletion_active(self):
        original = fixture(self.tid)
        longer = original + extension('longer')
        self.put(self.a, longer)
        self.sync(self.a, 'push')
        self.put(self.b, original)
        self.sync(self.b, 'pull')
        self.assertEqual((self.b/self.rel).read_bytes(), longer)
        # An older peer can never truncate the complete copy.
        self.put(self.a, original)
        self.sync(self.a, 'push')
        self.sync(self.b, 'pull')
        self.assertEqual((self.b/self.rel).read_bytes(), longer)
        divergent = original + extension('divergent')
        self.put(self.a, divergent)
        self.sync(self.a, 'push')
        output = self.sync(self.b, 'pull', expected=2)
        self.assertIn('КОНФЛИКТ', output)
        self.assertEqual((self.b/self.rel).read_bytes(), longer)
        copies = list((self.b/'state/codex-sync/conflicts'/self.tid).glob('*.jsonl'))
        self.assertIn(divergent, [p.read_bytes() for p in copies])
        (self.b/self.rel).unlink()
        self.sync(self.b, 'pull', expected=2)
        self.assertTrue((self.b/self.rel).exists())
        # A writer lock excludes both upload and replacement.
        lockdir = self.a/'thread-writer-locks'
        with (lockdir/f'{self.tid}.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            before = (self.a/self.rel).read_bytes()
            self.assertIn('Активный', self.sync(self.a, 'push'))
            self.sync(self.a, 'pull')
            self.assertEqual((self.a/self.rel).read_bytes(), before)

    def test_lock_offline_incomplete(self):
        state = self.a/'state/codex-sync'
        state.mkdir(parents=True)
        with (state/'sync.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertIn('уже выполняется', self.sync(self.a, expected=1))
        self.put(self.a, fixture(self.tid)[:-1])
        self.assertIn('incomplete', self.sync(self.a, 'push'))
        self.assertEqual(sum(p.is_file() for p in self.vps.rglob('*.jsonl')), 0)
        (self.bin/'ssh').write_text('#!/bin/sh\nexit 255\n')
        self.sync(self.a, 'push', expected=1)
        self.assertTrue((self.a/self.rel).exists())


class SharedSyncTest(unittest.TestCase):
    setUp = SyncTest.setUp
    tearDown = SyncTest.tearDown
    env = SyncTest.env
    sync = SyncTest.sync
    put = SyncTest.put
    # Shared-only cases use fresh homes without history or model calls.
    def setUp(self):
        SyncTest.setUp(self)
        (self.a/self.rel).unlink()

    def write_shared(self, home, key, content):
        if key.startswith('skills/'):
            path = home/'user/.agents'/key
        else:
            path = home/key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def test_shared_roundtrip_changes_and_modes(self):
        self.write_shared(self.a, 'AGENTS.md', b'Global instructions v1')
        self.write_shared(self.a, 'agents/reviewer.toml', b'description = "Review code"\n')
        self.write_shared(self.a, 'skills/example/SKILL.md', b'# Example skill\n')
        script = self.write_shared(self.a, 'skills/example/scripts/run.sh', b'#!/bin/sh\necho example\n')
        script.chmod(0o700)
        self.sync(self.a, 'push')
        self.sync(self.b, 'pull')
        self.assertEqual((self.b/'AGENTS.md').read_bytes(), b'Global instructions v1')
        self.assertEqual((self.b/'agents/reviewer.toml').read_bytes(), b'description = "Review code"\n')
        self.assertTrue((self.b/'user/.agents/skills/example/scripts/run.sh').stat().st_mode & 0o100)
        before = len(list((self.vps/'.local/share/codex-sync/objects/shared').glob('*.json')))
        self.sync(self.a)
        self.assertEqual(len(list((self.vps/'.local/share/codex-sync/objects/shared').glob('*.json'))), before)
        self.write_shared(self.a, 'AGENTS.md', b'Global instructions v2')
        self.sync(self.a, 'push')
        # Push does not install remote-only changes, and never overwrites them.
        self.sync(self.b, 'push')
        self.assertEqual((self.b/'AGENTS.md').read_bytes(), b'Global instructions v1')
        self.sync(self.b, 'pull')
        self.assertEqual((self.b/'AGENTS.md').read_bytes(), b'Global instructions v2')
        # Reverting to earlier content is a new revision, not a stale version.
        self.write_shared(self.a, 'AGENTS.md', b'Global instructions v1')
        self.sync(self.a, 'push')
        self.sync(self.b, 'pull')
        self.assertEqual((self.b/'AGENTS.md').read_bytes(), b'Global instructions v1')

    def test_concurrent_edits_and_explicit_resolution(self):
        for key in ('AGENTS.md', 'agents/reviewer.toml', 'skills/example/SKILL.md'):
            self.write_shared(self.a, key, b'base')
        self.sync(self.a, 'push')
        self.sync(self.b, 'pull')
        for key in ('AGENTS.md', 'agents/reviewer.toml', 'skills/example/SKILL.md'):
            self.write_shared(self.a, key, b'branch A')
            self.write_shared(self.b, key, b'branch B')
        self.sync(self.a, 'push')
        self.sync(self.b, 'push', expected=2)
        self.sync(self.a, 'pull', expected=2)
        self.assertEqual((self.a/'AGENTS.md').read_bytes(), b'branch A')
        self.assertEqual((self.b/'AGENTS.md').read_bytes(), b'branch B')
        copies = list((self.b/'state/codex-sync').rglob('*.version'))
        self.assertIn(b'branch A', [p.read_bytes() for p in copies])
        self.assertIn(b'branch B', [p.read_bytes() for p in copies])
        for key in ('AGENTS.md', 'agents/reviewer.toml', 'skills/example/SKILL.md'):
            self.write_shared(self.a, key, b'merged A+B')
        self.sync(self.a, 'push')
        self.sync(self.b, 'pull')
        self.assertEqual((self.b/'AGENTS.md').read_bytes(), b'merged A+B')
        self.sync(self.b, 'push')

    def test_pull_preserves_unpublished_edits_and_failed_push_baseline(self):
        self.write_shared(self.a, 'AGENTS.md', b'base')
        self.sync(self.a, 'push')
        self.sync(self.b, 'pull')
        self.write_shared(self.b, 'AGENTS.md', b'unpublished B')
        self.sync(self.b, 'pull')
        self.assertEqual((self.b/'AGENTS.md').read_bytes(), b'unpublished B')
        self.write_shared(self.a, 'AGENTS.md', b'changed A')
        self.sync(self.a, 'push')
        self.sync(self.b, 'pull', expected=2)
        # Changes by A cannot acknowledge the unpublished branch B.
        self.write_shared(self.a, 'AGENTS.md', b'changed A again')
        self.sync(self.a, 'push')
        self.sync(self.b, 'pull', expected=2)
        self.assertEqual((self.b/'AGENTS.md').read_bytes(), b'unpublished B')
        states = list((self.b/'state/codex-sync').rglob('shared-state.json'))
        before = states[0].read_bytes()
        # Allow connection/download, fail uploads only (simulate transport failure).
        wrapper = self.bin/'rsync'
        wrapper.write_text('#!/usr/bin/env python3\nimport os,sys\nif sys.argv[-1].startswith("v-ssh-ext:"): sys.exit(12)\nos.execv("/usr/bin/rsync", ["rsync"]+sys.argv[1:])\n')
        wrapper.chmod(0o755)
        self.assertIn('Инструкции/навыки/агенты:', self.sync(self.b, 'push', expected=1))
        self.assertEqual(states[0].read_bytes(), before)

    def test_secrets_links_and_independent_local_deletions(self):
        self.write_shared(self.a, 'AGENTS.md', b'portable instructions')
        self.write_shared(self.a, 'config.toml', b'api_key = "not-synced"')
        self.write_shared(self.a, 'auth.json', b'not-synced')
        for key, data in [
            ('skills/example/.env', b'SECRET=value'),
            ('skills/example/credentials.json', b'credentials'),
            ('skills/example/private.pem', b'private material'),
            ('agents/reviewer-private.toml', b'api_key = "literal-secret-value"'),
            ('skills/example/script.py', b'token = "sk-abcdefghijklmnopqrstuvwxyz123"'),
        ]:
            self.write_shared(self.a, key, data)
        target = self.write_shared(self.a, 'outside.txt', b'outside secret')
        link = self.a/'user/.agents/skills/example/link.md'
        link.symlink_to(target)
        self.sync(self.a, 'push', expected=2)
        self.sync(self.b, 'pull')
        self.assertEqual((self.b/'AGENTS.md').read_bytes(), b'portable instructions')
        self.assertFalse((self.b/'config.toml').exists())
        self.assertFalse((self.b/'auth.json').exists())
        self.assertFalse((self.b/'agents/reviewer-private.toml').exists())
        self.assertFalse((self.b/'user/.agents/skills/example/link.md').exists())
        (self.b/'AGENTS.md').unlink()
        self.sync(self.b, 'push')
        self.sync(self.b, 'pull')
        self.assertEqual((self.b/'AGENTS.md').read_bytes(), b'portable instructions')

    def test_endpoint_cache_isolation(self):
        self.write_shared(self.a, 'AGENTS.md', b'first endpoint')
        self.sync(self.a, 'push')
        (self.a/'AGENTS.md').unlink()
        env = self.env(self.a)
        env['CODEX_SYNC_REMOTE_DIR'] = '.local/share/other-codex-sync'
        result = subprocess.run(['python3', str(SCRIPT), 'pull'], env=env,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        self.assertFalse((self.a/'AGENTS.md').exists())

    def test_installer_online_offline_and_updates(self):
        self.write_shared(self.a, 'AGENTS.md', b'server instructions')
        self.sync(self.a, 'push')
        installer = SCRIPT.parent.parent/'install_codex_sync.sh'
        def install(home):
            env = self.env(home)
            env['XDG_CONFIG_HOME'] = str(home/'user/.config')
            env['ZDOTDIR'] = str(home/'user')
            result = subprocess.run(['bash', str(installer)], env=env, capture_output=True, text=True, timeout=90)
            self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        install(self.b)
        self.assertEqual((self.b/'AGENTS.md').read_bytes(), b'server instructions')
        self.write_shared(self.b, 'AGENTS.md', b'custom local instructions')
        (self.bin/'ssh').write_text('#!/bin/sh\nexit 255\n')
        (self.b/'user/.local/bin/codex-sync').unlink()
        install(self.b)
        self.assertEqual((self.b/'AGENTS.md').read_bytes(), b'custom local instructions')
        self.assertTrue((self.b/'user/.local/bin/codex-sync').exists())
        c = self.root/'c'
        c.mkdir()
        install(c)
        self.assertEqual((c/'AGENTS.md').read_bytes(), MODULE['INITIAL_INSTRUCTIONS'])
        self.assertTrue((c/'user/.agents/skills').is_dir())
        # Recovery from offline initialization replaces only the untouched template.
        (self.bin/'ssh').write_text(self.ssh_transport)
        self.sync(c, 'pull')
        self.assertEqual((c/'AGENTS.md').read_bytes(), b'server instructions')
        d = self.root/'d'
        d.mkdir()
        self.write_shared(d, 'AGENTS.md', b'existing user instructions')
        install(d)
        self.assertEqual((d/'AGENTS.md').read_bytes(), b'existing user instructions')
        self.assertTrue(list((d/'state/codex-sync').rglob('*.version')))



if __name__ == '__main__':
    unittest.main()
