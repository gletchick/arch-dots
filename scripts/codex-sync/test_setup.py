#!/usr/bin/env python3
"""MCP setup integration tests with the installed CLI and isolated CODEX_HOME."""
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest import mock
import runpy

SCRIPT = Path(__file__).with_name('codex-setup')
MODULE = runpy.run_path(str(SCRIPT))
CODEX = shutil.which('codex')


@unittest.skipUnless(CODEX, 'requires Codex CLI')
class SetupTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='codex-setup-test-')
        self.root = Path(self.temp.name)
        self.home = self.root/'codex-home'
        self.home.mkdir()
        self.config = self.home/'config.toml'
        self.env = {**os.environ, 'CODEX_HOME': str(self.home), 'XDG_STATE_HOME': str(self.root/'state')}

    def tearDown(self):
        self.temp.cleanup()

    def setup(self, *args, expected=0, env=None, cwd=None):
        result = subprocess.run([sys.executable, str(SCRIPT), *args], env=env or self.env,
                                cwd=cwd, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, expected, result.stdout+result.stderr)
        return result.stdout

    def read(self):
        return tomllib.loads(self.config.read_text())

    def test_defaults_idempotent_preserve_config_and_no_credentials(self):
        original = '# User comment\nmodel = "custom-model"\n[features]\nweb_search_request = false\n[mcp_servers.personal]\nurl = "http://127.0.0.1:1/mcp"\nenabled = false\nrequired = true\n'
        self.config.write_text(original)
        before = self.read()
        self.setup()
        after = self.read()
        self.assertEqual(after['model'], before['model'])
        self.assertEqual(after['features'], before['features'])
        self.assertEqual(after['mcp_servers']['personal'], before['mcp_servers']['personal'])
        self.assertIn('# User comment', self.config.read_text())
        for name, arguments in MODULE['DEFAULTS']:
            record = after['mcp_servers'][name]
            self.assertEqual(record['url'], arguments[1])
            self.assertFalse(record.get('required', False))
            self.assertNotIn('oauth', record)
            self.assertNotIn('http_headers', record)
        self.assertNotIn('playwright', after['mcp_servers'])
        saved = self.config.read_bytes()
        self.setup()
        self.assertEqual(self.config.read_bytes(), saved)
        self.assertFalse((self.home/'auth.json').exists())

    def test_custom_existing_servers_and_aliases_preserved(self):
        self.config.write_text('[mcp_servers.context7]\nurl = "https://custom.example/mcp"\nenabled = false\nstartup_timeout_sec = 2\n[mcp_servers.docs_custom]\nurl = "https://developers.openai.com/mcp"\nenabled = false\n')
        original = self.config.read_bytes()
        self.setup()
        self.assertEqual(original, self.config.read_bytes())
        self.assertNotIn('openaiDeveloperDocs', self.read()['mcp_servers'])

    def test_optional_playwright_and_dependencies(self):
        bin_dir = self.root/'bin'
        bin_dir.mkdir()
        for name, answer in [('node', 'v20.0.0'), ('npx', '10.0.0')]:
            executable = bin_dir/name
            executable.write_text(f'#!/bin/sh\ntest "$1" = --version || exit 55\necho {answer}\n')
            executable.chmod(0o755)
        env = {**self.env, 'PATH': str(bin_dir)+':'+os.environ['PATH']}
        self.setup('--with-playwright', env=env)
        entry = self.read()['mcp_servers']['playwright']
        self.assertEqual(entry['command'], 'npx')
        self.assertEqual(entry['args'], ['-y', '@playwright/mcp@latest'])
        self.assertFalse(entry.get('required', False))
        original = self.config.read_bytes()
        self.setup('--with-playwright', env=env)
        self.assertEqual(original, self.config.read_bytes())

    def test_missing_node_keeps_defaults_and_old_node_is_rejected(self):
        bin_dir = self.root/'bin'
        bin_dir.mkdir()
        (bin_dir/'codex').symlink_to(CODEX)
        env = {**self.env, 'PATH': str(bin_dir)}
        self.setup('--with-playwright', env=env, expected=1)
        self.assertNotIn('playwright', self.read()['mcp_servers'])
        self.assertEqual(set(self.read()['mcp_servers']), {name for name, _ in MODULE['DEFAULTS']})
        for name, version in [('node', 'v18.0.0'), ('npx', '9.0.0')]:
            p = bin_dir/name
            p.write_text(f'#!/bin/sh\necho {version}\n')
            p.chmod(0o755)
        self.assertIn('Node.js 20+', self.setup('--with-playwright', env=env, expected=1))
        self.assertNotIn('playwright', self.read()['mcp_servers'])

    def test_missing_codex_invalid_config_and_lock_fail_closed(self):
        self.setup(env={**self.env, 'PATH': str(self.root/'absent')}, expected=1)
        self.assertFalse(self.config.exists())
        self.config.write_text('broken = [\n')
        before = self.config.read_bytes()
        self.setup(expected=1)
        self.assertEqual(before, self.config.read_bytes())
        directory = self.root/'state/codex-setup'
        directory.mkdir(parents=True, exist_ok=True)
        with (directory/'setup.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertIn('уже работает', self.setup(expected=1))

    def test_global_registration_from_project_directory(self):
        project = self.root/'project'
        (project/'.codex').mkdir(parents=True)
        (project/'.codex/config.toml').write_text('[mcp_servers.context7]\nurl = "https://project.example/mcp"\n')
        subprocess.run(['git', 'init', '-q', str(project)], check=True)
        self.config.write_text(f'[projects.{json.dumps(str(project))}]\ntrust_level = "trusted"\n')
        self.setup(cwd=project)
        self.assertEqual(self.read()['mcp_servers']['context7']['url'], MODULE['DEFAULTS'][0][1][1])


class FailureTest(unittest.TestCase):
    def test_list_failure_never_adds(self):
        registered = MODULE['configure'].__globals__
        calls = []
        def fail_list(argv, cwd, env):
            calls.append(argv)
            if argv[1:] == ['--version']:
                return 'codex-cli test'
            raise MODULE['SetupError']('unavailable')
        with mock.patch.dict(registered, {'invoke': fail_list}):
            with self.assertRaises(MODULE['SetupError']):
                MODULE['configure']('codex', '/', {'CODEX_HOME': '/unused'}, False)
        self.assertFalse(any('add' in call for call in calls))

    def test_add_timeout_after_saved_registration_is_rechecked(self):
        globals_ = MODULE['configure'].__globals__
        saved = []
        def invoke(argv, cwd, env):
            if argv[1:] == ['--version']:
                return 'codex-cli test'
            if argv[1:4] == ['mcp', 'list', '--json']:
                return json.dumps(saved)
            if argv[1:3] == ['mcp', 'add']:
                saved.append({'name': argv[3], 'transport': {'type': 'streamable_http', 'url': argv[5]}})
                raise MODULE['SetupError']('timeout after writing config')
            raise AssertionError(argv)
        with mock.patch.dict(globals_, {'invoke': invoke}):
            self.assertEqual(MODULE['configure']('codex', '/', {'CODEX_HOME': '/unused'}, False), 0)
        self.assertEqual(len(saved), 2)


if __name__ == '__main__':
    unittest.main()
