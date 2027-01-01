"""Offline release regression tests. All releases and credentials are synthetic."""
import ast
import io
import json
import os
from pathlib import Path
import shlex
import signal
import subprocess
import tempfile
import unittest
import zipfile
from unittest.mock import patch, Mock

from buzz_server import bootstrap, release
from fixture_release import SignedRelease, VERIFIER, digest
from buzz_server.errors import Error
from buzz_server.storage import Store, atomic, read_json, write_json
import test_cli


class ConfigurationTests(test_cli.CliTests):
    def test_goose_command_reconfigure_keeps_identity_and_private_state(self):
        identity = self.create()['identity']
        state = self.root / 'agents/agent/home/.config/opaque-goose-settings'
        atomic(state, b'synthetic-private-settings')
        self.c['harness']['command'] = '/usr/bin/false'
        self.write_config(self.c)
        result = self.call('configure', 'agent', '--config', str(self.config_path))
        self.assertEqual(result['identity'], identity)
        self.assertEqual(result['configuration']['harness'], 'goose')
        self.assertEqual(result['configuration']['provider'], 'goose-managed')
        self.assertIsNone(result['configuration']['model'])
        self.assertEqual(state.read_bytes(), b'synthetic-private-settings')


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='buzz-release-')
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.prefix = self.base / 'install'
        self.state = self.base / 'state'
        self.units = self.base / 'units'
        self.source = Path(__file__).resolve().parents[1]
        self.a = self.base / 'a.pyz'
        self.b = self.base / 'b.pyz'
        release.build(self.source, self.a, '1.0.0')
        release.build(self.source, self.b, '1.2.0')
        self.signed = SignedRelease(self.b.read_bytes(), '1.2.0')
        self.enterContext(patch.object(bootstrap, 'COSIGN_SIZE', len(VERIFIER)))
        self.enterContext(patch.object(bootstrap, 'COSIGN_SHA256', digest(VERIFIER)))

    def install(self, artifact=None):
        return release.install(artifact or self.a, self.prefix, self.state, self.units)

    def test_uninstall_preserves_installation_until_old_management_unit_removed(self):
        self.install()
        self.units.mkdir(exist_ok=True)
        unit = self.units / 'buzz-remote-agents.service'
        unit.write_bytes(b'fixture')
        with self.assertRaises(Error) as failure:
            release.uninstall(self.prefix)
        self.assertEqual(failure.exception.code, 'desktop_installed')
        self.assertEqual(unit.read_bytes(), b'fixture')
        self.assertTrue((self.prefix / 'active').exists())
        unit.unlink()
        release.uninstall(self.prefix)

    def test_default_user_command_lifecycle_and_collision(self):
        home = self.base / 'home'
        home.mkdir(mode=0o700)
        prefix = home / '.local/buzz-server-cli'
        command = home / '.local/bin/buzz-server'
        env = dict(os.environ, HOME=str(home), PATH=str(home / '.local/bin') + ':/usr/bin:/bin')
        with patch.dict(os.environ, {'HOME': str(home)}):
            absent = subprocess.run(['/bin/sh', '-c', 'command -v buzz-server'], env=env, capture_output=True)
            self.assertNotEqual(absent.returncode, 0)
            release.install(self.a, prefix, self.state, self.units)
            self.assertEqual(os.readlink(command), str(prefix / 'bin/buzz-server'))
            self.assertEqual((prefix / 'bin/buzz-server').stat().st_mode & 0o777, 0o700)
            self.assertEqual((prefix / 'active/app.pyz').stat().st_mode & 0o777, 0o600)
            result = subprocess.run(['/bin/sh', '-c', 'buzz-server --version'], env=env, capture_output=True, timeout=5)
            self.assertEqual((result.returncode, result.stdout.strip()), (0, b'1.0.0'))
            release.install(self.b, prefix, self.state, self.units)
            result = subprocess.run(['/bin/sh', '-c', 'buzz-server --version'], env=env, capture_output=True, timeout=5)
            self.assertEqual((result.returncode, result.stdout.strip()), (0, b'1.2.0'))
            release.uninstall(prefix)
            self.assertFalse(command.is_symlink())
            command.write_text('unrelated')
            with self.assertRaises(Error):
                release.install(self.a, prefix, self.state, self.units)
            self.assertEqual(command.read_text(), 'unrelated')
            command.unlink()
            release.install(self.a, prefix, self.state, self.units)
            command.unlink()
            command.write_text('another command replaced the managed link')
            release.uninstall(prefix)
            self.assertEqual(command.read_text(), 'another command replaced the managed link')
            self.assertFalse((prefix / 'bin/buzz-server').exists())

    def test_fresh_install_enables_interactive_offers(self):
        self.assertTrue(self.install()['auto_update'])

    def test_permission_consent_describes_only_the_affected_people_and_default_no(self):
        home = self.base / 'two words'
        folder = home / '.local/bin'
        folder.mkdir(parents=True)
        for mode, who in ((0o775, "Other members of this folder's group"),
                          (0o757, "Users outside this folder's group"), (0o777, "Other group members and everyone else")):
            folder.chmod(mode)
            for verbose in (False, True):
                with (self.subTest(mode=mode, verbose=verbose), patch.dict(os.environ, HOME=str(home)),
                      patch('buzz_server.terminal._decision_line', return_value=b'\n'), patch('sys.stderr', new_callable=io.StringIO) as output,
                      self.assertRaisesRegex(Error, 'Installation stopped') as failure):
                    release.user_command(home / '.local/buzz-server-cli', installing=True,
                                         offer_repair=True, verbose=verbose)
                text = ' '.join(output.getvalue().split())
                self.assertIn(who, text)
                self.assertIn(str(folder), text)
                self.assertIn('Press Enter to stop installation without changing permissions', text)
                self.assertIn('ask the host administrator', text)
                self.assertIn('[y/N]', text)
                self.assertEqual(f"chmod g-w,o-w -- '{folder}'" in text, verbose)
                self.assertEqual(f"{mode:04o}" in text, verbose)
                self.assertNotIn('chmod', str(failure.exception))
                self.assertEqual(folder.stat().st_mode & 0o777, mode)

    def test_permission_consent_rejects_nonprintable_paths_and_unsafe_ancestors(self):
        for name in ('untrusted\x1b[0m', 'shared'):
            home = self.base / name
            folder = home / '.local/bin'
            folder.mkdir(parents=True)
            folder.chmod(0o777)
            home.chmod(0o775)
            with (patch.dict(os.environ, HOME=str(home)), patch('buzz_server.terminal._decision_line') as consent,
                  self.assertRaises(Error) as caught):
                release.user_command(home / '.local/buzz-server-cli', installing=True, offer_repair=True)
            consent.assert_not_called()
            self.assertNotIn('\x1b', str(caught.exception))
            self.assertEqual(folder.stat().st_mode & 0o777, 0o777)
            self.assertEqual(home.stat().st_mode & 0o777, 0o775)

    def test_standard_bin_repair_revalidates_the_directory_after_consent(self):
        home = self.base / 'home'
        directory = home / '.local/bin'
        directory.mkdir(parents=True)
        directory.chmod(0o775)
        moved = directory.with_name('original')

        def replace_during_prompt():
            directory.rename(moved)
            directory.mkdir()
            directory.chmod(0o775)
            return b'yes\n'

        with (patch.dict(os.environ, {'HOME': str(home)}),
              patch('buzz_server.terminal._decision_line', side_effect=replace_during_prompt),
              patch('sys.stderr', io.StringIO())):
            with self.assertRaisesRegex(Error, 'writable by group or others'):
                release.install(self.a, home / '.local/buzz-server-cli', self.state, self.units, offer_repair=True)
        self.assertEqual(directory.stat().st_mode & 0o777, 0o775)
        self.assertEqual(moved.stat().st_mode & 0o777, 0o775)
        self.assertFalse((directory / 'buzz-server').exists())

    def test_standard_bin_refuses_foreign_owner_before_permission_consent(self):
        home = self.base / 'home'
        directory = home / '.local/bin'
        directory.mkdir(parents=True)
        directory.chmod(0o775)
        real_stat = os.stat

        def foreign(path, **kwargs):
            info = real_stat(path, **kwargs)
            if path == 'bin' and kwargs.get('dir_fd') is not None:
                info = os.stat_result((*info[:4], os.getuid() + 1, *info[5:]))
            return info

        with (patch.dict(os.environ, {'HOME': str(home)}), patch.object(release.os, 'stat', side_effect=foreign),
              patch('buzz_server.terminal._decision_line') as consent):
            with self.assertRaisesRegex(Error, 'belongs to UID') as refusal:
                release.install(self.a, home / '.local/buzz-server-cli', self.state, self.units, offer_repair=True)
        self.assertIn(str(directory), str(refusal.exception))
        self.assertNotIn('chmod', str(refusal.exception))
        self.assertEqual(directory.stat().st_mode & 0o777, 0o775)
        consent.assert_not_called()

    def test_deterministic_build_and_version_offline(self):
        other = self.base / 'other.pyz'
        release.build(self.source, other, '1.0.0')
        self.assertEqual(self.a.read_bytes(), other.read_bytes())
        p = subprocess.run(['/usr/bin/python3', '-I', str(self.a), '--version'], capture_output=True, timeout=5)
        self.assertEqual(p.stdout.strip(), b'1.0.0')
        self.assertEqual(p.returncode, 0)

    def test_packaging_keeps_the_same_worker_for_setup_resume(self):
        from buzz_server import __version__, worker_payload
        artifact = self.base / 'same.pyz'
        release.build(self.source, artifact, __version__)
        expected = worker_payload.build()
        self.assertNotIn(b'shared_cli', expected)
        with zipfile.ZipFile(artifact) as archive:
            self.assertLessEqual(len(archive.namelist()), 64)
            self.assertLessEqual(artifact.stat().st_size, 8 * 1024 * 1024)
            self.assertNotIn('buzz_server/shared_cli.py', archive.namelist())
        # Start in a clean interpreter. Importing recovery and lifecycle
        # directly must work without relying on cli.py to register a loader.
        script = ("import sys; sys.path.insert(0, sys.argv[1]); "
                  "from buzz_server import account_lifecycle, recovery, adoption, purge, inputs; "
                  "from buzz_server.worker_payload import build; sys.stdout.buffer.write(build())")
        result = subprocess.run(['/usr/bin/python3', '-I', '-c', script, str(artifact)],
                                cwd=self.base, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, expected)

    def test_shared_cli_is_pinned_at_build_and_licensed_offline(self):
        from buzz_server import shared_cli
        notice = (self.source / 'NOTICE').read_text()
        self.assertIn(release.SHARED_CLI_REVISION, notice)
        self.assertIn(release.SHARED_CLI_NOTICE, notice)
        self.assertEqual(shared_cli.LICENSE_TEXT.strip(), (self.source / 'LICENSE').read_text().strip())
        result = subprocess.run(['/usr/bin/python3', '-I', str(self.a), 'licenses'],
                                cwd=self.base, capture_output=True, timeout=10)
        self.assertEqual((result.returncode, result.stderr), (0, b''))
        self.assertIn(release.SHARED_CLI_NOTICE.encode(), result.stdout)
        self.assertIn(release.SHARED_CLI_REVISION.encode(), result.stdout)
        self.assertIn(shared_cli.LICENSE_TEXT.encode(), result.stdout)
        with patch.object(release, 'SHARED_CLI_SHA256', '0' * 64):
            with self.assertRaisesRegex(ValueError, release.SHARED_CLI_REVISION):
                release.build(self.source, self.base / 'unreviewed.pyz', '1.0.0')
        self.assertFalse((self.base / 'unreviewed.pyz').exists())

    def test_bundled_commands_are_exact_sources_and_run_with_the_older_archive_limit(self):
        with zipfile.ZipFile(self.a) as archive:
            self.assertLessEqual(len(archive.namelist()), 64)
            assignment = ast.parse(archive.read('buzz_server/_commands.py')).body[0]
            self.assertEqual(assignment.targets[0].id, '_command_sources')
            self.assertEqual(ast.literal_eval(assignment.value), {
                'buzz_server.' + name: (self.source / 'buzz_server' / (name + '.py')).read_text()
                for name in release.BUNDLED_MODULES})
        for command in ('adopt', 'charter', 'maintain', 'recover', 'limits', 'inputs', 'purge', 'senders'):
            with self.subTest(command=command):
                result = subprocess.run(['/usr/bin/python3', '-I', str(self.a), command, '--help'],
                                        cwd=self.base, capture_output=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(('buzz-server ' + command).encode(), result.stdout)
                self.assertEqual(result.stderr, b'')

    def test_reinstall_upgrade_preserve_payload_and_state(self):
        self.install()
        launcher = (self.prefix / 'bin/buzz-server').read_bytes()
        first = (self.prefix / 'active').resolve()
        Store(self.state)
        atomic(self.state / 'agents/retained/identity.key', b'synthetic')
        self.install()
        self.install(self.b)
        self.assertEqual((self.prefix / 'bin/buzz-server').read_bytes(), launcher)
        self.assertTrue(first.is_dir())
        pinned = subprocess.run(['/usr/bin/python3', '-I', str(first / 'app.pyz'), '--version'], capture_output=True, timeout=5)
        self.assertEqual(pinned.stdout.strip(), b'1.0.0')
        self.assertEqual((self.state / 'agents/retained/identity.key').read_bytes(), b'synthetic')
        p = subprocess.run([str(self.prefix / 'bin/buzz-server'), '--version'], capture_output=True, timeout=5)
        self.assertEqual(p.stdout.strip(), b'1.2.0')
        with self.assertRaises(Error):
            self.install(self.a)

    def test_interrupted_activation_uses_old_version_and_can_retry(self):
        self.install()
        active = self.prefix / 'active'
        old = active.readlink()
        self.install(self.b)
        pending = active.readlink()
        active.unlink()
        active.symlink_to(old)
        (self.prefix / '.activate').symlink_to(pending)
        self.assertEqual(release.manifest(self.prefix)['version'], '1.0.0')
        self.install(self.b)
        self.assertEqual(active.readlink(), pending)
        self.assertFalse((self.prefix / '.activate').is_symlink())

    def test_interrupted_update_rolls_back_staging_and_preserves_committed_activation(self):
        from buzz_server import cli
        self.install()
        original = read_json(self.prefix / 'installation.json')
        replace = os.replace
        for step in ('payload', 'inventory', 'before-switch', 'after-switch'):
            def interrupt(src, dest):
                switching = Path(dest).name == 'active'
                if switching and step == 'before-switch':
                    raise KeyboardInterrupt
                replace(src, dest)
                if (switching and step == 'after-switch' or
                        Path(dest).name == 'app.pyz' and step == 'payload' or
                        Path(dest).name == 'installation.json' and step == 'inventory' and
                        read_json(dest)['version'] == '1.2.0'):
                    raise KeyboardInterrupt
            with (self.subTest(step=step), patch.object(bootstrap, 'fetch', side_effect=self.signed.fetch),
                  patch.object(os, 'replace', side_effect=interrupt),
                  patch('sys.stdout', io.StringIO()) as out, patch('sys.stderr', io.StringIO()) as err):
                self.assertEqual(cli.main(['--json', 'update', '--prefix', str(self.prefix)]), 1)
                self.assertEqual(out.getvalue(), '')
                error = json.loads(err.getvalue())['error']
                self.assertEqual(error['code'], 'interrupted')
                self.assertIn(f'{self.prefix}/bin/buzz-server --version', error['message'])
                self.assertNotIn('fleet', error['message'])
            release.inventory(self.prefix, release.manifest(self.prefix))
            expected = b'1.2.0\n' if step == 'after-switch' else b'1.0.0\n'
            if step != 'after-switch':
                self.assertEqual(read_json(self.prefix / 'installation.json'), original)
            self.assertEqual(subprocess.check_output([self.prefix / 'bin/buzz-server', '--version'], timeout=5), expected)
        with patch.object(bootstrap, 'fetch', side_effect=self.signed.fetch):
            self.assertEqual(release.update(self.prefix), dict(version='1.2.0', updated=False))

    def test_hangup_during_payload_write_is_delivered_after_a_consistent_switch(self):
        self.install()
        write = release.atomic
        received = []
        def hangup(path, data):
            write(path, data)
            if path.name == 'app.pyz':
                signal.raise_signal(signal.SIGHUP)
                self.assertEqual(received, [])
        def observe(signum, frame):
            current = release.manifest(self.prefix)
            release.inventory(self.prefix, current)
            received.append(current['version'])
        original = signal.signal(signal.SIGHUP, observe)
        try:
            with patch.object(release, 'atomic', side_effect=hangup):
                self.install(self.b)
            self.assertEqual(received, ['1.2.0'])
        finally:
            signal.signal(signal.SIGHUP, original)

    def test_custom_launcher_interruption_points_to_the_same_installation(self):
        from buzz_server import cli
        self.prefix = self.base / "operator's custom installation"
        self.install()
        executable = (self.prefix / 'active/app.pyz').resolve()
        with (patch('sys.argv', [str(executable), 'update']), patch.object(release, 'latest', side_effect=KeyboardInterrupt),
              patch('sys.stdout', io.StringIO()) as out, patch('sys.stderr', io.StringIO()) as err):
            self.assertEqual(cli.main(), 1)
        self.assertEqual(out.getvalue(), '')
        self.assertIn(f"  {shlex.quote(str(self.prefix / 'bin/buzz-server'))} --version", err.getvalue().splitlines())

    def test_foreign_conflict_has_no_mutation(self):
        self.prefix.mkdir(mode=0o700)
        atomic(self.prefix / 'foreign', b'keep')
        before = sorted(self.prefix.rglob('*'))
        with self.assertRaises(Error):
            self.install()
        self.assertEqual(sorted(self.prefix.rglob('*')), before)

    def test_symlinks_and_corruption_refused(self):
        self.prefix.symlink_to(self.base / 'target')
        with self.assertRaises(Error):
            self.install()
        self.prefix.unlink()
        self.install()
        previous = (self.prefix / 'active').readlink()
        self.b.write_bytes(b'corrupt')
        with self.assertRaises(Error):
            self.install(self.b)
        self.assertEqual((self.prefix / 'active').readlink(), previous)

    def metadata(self):
        import copy
        return copy.deepcopy(self.signed.metadata)

    def test_numeric_release_selection_and_untrusted_metadata(self):
        self.assertGreater(release.version('v1.10.0'), release.version('v1.9.0'))
        for tag in ('v1.0', 'v01.2.3', 'v1.2.3-rc1', 'https://evil/v1.2.3'):
            with self.assertRaises(Error):
                release.version(tag)
        for change in ({'draft': True}, {'prerelease': True}, {'tag_name': 'v0.9.0'}):
            m = self.metadata(); m.update(change)
            self.assertIsNone(release.candidate(m, '1.0.0'))
        for digest in (None, '', 'sha256:bad'):
            m = self.metadata(); m['assets'][0]['digest'] = digest
            with self.assertRaises(Error):
                release.candidate(m, '1.0.0')

    def test_verified_update_and_failure_keep_previous(self):
        self.install()
        old = (self.prefix / 'active').readlink()
        self.signed.files[release.ASSET] = b'corrupt'
        with patch.object(bootstrap, 'fetch', side_effect=self.signed.fetch):
            with self.assertRaises(Error):
                release.update(self.prefix)
        self.assertEqual((self.prefix / 'active').readlink(), old)
        self.signed.files[release.ASSET] = self.b.read_bytes()
        with patch.object(bootstrap, 'fetch', side_effect=self.signed.fetch):
            self.assertEqual(release.update(self.prefix)['version'], '1.2.0')
        self.assertNotEqual((self.prefix / 'active').readlink(), old)
        self.assertTrue(read_json(self.prefix / 'installation.json')['auto_update'])
        release.set_auto(self.prefix, True)
        self.assertTrue(read_json(self.prefix / 'installation.json')['auto_update'])
        release.set_auto(self.prefix, False)

    def test_mismatched_download_version_refused(self):
        self.install()
        wrong = SignedRelease(self.a.read_bytes(), '1.2.0')
        with patch.object(bootstrap, 'fetch', side_effect=wrong.fetch), self.assertRaises(Error):
            release.update(self.prefix)
        self.assertEqual(read_json(self.prefix / 'installation.json')['version'], '1.0.0')

    def test_uninstall_preflight_all_units_before_stop(self):
        self.install()
        atomic(self.units / 'buzz-server-a.service', b'foreign')
        supervisor = Mock()
        supervisor.read_owned.side_effect = Error('unit_conflict', 'synthetic')
        with patch.object(release, 'Systemd', return_value=supervisor), self.assertRaises(Error):
            release.uninstall(self.prefix)
        supervisor.stop.assert_not_called()
        self.assertTrue((self.prefix / 'active').exists())

    def test_uninstall_reinstall_retains_private_data_and_foreign_file(self):
        self.install()
        Store(self.state)
        atomic(self.state / 'agents/retained/identity.key', b'synthetic')
        atomic(self.prefix / 'foreign', b'keep')
        with self.assertRaises(Error):
            release.uninstall(self.prefix)
        self.assertEqual((self.prefix / 'foreign').read_bytes(), b'keep')
        (self.prefix / 'foreign').unlink()
        release.uninstall(self.prefix)
        self.assertFalse((self.prefix / 'bin/buzz-server').exists())
        self.install()
        self.assertEqual((self.state / 'agents/retained/identity.key').read_bytes(), b'synthetic')

    def test_uninstall_with_obsolete_definition_retains_identity_and_disables_unit(self):
        self.install()
        store = Store(self.state)
        identity = 'ab' * 32
        doc = {'version': 1, 'id': 'agent', 'identity': identity, 'desired': 'running', 'revision': 1,
               'config': {'relay_url': 'wss://example.test', 'owner': '12' * 32,
                          'profile': {'name': 'Synthetic', 'about': '', 'avatar': ''}, 'prompt_file': '/unused',
                          'provider': {'kind': 'goose-openai', 'model': 'synthetic',
                                       'command': '/unused', 'env_file': '/unused'}}}
        store.save(doc)
        atomic(store.directory('agent') / 'identity.key', b'synthetic')
        atomic(self.units / 'buzz-server-agent.service', b'synthetic')
        supervisor = Mock()
        with patch.object(release, 'Systemd', return_value=supervisor):
            self.assertTrue(release.uninstall(self.prefix)['uninstalled'])
        supervisor.stop.assert_called_once_with('agent')
        supervisor.remove.assert_called_once_with('agent')
        self.assertEqual(store.load('agent'), dict(doc, desired='stopped'))
        self.assertEqual((store.directory('agent') / 'identity.key').read_bytes(), b'synthetic')

    def test_rollback_requires_uninstall_and_preserves_state_binding(self):
        self.install()
        self.install(self.b)
        release.set_auto(self.prefix, True)
        with self.assertRaises(Error):
            self.install()
        Store(self.state)
        identity = self.state / 'agents/retained/identity.key'
        atomic(identity, b'synthetic')
        release.uninstall(self.prefix)
        with self.assertRaises(Error):
            release.install(self.a, self.prefix, self.base / 'other-state', self.units)
        result = self.install()
        self.assertEqual(result['version'], '1.0.0')
        self.assertFalse(result['auto_update'])
        self.assertEqual(identity.read_bytes(), b'synthetic')

    def test_install_reports_missing_runtime_tools_without_starting_them(self):
        from buzz_server import cli
        out, err = io.StringIO(), io.StringIO()
        import contextlib
        with (patch.object(cli.sys, 'argv', [str(self.a)]),
              patch.object(cli.shutil, 'which', side_effect=lambda name, **_: '/usr/bin/buzz' if name == 'buzz' else None),
              patch.object(subprocess, 'run') as run,
              contextlib.redirect_stdout(out), contextlib.redirect_stderr(err)):
            code = cli.main(['--json', '--state-dir', str(self.state), '--unit-dir', str(self.units),
                             'install', '--prefix', str(self.prefix)])
        self.assertEqual(code, 0)
        self.assertEqual(err.getvalue(), '')
        self.assertEqual(json.loads(out.getvalue())['data']['missing_runtime_tools'], ['buzz-acp', 'goose'])
        self.assertEqual(json.loads(out.getvalue())['data']['runtime_tool_paths'],
                         {'buzz': '/usr/bin/buzz', 'buzz-acp': None, 'goose': None})
        run.assert_not_called()

    def test_install_guidance_shows_next_step_without_manual_goose_path(self):
        from buzz_server import cli
        data = dict(version='1.0.0', prefix=str(self.prefix), missing_runtime_tools=['buzz'],
                    runtime_tool_paths={'buzz': None, 'buzz-acp': '/usr/bin/buzz-acp', 'goose': '/usr/local/bin/goose'})
        text = cli.render('install', data)
        self.assertNotIn('/usr/local/bin/goose', text)
        self.assertNotIn('harness.command', text)
        self.assertNotIn('https://', text)
        self.assertIn('https://github.com/block/buzz/releases/tag/desktop-v0.5.30', cli.render('install', data, verbose=True))
        self.assertIn('buzz-server setup', text)
        self.assertIn('custom prefix', text)
        self.assertIn(f"{self.prefix}/bin/buzz-server setup", text)
        data.update(prefix=str(Path.home() / ".local/buzz-server-cli"))
        self.assertIn("~/.local/bin/buzz-server setup", cli.render('install', data))
        data["paths"] = (str(self.base / "operator state"), str(self.units))
        text = cli.render('install', data)
        self.assertIn(f"--state-dir '{self.base}/operator state' --unit-dir {self.units} setup", text)

    def offer(self, answer='yes\n', **kwargs):
        if os.getuid() == 0:
            self.skipTest('Interactive update offers require an unprivileged account')
        with (patch.object(release.sys, 'argv', [str((self.prefix / 'active/app.pyz').resolve())]),
              patch('buzz_server.terminal._decision_line', return_value=answer.encode()),
              patch.object(release.sys, 'stderr', io.StringIO())):
            release.before_command(self.prefix, kwargs.get('operation', 'start'),
                                   kwargs.get('structured', False), kwargs.get('tty', True),
                                   kwargs.get('state', self.state), self.units, ['start', 'scout'], now=100000)

    def good_download(self, args, target, limit):
        with release.locked(self.prefix, wait=0):
            pass
        self.signed.fetch(args, target, limit)

    def test_consent_accept_exact_artifact_and_argv(self):
        self.install()
        with patch.object(bootstrap, 'fetch', side_effect=self.good_download) as fetched, patch.object(release.os, 'execv') as exe:
            self.offer()
        self.assertEqual(fetched.call_count, 7)
        path = (self.prefix / 'active/app.pyz').resolve()
        exe.assert_called_once_with('/usr/bin/python3', ['/usr/bin/python3', '-I', str(path), 'start', 'scout'])
        self.assertEqual(path.read_bytes(), self.b.read_bytes())

    def test_declines_outages_and_exclusions(self):
        for answer in ('', 'y', 'yes', 'no\n', 'maybe\n'):
            with self.subTest(answer=answer):
                self.install()
                (self.prefix / 'update-cache.json').unlink(missing_ok=True)
                with patch.object(bootstrap, 'fetch', side_effect=self.good_download) as fetched, patch.object(release.os, 'execv') as exe:
                    self.offer(answer)
                    self.offer(answer)
                self.assertEqual(fetched.call_count, 1)
                exe.assert_not_called()
        for options in ({'structured': True}, {'tty': False}, {'operation': 'version'},
                        {'operation': 'list'}, {'operation': 'status'}, {'operation': 'setup'}, {'operation': 'stop'},
                        {'operation': 'update'}, {'operation': '_worker'}, {'state': self.base / 'wrong'}):
            (self.prefix / 'update-cache.json').unlink(missing_ok=True)
            with patch.object(bootstrap, 'fetch') as fetched:
                self.offer(**options)
                fetched.assert_not_called()
        with patch.object(bootstrap, 'fetch', side_effect=Error('offline', 'synthetic')) as fetched:
            self.offer()
            self.offer()
        self.assertEqual(fetched.call_count, 1)

    def test_missing_signature_warns_before_any_offer_or_execution(self):
        self.install()
        self.signed.metadata['assets'].pop()
        with (patch.object(bootstrap, 'fetch', side_effect=self.signed.fetch),
              patch.object(release, 'install_consent') as ask, patch.object(release, 'notice') as notice,
              patch.object(release.os, 'execv') as execute):
            self.offer()
        notice.assert_called_once_with(f'Update unavailable. {bootstrap.PUBLISHER}', kind='warning')
        self.assertEqual(len(self.signed.requests), 1)
        ask.assert_not_called()
        execute.assert_not_called()
        self.assertEqual(release.manifest(self.prefix)['version'], '1.0.0')

    def test_consent_races_revalidate_without_locking_input_or_network(self):
        for race in ('off', 'upgrade', 'binding', 'tamper'):
            with self.subTest(race=race):
                # Each race starts from the same installed version.
                other = self.base / ('prefix-' + race)
                self.prefix = other
                self.install()
                def download(directory, selected, *, show_progress):
                    with release.locked(self.prefix, wait=0):
                        pass
                    target = directory / release.ASSET
                    target.write_bytes(self.b.read_bytes())
                    if race == 'off':
                        release.set_auto(self.prefix, False)
                    elif race == 'upgrade':
                        self.install(self.b)
                    elif race == 'binding':
                        m = release.manifest(self.prefix)
                        m['state'] = str(self.base / 'changed')
                        write_json(self.prefix / 'installation.json', m)
                    else:
                        target.write_bytes(self.a.read_bytes())
                    return target
                with (patch.object(bootstrap, 'fetch', side_effect=self.good_download),
                      patch.object(release, 'download', side_effect=download), patch.object(release.os, 'execv') as exe):
                    self.offer()
                exe.assert_not_called()

    def test_reading_consent_is_unlocked_and_existing_off_is_preserved(self):
        self.install()
        release.set_auto(self.prefix, False)
        self.assertFalse(self.install(self.b)['auto_update'])
        with patch.object(bootstrap, 'fetch') as fetched:
            self.offer()
        fetched.assert_not_called()
        # Resume from a fresh prefix to exercise an actual consent read.
        self.prefix = self.base / 'read-prefix'
        self.install()
        test = self
        def decline():
            with release.locked(test.prefix, wait=0):
                pass
            return b'no\n'
        with (patch.object(release.sys, 'argv', [str((self.prefix / 'active/app.pyz').resolve())]),
              patch('buzz_server.terminal._decision_line', side_effect=decline), patch.object(release.sys, 'stderr', io.StringIO()),
              patch.object(bootstrap, 'fetch', side_effect=self.good_download)):
            release.before_command(self.prefix, 'start', False, True, self.state, self.units, ['start', 'scout'])

    def test_installed_corruption_rolls_back_before_commit(self):
        self.install()
        original = (self.prefix / 'active').readlink()
        real_atomic = release.atomic
        def corrupt(path, data):
            if path.name == 'app.pyz':
                data = self.a.read_bytes()
            real_atomic(path, data)
        with (patch.object(bootstrap, 'fetch', side_effect=self.good_download),
              patch.object(release, 'atomic', side_effect=corrupt), patch.object(release.os, 'execv') as exe):
            self.offer()
        exe.assert_not_called()
        self.assertEqual((self.prefix / 'active').readlink(), original)
        release.inventory(self.prefix, release.manifest(self.prefix))

    def test_root_and_invalid_installed_artifact_never_offer(self):
        self.install()
        with patch.object(release.os, 'getuid', return_value=0), patch.object(bootstrap, 'fetch') as fetched:
            release.before_command(self.prefix, 'start', False, True, self.state, self.units, ['start', 'scout'])
        fetched.assert_not_called()
        (self.prefix / 'active/app.pyz').write_bytes(b'corrupt')
        with patch.object(bootstrap, 'fetch') as fetched:
            self.offer()
        fetched.assert_not_called()

    def test_exec_failure_is_not_successful_old_dispatch(self):
        self.install()
        with (patch.object(bootstrap, 'fetch', side_effect=self.good_download),
              patch.object(release.os, 'execv', side_effect=OSError('synthetic')), self.assertRaises(OSError)):
            self.offer()
        self.assertEqual(release.manifest(self.prefix)['version'], '1.2.0')

    def test_cli_exec_failure_never_dispatches_old_command(self):
        from buzz_server import cli
        self.install()
        class Terminal(io.StringIO):
            def isatty(self):
                return True
        with (patch.object(release.sys, 'argv', [str((self.prefix / 'active/app.pyz').resolve())]),
              patch.object(release.sys, 'stdin', Terminal('yes\n')),
              patch('buzz_server.terminal._decision_line', return_value=b'yes\n'),
              patch.object(release.sys, 'stdout', Terminal()),
              patch.object(release.sys, 'stderr', Terminal()) as err,
              patch.object(bootstrap, 'fetch', side_effect=self.good_download),
              patch.object(release.os, 'execv', side_effect=OSError('synthetic')),
              patch.object(cli, 'execute') as execute):
            result = cli.main(['--state-dir', str(self.state), '--unit-dir', str(self.units), 'start', 'scout'])
        self.assertEqual(result, 1)
        self.assertIn('local_failure', err.getvalue())
        execute.assert_not_called()
        self.assertEqual(release.manifest(self.prefix)['version'], '1.2.0')

    def test_interrupt_propagates_before_dispatch(self):
        self.install()
        with patch.object(release, 'latest', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.offer()

    def test_activation_failure_and_concurrent_operation(self):
        self.install()
        old = (self.prefix / 'active').readlink()
        real_replace = release.os.replace
        def fail_link(src, dest):
            if Path(src).name == '.activate':
                raise OSError('synthetic activation failure')
            return real_replace(src, dest)
        with patch.object(release.os, 'replace', side_effect=fail_link), self.assertRaises(OSError):
            self.install(self.b)
        self.assertEqual((self.prefix / 'active').readlink(), old)
        self.assertEqual(read_json(self.prefix / 'installation.json')['version'], '1.0.0')
        with release.locked(self.prefix):
            with self.assertRaises(Error):
                with release.locked(self.prefix, wait=0):
                    self.fail('concurrent lock acquired')
        self.install(self.b)

    def test_old_probe_never_contacts_network_or_activates(self):
        self.install()
        with patch.object(bootstrap, 'fetch') as fetched:
            release.probe(self.prefix)
        fetched.assert_not_called()
        self.assertEqual(release.manifest(self.prefix)['version'], '1.0.0')

    def test_explicit_update_json_errors_are_sanitized(self):
        from buzz_server import cli
        self.install()
        out, err = io.StringIO(), io.StringIO()
        import contextlib
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), patch.object(bootstrap, 'fetch', side_effect=Error('release_refused', 'Sanitized failure.')):
            code = cli.main(['--json', 'update', '--prefix', str(self.prefix)])
        self.assertEqual(code, 1)
        self.assertEqual(out.getvalue(), '')
        self.assertEqual(json.loads(err.getvalue())['operation'], 'update')
        with patch.object(bootstrap, 'fetch') as fetched:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(['--json', 'update', '--prefix', str(self.prefix), '--auto', 'off']), 0)
            fetched.assert_not_called()

    def test_managed_unit_stable_across_upgrade(self):
        from buzz_server.supervisor import Systemd, installed_command
        self.install()
        self.assertEqual(installed_command(self.prefix), [self.prefix / 'bin/buzz-server'])
        with patch.object(release.sys, 'argv', [str((self.prefix / 'active/app.pyz').resolve())]):
            supervisor = Systemd(Store(self.state), self.units)
            before = supervisor.content('agent')
        self.install(self.b)
        with patch.object(release.sys, 'argv', [str((self.prefix / 'active/app.pyz').resolve())]):
            self.assertEqual(before, supervisor.content('agent'))
        self.assertIn(str(self.prefix / 'bin/buzz-server').encode(), before)
        self.assertNotIn(b'payloads', before)

    def test_installed_service_and_monitor_keep_quoted_paths_in_arguments_only(self):
        from buzz_server import monitor_timer
        from buzz_server.supervisor import Systemd, installed_command, quote
        self.prefix = self.base / """operator's "private" \\ %h $HOME install"""
        self.install()
        supervisor = Systemd(Store(self.state), self.units)
        entry = self.prefix / 'bin/buzz-server'
        argv = installed_command(self.prefix)
        self.assertEqual(argv[:2], ['/usr/bin/python3', '-ISc'])
        self.assertEqual(argv[-1], entry)
        self.assertNotIn(str(self.prefix), argv[2])
        with patch.object(release, 'location', return_value=self.prefix):
            service = supervisor.content('agent')
            monitor = monitor_timer.units(supervisor)[monitor_timer.SERVICE]
        command = ('ExecStart=:' + ' '.join(map(quote, argv)) + ' ').encode()
        self.assertIn(command + b'"_worker"', service)
        self.assertIn(command + b'"--state-dir"', monitor)
        self.assertIn(b'%%h', command)
        run = subprocess.run([*argv, '--version'], capture_output=True, timeout=15, check=True)
        self.assertEqual(run.stdout.strip(), b'1.0.0')
        entry.chmod(0o600)
        self.assertNotEqual(subprocess.run([*argv, '--version'], capture_output=True, timeout=15).returncode, 0)

    def test_control_characters_in_service_paths_fail_before_publication(self):
        from buzz_server.supervisor import Systemd
        supervisor = Systemd(Store(self.base / 'not\ra unit'), self.units)
        with self.assertRaises(Error) as failure:
            supervisor.content('agent')
        self.assertEqual(failure.exception.code, 'unit_conflict')
        self.assertFalse((self.units / supervisor.name('agent')).exists())

    def test_uninstall_stop_failure_preserves_install_and_units(self):
        self.install()
        for ident in ('a', 'b'):
            atomic(self.units / ('buzz-server-' + ident + '.service'), b'synthetic')
        supervisor = Mock()
        supervisor.stop.side_effect = Error('stop_unverified', 'synthetic')
        with patch.object(release, 'Systemd', return_value=supervisor), self.assertRaises(Error):
            release.uninstall(self.prefix)
        self.assertEqual(supervisor.read_owned.call_count, 2)
        self.assertEqual(supervisor.inspect.call_count, 2)
        supervisor.remove.assert_not_called()
        self.assertTrue((self.prefix / 'bin/buzz-server').exists())
        self.assertTrue((self.units / 'buzz-server-b.service').exists())

