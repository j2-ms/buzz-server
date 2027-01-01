"""Independent bootstrap tests; only synthetic local GitHub responses."""
import copy
import errno
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import pty
import select
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
import zipfile
from unittest.mock import patch

from buzz_server import release
from fixture_release import CLI, SignedRelease, VERIFIER, digest

SOURCE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('bootstrap', SOURCE / 'buzz_server/bootstrap.py')
bootstrap = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bootstrap)


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='bootstrap-test-')
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.artifact = self.base / 'candidate.pyz'
        release.build(SOURCE, self.artifact, '1.0.0')
        self.data = self.artifact.read_bytes()
        self.signed = SignedRelease(self.data)
        self.metadata = self.signed.metadata
        self.enterContext(patch.object(bootstrap, 'COSIGN_SIZE', len(VERIFIER)))
        self.enterContext(patch.object(bootstrap, 'COSIGN_SHA256', digest(VERIFIER)))

    def test_packaged_create_without_terminal_refuses_without_state(self):
        state = self.base / 'state'
        p = subprocess.run(['/usr/bin/python3', str(self.artifact), '--json', '--state-dir', str(state),
                            'create', 'agent'], input=b'', capture_output=True, timeout=5)
        self.assertEqual(p.returncode, 1)
        response = json.loads(p.stderr)
        self.assertEqual(response['error']['code'], 'interactive_required')
        self.assertEqual(p.stdout, b'')
        self.assertFalse(state.exists())

    def test_contract_matches_updater(self):
        self.assertEqual(bootstrap.candidate(self.metadata), release.candidate(self.metadata, '0.0.0'))
        # Historical stable releases also contain an unrelated plugin archive.
        mixed = dict(self.metadata, assets=[dict(name='buzz-server-desktop.zip'), *self.metadata['assets']])
        self.assertEqual(bootstrap.candidate(mixed).cli.id, 42)
        self.assertEqual(release.candidate(mixed, '0.9.1').cli.id, 42)
        plugin = dict(self.metadata, tag_name='desktop-v1.0.0')
        with self.assertRaises(bootstrap.Refused):
            bootstrap.candidate(plugin)
        with self.assertRaises(release.Error):
            release.candidate(plugin, '0.0.0')

    def test_cli_artifact_has_no_remote_management_entry_point(self):
        with zipfile.ZipFile(self.artifact) as archive:
            self.assertFalse(any(name.startswith('buzz_server/desktop') for name in archive.namelist()))
        state = self.base / 'state'
        for command in (['serve'], ['--grant', 'assistant=fixture']):
            p = subprocess.run(['/usr/bin/python3', '-I', str(self.artifact), '--json', '--state-dir', str(state),
                                'desktop', *command], input=b'', capture_output=True, timeout=5)
            self.assertEqual(p.returncode, 1)
            self.assertEqual(p.stdout, b'')
            self.assertEqual(json.loads(p.stderr)['error']['code'], 'usage')
            self.assertFalse(state.exists())

    def test_invalid_metadata_fails_closed(self):
        for key, value in [('tag_name', 'v1.0.0-rc1'), ('tag_name', 'v01.0.0'),
                           ('draft', True), ('prerelease', True), ('draft', None), ('assets', [])]:
            m = copy.deepcopy(self.metadata)
            m[key] = value
            with self.subTest(key=key, value=value), self.assertRaises(bootstrap.Refused):
                bootstrap.candidate(m)
        for key, value in [('id', True), ('id', 0), ('size', True), ('size', bootstrap.MAX_SIZE + 1),
                           ('digest', None), ('digest', 'sha256:wrong')]:
            m = copy.deepcopy(self.metadata)
            m['assets'][0][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(bootstrap.Refused):
                bootstrap.candidate(m)
        self.metadata['assets'] *= 2
        with self.assertRaises(bootstrap.Refused):
            bootstrap.candidate(self.metadata)

    def test_bytes_and_embedded_version_checked_before_execution(self):
        selected = bootstrap.candidate(self.metadata)
        bootstrap.verify(self.artifact, selected)
        for data in [self.data[:-1], self.data + b'x', b'X' + self.data[1:]]:
            self.artifact.write_bytes(data)
            with self.assertRaises(bootstrap.Refused):
                bootstrap.verify(self.artifact, selected)
        self.artifact.write_bytes(self.data)
        selected = selected._replace(version='1.1.0')
        with self.assertRaises(bootstrap.Refused):
            bootstrap.verify(self.artifact, selected)
        link = self.base / 'link'
        link.symlink_to(self.artifact)
        with self.assertRaises(bootstrap.Refused):
            bootstrap.verify(link, selected)

    def fake_transport(self, data=None):
        if data is not None:
            self.signed.files[CLI] = data
        return self.signed.fetch

    def test_anonymous_fetch_and_real_local_install(self):
        fake = self.fake_transport()
        prefix, state, units = [self.base / n for n in ('custom prefix', 'private state', 'user units')]
        paths = ['--state-dir', str(state), '--unit-dir', str(units)]
        args = ['--json', '--prefix', str(prefix), *paths, '--skip-dependencies']
        # Actual verified zipapp executes offline; no manager operation is used.
        with patch.object(bootstrap, 'fetch', side_effect=fake):
            self.assertEqual(bootstrap.main(args), 0)
        m = json.loads((prefix / 'installation.json').read_text())
        self.assertEqual((m['state'], m['units']), (str(state), str(units)))
        self.assertTrue(m['auto_update'])
        launcher = prefix / 'bin/buzz-server'
        p = subprocess.run([launcher, '--version'], capture_output=True, timeout=5)
        self.assertEqual((p.returncode, p.stdout.strip()), (0, b'1.0.0'))
        # Retry remains safe and preserves state.
        state.mkdir(mode=0o700, exist_ok=True)
        retained = state / 'retained'
        retained.write_bytes(b'synthetic-private-state')
        with patch.object(bootstrap, 'fetch', side_effect=fake):
            self.assertEqual(bootstrap.main(args), 0)
        self.assertEqual(retained.read_bytes(), b'synthetic-private-state')
        # Unlike --version, this read-only command checks the installation binding.
        env = dict(HOME=str(self.base), PATH='/usr/bin:/bin', LANG='C.UTF-8')
        wrong = subprocess.run([launcher, '--json', 'fleet', '--attention'],
                               capture_output=True, env=env, timeout=5)
        self.assertEqual((wrong.returncode, wrong.stdout), (1, b''))
        self.assertEqual(json.loads(wrong.stderr)['error']['code'], 'installation_binding')
        result = subprocess.run([launcher, '--json', *paths, 'fleet', '--attention'],
                                capture_output=True, env=env, timeout=5)
        self.assertEqual((result.returncode, result.stderr), (0, b''))
        self.assertTrue(json.loads(result.stdout)['data']['complete'])

    def test_bad_download_never_executes_or_creates_prefix(self):
        fake = self.fake_transport(data=b'corrupt')
        prefix = self.base / 'prefix'
        actual = subprocess.run
        calls = []
        def run(argv, **kw):
            calls.append(argv)
            return actual(argv, **kw)
        with patch.object(bootstrap, 'fetch', side_effect=fake), patch.object(bootstrap.subprocess, 'run', side_effect=run), patch('sys.stderr', new_callable=io.StringIO):
            self.assertEqual(bootstrap.main(['--prefix', str(prefix)]), 1)
        self.assertEqual(len(calls), 0)
        self.assertFalse(prefix.exists())

    def test_failed_retry_preserves_existing_installation(self):
        fake = self.fake_transport()
        prefix = self.base / 'prefix'
        args = ['--skip-dependencies', '--prefix', str(prefix), '--state-dir', str(self.base / 'state'),
                '--unit-dir', str(self.base / 'units')]
        with patch.object(bootstrap, 'fetch', side_effect=fake):
            self.assertEqual(bootstrap.main(args), 0)
        before = (prefix / 'installation.json').read_bytes()
        active = (prefix / 'active').readlink()
        fake = self.fake_transport(data=b'interrupted-download')
        with patch.object(bootstrap, 'fetch', side_effect=fake), patch('sys.stderr', new_callable=io.StringIO):
            self.assertEqual(bootstrap.main(args), 1)
        self.assertEqual((prefix / 'installation.json').read_bytes(), before)
        self.assertEqual((prefix / 'active').readlink(), active)

    def test_timeouts_are_sanitized_and_no_payload_executes(self):
        with patch.object(bootstrap, 'fetch', side_effect=bootstrap.Refused(bootstrap.MESSAGE)) as run, patch(
                    'sys.stderr', new_callable=io.StringIO) as err:
            self.assertEqual(bootstrap.main(['--json']), 1)
        self.assertEqual(run.call_count, 1)
        self.assertNotIn('private-remote-output', err.getvalue())
        self.assertEqual(json.loads(err.getvalue())['error']['code'], 'release_refused')

    def test_environment_has_no_ambient_secrets_or_loader_settings(self):
        with patch.dict(os.environ, {'GH_TOKEN': 'secret', 'OPENAI_API_KEY': 'secret', 'LD_PRELOAD': '/bad',
                                     'HTTPS_PROXY': 'secret', 'PYTHONPATH': '/bad', 'PATH': '/bad', 'XDG_CONFIG_HOME': '/bad'}):
            env = bootstrap.environment(self.base)
        self.assertEqual(set(env), {'HOME', 'PATH', 'LANG'})
        self.assertEqual(env['PATH'], '/usr/local/bin:/usr/bin:/bin')

    def test_dependency_flags_and_tty_forward_only_after_verification(self):
        fetch = self.signed.fetch
        for flag, structured, tty in (('--install-dependencies', False, True), ('--skip-dependencies', False, True),
                                       ('--install-dependencies', True, True), ('--skip-dependencies', False, False)):
            with self.subTest(flag=flag, structured=structured, tty=tty):
                with (patch.object(bootstrap, 'fetch', side_effect=fetch),
                      patch.object(bootstrap.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)) as run,
                      patch.object(bootstrap.sys.stdin, 'isatty', return_value=tty),
                      patch.object(bootstrap.sys.stdout, 'isatty', return_value=tty),
                      patch.object(bootstrap.sys.stderr, 'isatty', return_value=tty)):
                    self.assertEqual(bootstrap.main(['--verbose', flag, *(['--json'] if structured else [])]), 0)
                command = run.call_args.args[0]
                self.assertIn(flag, command)
                self.assertEqual('--verbose' in command, not structured)
                self.assertEqual(command[:2], ['/usr/bin/python3', '-I'])
                self.assertEqual(run.call_args.kwargs['stdin'], None if tty and not structured else subprocess.DEVNULL)
                self.assertNotIn('HTTPS_PROXY', run.call_args.kwargs['env'])

    def test_bootstrap_forwards_only_a_fixed_color_capability_to_an_interactive_installer(self):
        for variables, color in (({'TERM': 'xterm-256color'}, True),
                                 ({'TERM': 'xterm', 'NO_COLOR': ''}, False),
                                 ({'TERM': 'dumb'}, False), ({}, False)):
            with (self.subTest(variables=variables), patch.dict(os.environ, variables, clear=True),
                  patch.object(bootstrap.sys.stdout, 'isatty', return_value=True),
                  patch('sys.stderr', new_callable=io.StringIO) as output):
                output.isatty = lambda: True
                bootstrap.progress('Checking.')
                env = bootstrap.environment(self.base, interactive=True)
                self.assertEqual(env.get('TERM'), 'ansi' if color else None)
                self.assertNotIn('TERM', bootstrap.environment(self.base))
                self.assertEqual('\x1b[' in output.getvalue(), color)
                output.isatty = lambda: False
                self.assertNotIn('TERM', bootstrap.environment(self.base, interactive=True))

    def test_piped_input_reopens_controlling_terminal(self):
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        def open_terminal(path, mode):
            self.assertEqual((path, mode), ('/dev/tty', 'r'))
            return os.fdopen(os.dup(slave), mode)
        args = bootstrap.parser().parse_args([])
        with (patch.object(bootstrap.sys.stdin, 'isatty', return_value=False),
              patch.object(bootstrap.sys.stdout, 'isatty', return_value=True),
              patch.object(bootstrap.sys.stderr, 'isatty', return_value=True),
              patch('builtins.open', side_effect=open_terminal)):
            with bootstrap.terminal(args) as (stream, interactive):
                self.assertTrue(interactive)
                self.assertTrue(os.isatty(stream.fileno()))

    def readme_install(self):
        command = (SOURCE / 'README.md').read_text().split('```bash\n', 1)[1].split('\n```', 1)[0]
        # Only execute this exact command in the fixtures. Never run arbitrary Markdown.
        expected = """/usr/bin/python3 -Ic '
import hashlib, json, subprocess, sys
url = "https://raw.githubusercontent.com/j2-ms/buzz-server/main/buzz_server/bootstrap.py"
pin = "PIN"
try:
    r = subprocess.run(["/usr/bin/curl", "-qfsSm90", "--proto", "=https", "--max-filesize", "262144", url],
                       env={}, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
except OSError:
    r = None
if not r or r.returncode or hashlib.sha256(r.stdout).hexdigest() != pin:
    msg = "Cannot verify the installer. "
    if r and not r.returncode:
        msg += ("GitHub may have an older copy. Wait five minutes, then retry from the current Buzz Server README. "
                "If verification still fails, stop and contact the maintainer.")
    else:
        msg += "Check curl and GitHub access, then use the current Buzz Server README."
    error = dict(code="release_refused", message=msg)
    sys.exit(json.dumps(dict(schema_version=1, operation="install", ok=False, error=error)) if "--json" in sys.argv else msg)
exec(r.stdout)'""".replace('"PIN"', '"' + digest((SOURCE / 'buzz_server/bootstrap.py').read_bytes()) + '"')
        self.assertEqual(command, expected)
        return command

    def fixture_command(self, source, code=0):
        curl = self.base / 'curl'
        curl.write_text(f'#!/bin/sh\n/bin/cat "{source}"\nexit {code}\n')
        curl.chmod(0o700)
        return self.readme_install().replace('"/usr/bin/curl"', json.dumps(str(curl)))

    def test_readme_install_rejects_failed_and_partial_downloads(self):
        for code in (0, 18, 22, 28):
            with self.subTest(code=code):
                # A successful transfer with the wrong bytes is just as unsafe.
                source = self.base / 'partial'
                source.write_text('open("ran", "w").close()')
                command = self.fixture_command(source, code)
                for flags in ('', ' --json'):
                    result = subprocess.run(['/bin/bash', '-c', command + flags], cwd=self.base,
                                            env={'PATH': '/usr/bin:/bin'}, capture_output=True, timeout=5)
                    self.assertEqual(result.returncode, 1)
                    self.assertEqual(result.stdout, b'')
                    self.assertIn(b'Cannot verify the installer', result.stderr)
                    if code:
                        self.assertIn(b'Check curl and GitHub access', result.stderr)
                    else:
                        self.assertIn(b'Wait five minutes', result.stderr)
                        self.assertIn(b'stop and contact the maintainer', result.stderr)
                    if flags:
                        self.assertEqual(json.loads(result.stderr)['error']['code'], 'release_refused')
                    self.assertFalse((self.base / 'ran').exists())

    def test_pinned_readme_accepts_only_complete_curl_success(self):
        for code in (0, 18):
            command = self.fixture_command(SOURCE / 'buzz_server/bootstrap.py', code)
            result = subprocess.run(['/bin/bash', '-c', command + ' --version'], cwd=self.base,
                                    capture_output=True, timeout=5)
            self.assertEqual(result.returncode, int(bool(code)))
            self.assertEqual(result.stdout.strip(), b'' if code else bootstrap.__version__.encode())

    def test_readme_help_identifies_the_installer_and_explains_an_upgrade_without_tools(self):
        command = self.fixture_command(SOURCE / 'buzz_server/bootstrap.py')
        result = subprocess.run(['/bin/bash', '-c', command + ' --help'], cwd=self.base,
                                env=dict(PATH='/usr/bin:/bin', COLUMNS='44'), capture_output=True, timeout=5)
        self.assertEqual((result.returncode, result.stderr), (0, b''))
        self.assertIn(b'usage: install-buzz-server.py', result.stdout)
        self.assertIn(b'--skip-dependencies', result.stdout)
        self.assertIn(b'Leave optional worker tools alone', b' '.join(result.stdout.split()))

    def test_readme_and_bootstrap_pipe_preserve_real_terminal_consent(self):
        source = self.base / 'source'
        shutil.copytree(SOURCE / 'buzz_server', source / 'buzz_server')
        shutil.copy2(SOURCE / 'entry.py', source / 'entry.py')
        # Keep installation, terminal handling and dependency consent real. Only
        # acquisition/platform checks are fixture-backed (no external requests).
        with (source / 'buzz_server/dependencies.py').open('a') as file:
            file.write('''
def resolve(name, root=None):
    if root is not None and (bin_dir(root) / name).exists():
        return str(bin_dir(root) / name)
    return None

def supported():
    pass

def acquire(package, directory, *, show_progress=False):
    for name, _ in package['members'].values():
        binary = directory / name
        binary.write_bytes(b'#!/bin/sh\\nexit 0\\n')
        binary.chmod(0o700)
''')
        release.build(source, self.artifact, '1.0.0')
        data = self.artifact.read_bytes()
        pins = SignedRelease(data).stage(self.base)
        script = self.base / 'installer.py'
        original = (SOURCE / 'buzz_server/bootstrap.py').read_text()
        prefix, separator, tail = original.partition("if __name__ == '__main__':")
        self.assertTrue(separator)
        script.write_text(prefix + pins + '\ndef fetch(url, target, limit):\n'
                          + f'    path = Path({str(self.base)!r}) / target.name\n'
                          + '    time.sleep(0.05)\n'
                          + '    target.write_bytes(path.read_bytes())\n\n' + separator + tail)
        # The fixture has a different transport. Give this copy its own reviewed pin.
        readme = self.fixture_command(script).replace(digest(original.encode()), digest(script.read_bytes()))
        for case, repair, deps, code in (('readme', b'yes\n', b'\n', 0),
                                        ('accept', b'yes\n', b'\n', 0),
                                        ('skip-tools', b'yes\n', b'no\n', 0),
                                        ('partial-tools', b'yes\n', b'yes\x04', 0),
                                        ('partial-repair', b'yes\x04', None, 1),
                                        ('decline-repair', b'\n', None, 1),
                                        ('symlink', None, None, 1)):
            with self.subTest(case=case):
                home = self.base / case
                bin_dir = home / '.local/bin'
                bin_dir.mkdir(parents=True)
                home.chmod(0o700)
                bin_dir.parent.chmod(0o750)
                if case == 'symlink':
                    target = bin_dir.with_name('elsewhere')
                    bin_dir.rename(target)
                    bin_dir.symlink_to(target)
                bin_dir.chmod(0o775)
                neighbor = bin_dir / 'fixture'
                neighbor.touch()
                neighbor.chmod(0o644)
                child, master = pty.fork()
                if child == 0:
                    os.chdir(home)
                    install = readme if case == 'readme' else '/bin/cat "$1" | /usr/bin/python3 -I -'
                    os.execve('/bin/bash', ['bash', '-o', 'pipefail', '-c', install, 'bash', str(script)],
                              {'HOME': str(home), 'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'})
                reaped = False
                output = b''
                repair_sent = deps_sent = False
                try:
                    deadline = time.monotonic() + 10
                    while time.monotonic() < deadline:
                        if select.select([master], [], [], .1)[0]:
                            try:
                                part = os.read(master, 16384)
                            except OSError as exc:
                                if exc.errno != errno.EIO:
                                    raise
                                part = b''
                            output += part
                            if not repair_sent and b'Remove their write access? [y/N]' in output and repair is not None:
                                os.write(master, repair)
                                repair_sent = True
                            if not deps_sent and b'Install missing tools? [Y/n]' in output and deps is not None:
                                os.write(master, deps)
                                deps_sent = True
                        pid, status = os.waitpid(child, os.WNOHANG)
                        if pid:
                            reaped = True
                            self.assertEqual(os.waitstatus_to_exitcode(status), code, output)
                            break
                    self.assertTrue(reaped, output)
                    self.assertEqual(repair_sent, repair is not None)
                    self.assertEqual(deps_sent, deps is not None)
                finally:
                    if not reaped:
                        try:
                            os.killpg(child, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        os.waitpid(child, 0)
                    os.close(master)
                command = home / '.local/bin/buzz-server'
                self.assertIn(b'Checking the public Buzz Server release.', output)
                self.assertLess(output.index(b'Downloading Buzz Server'), output.index(b'Verifying the installer payload'))
                self.assertEqual(command.is_symlink(), code == 0)
                if repair is not None:
                    message = b' '.join(output.split())
                    self.assertIn(b"Other members of this folder's group can change commands here", message)
                    self.assertIn(b'Press Enter to stop installation without changing permissions', message)
                    self.assertIn(b'ask the host administrator', message)
                    self.assertNotIn(b'chmod ', message)
                    self.assertNotIn(b'0775', message)
                    if code:
                        self.assertIn(b'Installation stopped. No folder permissions changed.', message)
                    else:
                        self.assertIn(b"Buzz Desktop won't be installed.", message)
                else:
                    self.assertNotIn(b'[y/N]', output)
                if code == 0:
                    self.assertEqual(subprocess.check_output([command, '--version']).strip(), b'1.0.0')
                self.assertEqual(bin_dir.stat().st_mode & 0o777, 0o775 if code else 0o755)
                self.assertEqual(home.stat().st_mode & 0o777, 0o700)
                self.assertEqual(bin_dir.parent.stat().st_mode & 0o777, 0o750)
                self.assertEqual(neighbor.stat().st_mode & 0o777, 0o644)
                tools = home / '.local/share/buzz-server/tools/bin'
                self.assertEqual({p.name for p in tools.glob('*')},
                                 {'buzz', 'buzz-acp', 'goose'} if case in ('readme', 'accept') else set())

        for flags in ([], ['--json']):
            home = self.base / ('json' if flags else 'no-tty')
            bin_dir = home / '.local/bin'
            bin_dir.mkdir(parents=True)
            bin_dir.chmod(0o775)
            with script.open('rb') as script_input:
                result = subprocess.run(['/usr/bin/python3', '-I', '-', *flags], stdin=script_input,
                                        capture_output=True, timeout=10,
                                        env={'HOME': str(home), 'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'})
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertEqual(result.stdout, b'')
            self.assertNotIn(b'Downloading Buzz Server', result.stderr)
            self.assertNotIn(b'[y/N]', result.stderr)
            self.assertIn(b'chmod g-w,o-w --', result.stderr)
            self.assertEqual(bin_dir.stat().st_mode & 0o777, 0o775)

    def test_interactive_consent_has_no_parent_deadline(self):
        fetch = self.signed.fetch
        with (patch.object(bootstrap, 'fetch', side_effect=fetch),
              patch.object(bootstrap.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)) as launch,
              patch.object(bootstrap.sys.stdin, 'isatty', return_value=True),
              patch.object(bootstrap.sys.stdout, 'isatty', return_value=True),
              patch.object(bootstrap.sys.stderr, 'isatty', return_value=True)):
            self.assertEqual(bootstrap.main([]), 0)
        self.assertIsNone(launch.call_args.kwargs.get('timeout'))

    def test_noninteractive_install_timeout_reports_possible_activation(self):
        fetch = self.signed.fetch
        with (patch.object(bootstrap, 'fetch', side_effect=fetch),
              patch.object(bootstrap, 'verify_signature'),
              patch.object(bootstrap.subprocess, 'run', side_effect=subprocess.TimeoutExpired('private-child-argv', 600)) as launch,
              patch('sys.stderr', new_callable=io.StringIO) as err):
            self.assertEqual(bootstrap.main(['--json', '--install-dependencies']), 1)
        self.assertEqual(launch.call_args.kwargs.get('timeout'), 600)
        error = json.loads(err.getvalue())['error']
        self.assertEqual(error['code'], 'install_incomplete')
        self.assertIn('may already be installed', error['message'])
        self.assertIn('same command', error['message'])
        self.assertNotIn('private-child-argv', err.getvalue())


if __name__ == '__main__':
    unittest.main()
