#!/usr/bin/env python3
"""Real bubblewrap isolation tests; fake Hermes avoids external inference/credentials."""
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest import mock

ROOT = Path(__file__).parent
SCRIPT = ROOT/'hermes-delegate'


@unittest.skipUnless(shutil.which('bwrap'), 'requires bubblewrap')
class DelegateTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='hermes-delegate-test-')
        self.root = Path(self.temp.name)
        self.project = self.root/'project'
        self.project.mkdir()
        self.runtime = self.root/'runtime'
        self.runtime.mkdir()
        (self.runtime/'config.yaml').write_text('model:\n  provider: custom\n  default: test-model\n  base_url: https://agentrouter.example/v1\n  api_key: ${TEST_ROUTER_KEY}\n')
        (self.runtime/'.env').write_text('TEST_ROUTER_KEY=test-only-credential\nUNRELATED_SECRET=not-forwarded\n')
        self.bin = self.root/'bin'
        self.bin.mkdir()
        self.hermes = self.bin/'hermes'
        self.env = {**os.environ, 'PATH': str(self.bin)+':'+os.environ['PATH'],
                    'HERMES_HOME': str(self.runtime), 'HERMES_DELEGATE_RUNTIME_ROOT': str(self.runtime),
                    'UNRELATED_SECRET': 'not-forwarded'}
        self.program('import sys\nprint("4")\n')

    def tearDown(self):
        self.temp.cleanup()

    def program(self, body):
        self.hermes.write_text('#!/usr/bin/python3\n'+body)
        self.hermes.chmod(0o755)

    def invoke(self, *args, data=None, expected=0, env=None):
        result = subprocess.run([sys.executable, str(SCRIPT), *args], input=data, text=True,
                                capture_output=True, env=env or self.env, cwd=self.project, timeout=15)
        self.assertEqual(result.returncode, expected, result.stdout+result.stderr)
        return result

    def test_analysis_stdin_cwd_and_files_are_read_only(self):
        (self.project/'sample.txt').write_text('safe context')
        (self.project/'.env').write_text('PRIVATE_VALUE=host-only')
        before = {p.name: p.read_bytes() for p in self.project.iterdir()}
        self.program('''import os,sys,pathlib,yaml
prompt=sys.stdin.read()
assert 'safe task $(no-shell)' in prompt
assert 'safe context' in prompt
assert 'Original project working directory:' in prompt
assert os.getcwd() == '/workspace'
assert pathlib.Path('sample.txt').read_text() == 'safe context'
assert not pathlib.Path('.env').exists()
assert not os.environ.get('UNRELATED_SECRET')
assert not os.environ.get('CODEX_HOME')
config=yaml.safe_load((pathlib.Path(os.environ['HERMES_HOME'])/'config.yaml').read_text())
assert config['platform_toolsets']['cli'] == []
assert config['agent']['disabled_toolsets'] == ['all']
assert config['agent']['api_max_retries'] == 1
assert config['agent']['auto_recovery_cycles'] == 0
for target in ('sample.txt', 'new.txt'):
    try: pathlib.Path(target).write_text('unsafe')
    except OSError: pass
    else: raise AssertionError('project writable')
assert not pathlib.Path.home().joinpath('.ssh').exists()
print('4')
''')
        result = self.invoke('--file', 'sample.txt', data='safe task $(no-shell)')
        self.assertEqual(result.stdout.strip(), '4')
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.project.iterdir()})

    def test_exit_code_timeout_and_recursive_guard(self):
        self.program('import sys\nsys.exit(17)\n')
        self.invoke('safe task', expected=17)
        self.program('import time\ntime.sleep(10)\n')
        self.invoke('--timeout', '0.2', 'safe task', expected=124)
        self.invoke('safe task', env={**self.env, 'HERMES_DELEGATE_ACTIVE': '1'}, expected=125)
        self.invoke('--timeout', 'nan', 'safe task', expected=125)

    def test_secrets_filtered_and_output_redacted(self):
        (self.project/'secret.txt').write_text('safe content')
        (self.project/'source.txt').write_text('API_KEY="sensitive-value"')
        self.invoke('--file', 'source.txt', 'safe task', expected=125)
        self.invoke('--file', 'secret.txt', 'safe task', expected=125)
        self.invoke('API_KEY="sensitive-value"', expected=125)
        self.program('import os\nprint(os.environ["HERMES_DELEGATE_PROVIDER_KEY"])\n')
        self.assertEqual(self.invoke('safe task').stdout.strip(), '[REDACTED]')
        self.assertIn('TEST_ROUTER_KEY', (self.runtime/'.env').read_text())

    def test_no_secret_files_or_symlinks_in_context(self):
        outside = self.root/'outside.txt'
        outside.write_text('private')
        (self.project/'link.txt').symlink_to(outside)
        self.invoke('--file', 'link.txt', 'safe task', expected=125)
        self.invoke('--file', '../outside.txt', 'safe task', expected=125)
        self.invoke('safe task', env={**self.env, 'PATH': '/nonexistent'}, expected=127)


class AgentSetupTest(unittest.TestCase):
    def test_global_patch_roles_instructions_preserve_user_data(self):
        module = runpy.run_path(str(ROOT/'agent_setup.py'))
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            original = '# User comment\nmodel = "parent-model"\n[agents]\nmax_threads = 8\n[features.multi_agent_v2]\nmax_concurrent_threads_per_session = 9\n[mcp_servers.user]\nurl = "http://localhost:1"\n'
            (home/'config.toml').write_text(original)
            (home/'AGENTS.md').write_text('# User rules\nKeep this exactly.\n')
            (home/'agents').mkdir()
            (home/'agents/reviewer.toml').write_text('name="reviewer"\ndescription="custom"\ndeveloper_instructions="custom"\n')
            catalog = {'models': [{'slug': 'gpt-6-luna', 'visibility': 'list', 'supported_reasoning_levels': [{'effort': 'low'}]}]}
            fake = subprocess.CompletedProcess([], 0, json.dumps(catalog), '')
            with mock.patch('subprocess.run', return_value=fake):
                module['configure_agents']('codex', home, ROOT, '/', {})
                saved = (home/'config.toml').read_bytes()
                instructions = (home/'AGENTS.md').read_bytes()
                module['configure_agents']('codex', home, ROOT, '/', {})
            result = tomllib.loads((home/'config.toml').read_text())
            self.assertEqual(result['model'], 'parent-model')
            self.assertEqual(result['agents']['max_concurrent_threads_per_session'], 3)
            self.assertEqual(result['features']['multi_agent_v2']['max_concurrent_threads_per_session'], 4)
            self.assertNotIn('max_threads', result['agents'])
            self.assertEqual(result['agents']['default_subagent_model'], 'gpt-6-luna')
            self.assertIn('# User comment', (home/'config.toml').read_text())
            self.assertIn(b'Keep this exactly.', instructions)
            self.assertEqual(saved, (home/'config.toml').read_bytes())
            self.assertEqual(instructions, (home/'AGENTS.md').read_bytes())
            self.assertIn('custom', (home/'agents/reviewer.toml').read_text())
            self.assertEqual(len(list((home/'agents').glob('*.toml'))), 4)

    def test_missing_model_fails_before_changes(self):
        module = runpy.run_path(str(ROOT/'agent_setup.py'))
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            fake = subprocess.CompletedProcess([], 0, '{"models":[]}', '')
            with mock.patch('subprocess.run', return_value=fake):
                with self.assertRaises(ValueError):
                    module['configure_agents']('codex', home, ROOT, '/', {})
            self.assertEqual(list(home.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
