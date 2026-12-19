"""Exercise the release gate against a disposable Git remote, without GitHub."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/promote_desktop.py'


class DesktopReleaseTests(unittest.TestCase):
    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.root, env=self.env,
                                       text=True, stderr=subprocess.PIPE).strip()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.env = {'HOME': temp.name, 'PATH': '/usr/bin:/bin', 'GIT_CONFIG_NOSYSTEM': '1'}
        self.git('init', '-b', 'main')
        self.git('config', 'user.name', 'Fixture')
        self.git('config', 'user.email', 'fixture@example.org')
        self.git('init', '--bare', 'remote.git')
        self.git('remote', 'add', 'origin', str(self.root / 'remote.git'))
        self.first = self.commit()
        self.git('tag', '-a', 'desktop-v0.9.9', '-m', 'First')
        self.second = self.commit()
        self.git('tag', 'desktop-v0.10.0')
        self.git('push', '--tags', 'origin', 'main')

    def commit(self, message='Fixture'):
        self.git('commit', '--allow-empty', '-m', message)
        return self.git('rev-parse', 'HEAD')

    def promote(self, tag, sha, *, reject=False, missing=False, **changes):
        run = dict(event='push', head_branch='main', head_sha=sha, status='completed',
                   conclusion='success', path='.github/workflows/verify.yml')
        run.update(changes)
        before = self.git('ls-remote', 'origin')
        result = subprocess.run([sys.executable, '-I', SCRIPT, tag, sha], cwd=self.root,
                                env=self.env, input=json.dumps({'workflow_runs': [] if missing else [run]}),
                                capture_output=True, text=True)
        self.assertEqual(result.returncode == 0, not reject, result.stderr)
        if reject:
            self.assertNotIn('Traceback', result.stderr)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertEqual(self.git('ls-remote', 'origin'), before)
        else:
            self.assertEqual(self.git('ls-remote', 'origin', 'refs/heads/desktop'),
                             f'{sha}\trefs/heads/desktop')
        return result

    def test_remote_rejection_preserves_tip_and_reports_recovery(self):
        self.promote('desktop-v0.9.9', self.first)
        hook = self.root / 'remote.git/hooks/pre-receive'
        hook.write_text('#!/bin/sh\necho "fixture refusal" >&2\nexit 1\n')
        hook.chmod(0o700)
        result = self.promote('desktop-v0.10.0', self.second, reject=True)
        self.assertIn('fixture refusal', result.stderr)
        self.assertIn('Check the remote desktop ref', result.stderr)

    def test_create_retry_and_advance_to_exact_commit(self):
        self.git('tag', 'desktop-v0.9.9-rc1', self.first)
        self.promote('desktop-v0.9.9', self.first)
        self.promote('desktop-v0.9.9', self.first)
        self.promote('desktop-v0.10.0', self.second)
        self.promote('desktop-v0.9.9', self.first, reject=True)

    def test_requires_exact_successful_main_push(self):
        self.promote('desktop-v0.10.0', self.second, reject=True, missing=True)
        for field, value in [('event', 'pull_request'), ('head_branch', 'other'),
                             ('head_sha', self.first), ('conclusion', 'failure'),
                             ('status', 'in_progress'), ('path', 'other.yml')]:
            with self.subTest(field=field):
                self.promote('desktop-v0.10.0', self.second, reject=True, **{field: value})

    def test_rejects_other_tags_wrong_target_and_unmerged_commit(self):
        for tag in ('v0.10.0', 'desktop-v0.10.1-rc1', 'desktop-v00.10.1'):
            self.git('tag', tag)
            self.promote(tag, self.second, reject=True)
        self.promote('desktop-v0.10.0', self.first, reject=True)
        unmerged = self.commit()
        self.git('tag', 'desktop-v1.0.0')
        self.promote('desktop-v1.0.0', unmerged, reject=True)

    def test_rejects_diverged_branch(self):
        self.git('checkout', '-b', 'unrelated', self.first)
        other = self.commit('Divergent history')
        self.assertNotEqual(other, self.second)
        self.git('tag', 'desktop-v0.9.10', other)
        self.git('push', 'origin', 'HEAD:refs/heads/desktop')
        self.promote('desktop-v0.10.0', self.second, reject=True)

    def test_rejects_lower_version_even_on_descendant_and_never_rewinds(self):
        self.promote('desktop-v0.9.9', self.first)
        self.git('tag', 'desktop-v0.9.8', self.second)
        self.promote('desktop-v0.9.8', self.second, reject=True)
        self.promote('desktop-v0.10.0', self.second)
        self.git('tag', 'desktop-v1.0.0', self.first)
        self.promote('desktop-v1.0.0', self.first, reject=True)