class LaunchTests(unittest.TestCase):
    def test_managed_launch_excludes_caller_credentials_and_overrides(self):
        import os
        from buzz_server.runtime import prepare
        with tempfile.TemporaryDirectory(prefix='buzz-launch-') as temp:
            root = Path(temp)
            store = Store(root / 'state')
            directory = store.directory('agent')
            atomic(directory / 'identity.key', b'0' * 63 + b'1')
            atomic(root / 'prompt', b'synthetic')
            c = {'relay_url': 'ws://127.0.0.1:1234', 'owner': 'ab' * 32,
                 'profile': {'name': 'Synthetic', 'about': '', 'avatar': ''},
                 'prompt_file': str(root / 'prompt'),
                 'harness': {'kind': 'goose', 'command': '/usr/bin/true'},
                 'provider': {'kind': 'goose-managed'}}
            doc = {'id': 'agent', 'identity': 'ab' * 32, 'config': c}
            ambient = {key: 'synthetic-private' for key in (
                'OPENAI_API_KEY', 'ANTHROPIC_API_KEY', 'GOOSE_PROVIDER', 'GOOSE_MODEL',
                'GOOSE_DISABLE_KEYRING', 'BUZZ_PRIVATE_KEY', 'LD_PRELOAD')}
            with (patch.dict(os.environ, ambient),
                  patch('buzz_server.runtime.public', return_value=doc['identity']),
                  patch('buzz_server.runtime.tool', return_value='/usr/bin/true'),
                  patch('buzz_server.runtime.help_check')):
                command, env, _ = prepare(store, doc)
            for key in ambient.keys() - {'GOOSE_DISABLE_KEYRING', 'BUZZ_PRIVATE_KEY'}:
                self.assertNotIn(key, env)
            self.assertEqual(env['GOOSE_DISABLE_KEYRING'], '1')
            self.assertEqual(env['BUZZ_PRIVATE_KEY'], '0' * 63 + '1')
            self.assertNotIn('--model', command)
            self.assertEqual(command[command.index('--agent-command') + 1], '/usr/bin/true')
            self.assertEqual((directory / 'identity.key').read_bytes(), b'0' * 63 + b'1')
