"""Exercise owner setup in disposable Codex profiles only."""
import json
import subprocess
import sys

from test_cli import Sandbox


class HookSetup(Sandbox):
    def setUp(self):
        super().setUp()
        self.profile = self.base / 'test codex'
        self.env['CODEX_HOME'] = str(self.profile)
        self.path = self.profile / 'hooks.json'
        self.config = self.profile / 'config.toml'

    def setup_hooks(self, *args, fail=False):
        result = subprocess.run([sys.executable, '-P', '-m', 'kg.setup_hooks', *args],
                                cwd=self.root, env=self.env, text=True,
                                capture_output=True, timeout=5)
        self.assertEqual(bool(result.returncode), fail, result.stderr)
        return json.loads(result.stderr if fail else result.stdout)

    def test_owner_preview_lists_generated_hooks_without_creating_a_profile(self):
        generated = self.call('hooks-config')
        preview = self.setup_hooks()
        self.assertEqual(preview['changes'], generated['hooks'])
        self.assertFalse(self.profile.exists())
        self.env['CODEX_THREAD_ID'] = 'sandbox'
        self.assertIn('owner', self.setup_hooks('--apply', fail=True)['error'])
        self.assertFalse(self.profile.exists())

    def test_merge_preserves_private_commands_and_notify_and_is_reversible(self):
        self.profile.mkdir()
        command = {'type': 'command', 'command': 'custom-private-command'}
        existing = {'description': 'local', 'hooks': {'Stop': [{'hooks': [command]}]}}
        original = json.dumps(existing)
        self.path.write_text(original)
        toml = 'notify = ["custom-notify"]\n'
        self.config.write_text(toml)
        preview = self.setup_hooks()
        self.assertNotIn(command['command'], str(preview))
        self.assertEqual(self.path.read_text(), original)

        result = self.setup_hooks('--apply')
        self.assertTrue(result['applied'])
        backup = self.profile / result['backup']
        self.assertEqual(backup.read_text(), original)
        for path in self.path, backup:
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        installed = self.path.read_text()
        expected = self.call('hooks-config')['hooks']
        expected['Stop'].insert(0, {'hooks': [command]})
        self.assertEqual(json.loads(installed)['hooks'], expected)
        files = set(self.profile.iterdir())
        self.assertFalse(self.setup_hooks('--apply')['applied'])
        self.assertEqual(set(self.profile.iterdir()), files)
        self.assertTrue(self.setup_hooks('--remove')['changes'])
        self.assertEqual(self.path.read_text(), installed)
        self.setup_hooks('--remove', '--apply')
        self.assertEqual(json.loads(self.path.read_text()), existing)
        self.assertEqual(self.config.read_text(), toml)

    def test_invalid_config_and_competing_kg_groups_never_overwrite_files(self):
        self.profile.mkdir()
        generated = self.call('hooks-config')['hooks']['Stop']
        modified = [{'hooks': [{'type': 'command', 'command': 'python -m kg hook'}]}]
        for raw in ('{', '{"hooks": {}, "hooks": {}}', '{"hooks": null}',
                    '{"hooks": {"Stop": [true]}}',
                    json.dumps({'hooks': {'Stop': generated * 2}}),
                    json.dumps({'hooks': {'Stop': modified}})):
            self.path.write_text(raw)
            self.setup_hooks('--apply', fail=True)
            self.assertEqual(self.path.read_text(), raw)
        self.path.write_text('{}')
        self.config.write_text('[[hooks.Stop]]\n[[hooks.Stop.hooks]]\n'
                               'type="command"\ncommand="/usr/bin/kg hook"\n')
        self.setup_hooks('--apply', fail=True)
        self.assertEqual(self.path.read_text(), '{}')
        self.assertEqual(set(self.profile.iterdir()), {self.path, self.config})

    def test_clean_install_and_removal_leave_edited_handlers_alone(self):
        self.assertTrue(self.setup_hooks('--apply')['applied'])
        data = json.loads(self.path.read_text())
        self.assertEqual(data, self.call('hooks-config'))
        edited = data['hooks']['Stop']
        edited[0]['hooks'][0]['timeout'] = True
        self.path.write_text(json.dumps(data))
        self.setup_hooks('--remove', '--apply')
        self.assertEqual(json.loads(self.path.read_text())['hooks'], {'Stop': edited})

    def test_contended_install_and_linked_files_are_rejected(self):
        import fcntl
        import os

        self.profile.mkdir()
        fd = os.open(self.profile, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            self.setup_hooks('--apply', fail=True)
            self.assertFalse(self.path.exists())
        finally:
            os.close(fd)
        external = self.base / 'external'
        external.write_text('{}')
        for file in (self.path, self.config):
            file.symlink_to(external)
            self.setup_hooks('--apply', fail=True)
            self.assertTrue(file.is_symlink())
            file.unlink()
        self.assertEqual(external.read_text(), '{}')
