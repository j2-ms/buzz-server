"""Run release guards against local fixtures. No network, tokens, signing or publication."""
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from buzz_server import bootstrap
from scripts import check_public_release as public
from scripts.acceptance_review import WORKFLOW, check_review, step


TAG, COMMIT, HEAD = 'v1.2.3', 'a' * 40, 'b' * 40
REPO = 'j2-ms/buzz-server'
REVIEWER_PERMISSION = 'collaborators/reviewer/permission'
WORKFLOW_REF = f'{REPO}/.github/workflows/release.yml@refs/tags/{TAG}'
PR_RUNS = f'actions/workflows/verify.yml/runs?event=pull_request&head_sha={HEAD}&per_page=100'
MAIN_RUNS = f'actions/workflows/verify.yml/runs?event=push&head_sha={COMMIT}&per_page=100'


class ReleaseWorkflowTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='buzz-publish-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.stage = self.root / 'dist'
        self.stage.mkdir()
        for name in ('buzz-server.pyz', 'install-buzz-server.py'):
            (self.stage / name).write_bytes(name.encode())
        self.env = dict(GITHUB_EVENT_NAME='workflow_dispatch', GITHUB_REPOSITORY=REPO, GITHUB_REF_TYPE='tag',
                        GITHUB_REF='refs/tags/' + TAG, GITHUB_REF_NAME=TAG, GITHUB_WORKFLOW_REF=WORKFLOW_REF,
                        GITHUB_SHA=COMMIT, REVIEWED_COMMIT=COMMIT, RUNNER_TEMP=str(self.root), GITHUB_RUN_ATTEMPT='1',
                        CLI_SHA256=hashlib.sha256(b'buzz-server.pyz').hexdigest(),
                        INSTALLER_SHA256=hashlib.sha256(b'install-buzz-server.py').hexdigest(),
                        CONSENT=f'publish {TAG} at {COMMIT} with public Sigstore metadata')
        (self.stage / 'buzz-server.pyz.sha256').write_text(self.env['CLI_SHA256'] + '  buzz-server.pyz\n')
        self.pr = dict(number=7, user=dict(id=11, login='author'), created_at='2026-10-01T11:00:00Z',
                       merged_at='2026-10-01T12:10:00Z',
                       merge_commit_sha=COMMIT, head=dict(sha=HEAD, ref='release', repo=dict(full_name='fork/buzz-server')),
                       base=dict(ref='main', repo=dict(full_name=REPO)))
        self.approval = dict(user=dict(id=22, login='reviewer'), state='APPROVED', author_association='NONE',
                             commit_id=HEAD, submitted_at='2026-10-01T12:00:00Z')
        self.api = {
            f'commits/{COMMIT}/pulls': [[self.pr]],
            'pulls/7/reviews': [[dict(self.approval, state='CHANGES_REQUESTED', submitted_at='2026-10-01T11:45:00Z')],
                                [self.approval]],
            REVIEWER_PERMISSION: dict(user=self.approval['user'], permission='write'),
            f'git/commits/{HEAD}': dict(tree=dict(sha='c' * 40)),
            f'git/commits/{COMMIT}': dict(tree=dict(sha='c' * 40)),
            PR_RUNS: dict(workflow_runs=[dict(head_sha=HEAD, head_branch='release', event='pull_request',
                                              head_repository=dict(full_name='fork/buzz-server'), pull_requests=[],
                                              created_at='2026-10-01T11:30:00Z', updated_at='2026-10-01T11:58:00Z',
                                              status='completed', conclusion='success')]),
            MAIN_RUNS: dict(workflow_runs=[dict(head_sha=COMMIT, head_branch='main', event='push',
                                                head_repository=dict(full_name=REPO), status='completed', conclusion='success')]),
            'releases?per_page=100': [[dict(tag_name='v0.18.0', draft=False, prerelease=False)]],
            'branches/main': dict(commit=dict(sha=COMMIT)),
            f'git/matching-refs/heads/{TAG}': [],
            f'git/ref/tags/{TAG}': dict(ref='refs/tags/' + TAG, object=dict(type='commit', sha=COMMIT)),
        }

    def authorize(self, changes=None, **env):
        fixtures = {**self.api, **(changes or {})}

        def gh(command, timeout, stderr=None):
            self.assertEqual(command[:2], ['gh', 'api'])
            self.assertEqual(stderr, subprocess.DEVNULL)
            self.assertTrue(command[-1].startswith(f'repos/{REPO}/'))
            data = fixtures[command[-1].removeprefix(f'repos/{REPO}/')]
            if isinstance(data, Exception):
                raise data
            self.assertEqual(command[2:-1], ['--paginate', '--slurp'] if data and isinstance(data, list)
                             and isinstance(data[0], list) else [])
            return json.dumps(data).encode()

        with patch.dict(os.environ, {**self.env, **env}, clear=True), patch.object(subprocess, 'check_output', gh):
            exec(compile(step('- &authorize'), 'release.yml', 'exec'), {})

    def test_only_an_approved_stable_tag_matching_main_and_ci_can_proceed(self):
        self.authorize()
        for key, value in (('GITHUB_EVENT_NAME', 'push'), ('GITHUB_REPOSITORY', 'other/repo'),
                           ('GITHUB_WORKFLOW_REF', WORKFLOW_REF + '-dev'), ('GITHUB_REF_TYPE', 'branch'),
                           ('REVIEWED_COMMIT', HEAD), ('CONSENT', 'publish'), ('CLI_SHA256', 'bad'),
                           ('INSTALLER_SHA256', 'a' * 64 + '\n')):
            with self.subTest(key=key), self.assertRaises(SystemExit):
                self.authorize(**{key: value})
        for tag in ('v0.18.0', 'v0.19.0', 'v01.2.3', 'v1.2.3-rc.1', 'v1.2.3\n'):
            with self.subTest(tag=tag), self.assertRaises(SystemExit):
                self.authorize(GITHUB_REF_NAME=tag, GITHUB_REF=f'refs/tags/{tag}',
                               GITHUB_WORKFLOW_REF=WORKFLOW_REF.replace(TAG, tag),
                               CONSENT=self.env['CONSENT'].replace(TAG, tag))
        for key, response in (
                ('branches/main', dict(commit=dict(sha=HEAD))),
                (f'git/ref/tags/{TAG}', dict(ref='refs/tags/' + TAG, object=dict(type='tag', sha=COMMIT))),
                (f'git/ref/tags/{TAG}', dict(ref='refs/tags/' + TAG, object=dict(type='commit', sha=HEAD))),
                (f'git/matching-refs/heads/{TAG}', [dict(ref='refs/heads/' + TAG)]),
                ('releases?per_page=100', [[], [dict(tag_name=TAG, draft=True, prerelease=False)]]),
                ('releases?per_page=100', [[dict(tag_name='v1.0.0', draft=None, prerelease=False)]]),
                ('releases?per_page=100', [[dict(tag_name='v1.10.0', draft=False, prerelease=False)]])):
            with self.subTest(key=key), self.assertRaises(SystemExit):
                self.authorize({key: response})

    def test_review_authority_comes_from_repository_permission(self):
        # GitHub can show NONE for a reviewer with write access to this repository.
        self.authorize()
        self.authorize({REVIEWER_PERMISSION: dict(user=dict(id=22, login='Reviewer'), permission='admin')})
        member = dict(self.approval, author_association='MEMBER')
        for permission in ('read', 'none'):
            with self.subTest(permission=permission), self.assertRaisesRegex(SystemExit, 'independent approval before merge'):
                self.authorize({'pulls/7/reviews': [[member]],
                                REVIEWER_PERMISSION: dict(user=member['user'], permission=permission)})

    def test_lookup_errors_stop_without_printing_the_account_or_endpoint(self):
        for error in (subprocess.CalledProcessError(1, ['gh', 'api', REVIEWER_PERMISSION]),
                      subprocess.TimeoutExpired(REVIEWER_PERMISSION, 60), OSError(REVIEWER_PERMISSION)):
            output = io.StringIO()
            with self.subTest(error=error), patch('sys.stdout', output), patch('sys.stderr', output):
                with self.assertRaisesRegex(SystemExit, '^Could not read release evidence from GitHub[.]$'):
                    self.authorize({REVIEWER_PERMISSION: error})
                self.assertEqual(output.getvalue(), '')
        for login in ('', None, '../admin', 'reviewer?other', 'reviewer#invalid'):
            with self.subTest(login=login), self.assertRaises(SystemExit):
                self.authorize({'pulls/7/reviews': [[dict(self.approval, user=dict(id=22, login=login))]]})

    def test_permission_must_identify_the_reviewer(self):
        for response in (None, [], {}, dict(user=self.approval['user']), dict(permission='write', user=None),
                         dict(permission='write', user=dict(id=23, login='reviewer')),
                         dict(permission='write', user=dict(id=22.0, login='reviewer')),
                         dict(permission='write', user=dict(id=22, login='other'))):
            with self.subTest(response=response), self.assertRaises(SystemExit):
                self.authorize({REVIEWER_PERMISSION: response})
        for invalid in (0, -1, True, '22'):
            user = dict(id=invalid, login='reviewer')
            with self.subTest(invalid=invalid), self.assertRaises(SystemExit):
                self.authorize({'pulls/7/reviews': [[dict(self.approval, user=user)]],
                                REVIEWER_PERMISSION: dict(user=user, permission='write')})

    def test_review_must_be_independent_current_and_on_the_merged_tree(self):
        for change in (dict(user=self.pr['user']), dict(commit_id=COMMIT), dict(submitted_at='2026-10-01T12:00'),
                       dict(submitted_at='2026-10-01T10:59:59Z'), dict(submitted_at='2026-10-01T12:10:01Z')):
            with self.subTest(change=change), self.assertRaises(SystemExit):
                self.authorize({'pulls/7/reviews': [[dict(self.approval, **change)]]})
        for state in ('DISMISSED', 'CHANGES_REQUESTED'):
            later = dict(self.approval, state=state, submitted_at='2026-10-01T12:01:00Z')
            with self.subTest(state=state), self.assertRaises(SystemExit):
                self.authorize({'pulls/7/reviews': [[self.approval], [later]]})
        with self.assertRaises(SystemExit):
            self.authorize({f'git/commits/{COMMIT}': dict(tree=dict(sha='d' * 40))})
        with self.assertRaises(SystemExit):
            self.authorize({f'commits/{COMMIT}/pulls': [[]]})

    def test_requests_for_changes_must_be_resolved_before_merge(self):
        second = dict(id=33, login='second')
        request = dict(self.approval, user=second, state='CHANGES_REQUESTED', submitted_at='2026-10-01T12:01:00Z')
        approval = dict(self.approval, user=second, submitted_at='2026-10-01T12:08:00Z')
        endpoint = 'collaborators/second/permission'
        access = dict(user=second, permission='write')
        self.authorize({endpoint: access, 'pulls/7/reviews': [[self.approval, request], [approval]]})
        late_request = dict(request, submitted_at='2026-10-01T12:10:01Z')
        with self.assertRaisesRegex(SystemExit, 'independent approval before merge'):
            self.authorize({endpoint: access, 'pulls/7/reviews': [[self.approval], [late_request]]})
        for updates in ([], [dict(approval, state='COMMENTED')], [dict(approval, submitted_at='2026-10-01T12:10:01Z')]):
            with self.subTest(updates=updates), self.assertRaisesRegex(SystemExit, 'independent approval before merge'):
                self.authorize({endpoint: access, 'pulls/7/reviews': [[self.approval], [request, *updates]]})
        with self.assertRaises(SystemExit):
            self.authorize({endpoint: dict(access, permission='unknown'), 'pulls/7/reviews': [[self.approval, request]]})

    def test_preflight_checks_only_the_review_and_tree_with_no_release_inputs(self):
        paths = [f'commits/{COMMIT}/pulls', 'pulls/7/reviews', REVIEWER_PERMISSION,
                 f'git/commits/{HEAD}', f'git/commits/{COMMIT}']

        def gh(command, **kwargs):
            self.assertEqual(command[:2], ['gh', 'api'])
            path = command[-1].removeprefix(f'repos/{REPO}/')
            self.assertEqual(path, paths.pop(0))
            return json.dumps(self.api[path]).encode()

        with patch.dict(os.environ, {}, clear=True), patch.object(subprocess, 'check_output', gh):
            check_review(COMMIT)
            self.assertEqual(paths, [])
            with self.assertRaises(SystemExit):
                check_review('../branches/main')
            paths.extend([f'commits/{COMMIT}/pulls', 'pulls/7/reviews', REVIEWER_PERMISSION])
            self.api[REVIEWER_PERMISSION]['permission'] = 'read'
            with self.assertRaisesRegex(SystemExit, 'independent approval before merge'):
                check_review(COMMIT)
            self.assertEqual(paths, [])

    def test_verify_must_pass_for_both_the_reviewed_head_and_main(self):
        for key in (PR_RUNS, MAIN_RUNS):
            run = self.api[key]['workflow_runs'][0]
            with self.subTest(key=key, missing=True), self.assertRaises(SystemExit):
                self.authorize({key: dict(workflow_runs=[])})
            for change in (dict(head_sha='d' * 40), dict(head_branch='other'), dict(event='workflow_dispatch'),
                           dict(head_repository=dict(full_name='other/buzz-server')), dict(conclusion='skipped')):
                with self.subTest(key=key, change=change), self.assertRaises(SystemExit):
                    self.authorize({key: dict(workflow_runs=[dict(run, **change)])})
            for change in (dict(conclusion='failure'), dict(status='in_progress')):
                with self.subTest(key=key, change=change), self.assertRaises(SystemExit):
                    self.authorize({key: dict(workflow_runs=[dict(run, **change), run])})

    def test_pr_verify_must_match_the_pr_and_finish_before_merge(self):
        run = self.api[PR_RUNS]['workflow_runs'][0]
        self.authorize()  # GitHub can omit the association after deleting the branch.
        self.authorize({PR_RUNS: dict(workflow_runs=[dict(run, pull_requests=[dict(number=7)])])})
        for change in (dict(pull_requests=[dict(number=8)]), dict(created_at='2026-10-01T10:59:59Z'),
                       dict(updated_at='2026-10-01T12:10:01Z')):
            with self.subTest(change=change), self.assertRaises(SystemExit):
                self.authorize({PR_RUNS: dict(workflow_runs=[dict(run, **change)])})

    def test_signing_and_publication_need_a_fresh_dispatch(self):
        with self.assertRaisesRegex(SystemExit, 'fresh approval'):
            self.authorize(GITHUB_RUN_ATTEMPT='2')
        verify = WORKFLOW.split('\n  verify:\n')[1]
        self.assertNotIn('*authorize', verify)
        self.assertNotIn('run_attempt', verify.lower())

    def test_manual_trigger_and_privilege_boundaries(self):
        self.assertEqual(WORKFLOW.split('\non:\n')[1].split('    inputs:')[0], '  workflow_dispatch:\n')
        sign, rest = WORKFLOW.split('\n  sign:\n')[1].split('\n  publish:\n')
        publish, verify = rest.split('\n  verify:\n')
        self.assertEqual(WORKFLOW.count('id-token: write'), 1)
        self.assertIn('id-token: write', sign)
        self.assertEqual(WORKFLOW.count('contents: write'), 1)
        self.assertIn('contents: write', publish)
        for job in (sign, publish):
            self.assertIn('digest-mismatch: error', job)
            self.assertIn('- *authorize\n      - *check_bytes', job)
            self.assertNotIn('checkout@', job)
        for value in (bootstrap.COSIGN_URL, bootstrap.COSIGN_SHA256, str(bootstrap.COSIGN_SIZE)):
            self.assertIn(value, sign)
        self.assertIn('scripts/check_public_release.py', verify)

    def shell(self, marker, *, tools='/usr/bin:/bin'):
        return subprocess.run(['/bin/bash', '-c', step(marker)], cwd=self.stage,
                              env=dict(self.env, PATH=tools), capture_output=True, text=True, timeout=5)

    def test_build_and_handoffs_require_the_reviewed_bytes(self):
        self.assertEqual(self.shell('- &check_bytes').returncode, 0)
        for path in self.stage.iterdir():
            saved = path.read_bytes()
            path.write_bytes(saved + b'x')
            self.assertNotEqual(self.shell('- &check_bytes').returncode, 0)
            path.write_bytes(saved)

    def test_signing_and_publication_use_only_the_named_files_and_identity(self):
        # The shell steps can find only these synthetic commands.
        for name in ('cosign', 'gh'):
            tool = self.root / name
            tool.write_text('#!/bin/bash\nprintf "%s\\n" "$*"\n'
                            'if [[ $1 == sign-blob ]]; then echo synthetic > "$4"; fi\n')
            tool.chmod(0o700)
        sign = '- name: Sign and verify both files under this release identity'
        result = self.shell(sign, tools=str(self.root))
        self.assertEqual(result.returncode, 0, result.stderr)
        expected = []
        for name in ('buzz-server.pyz', 'install-buzz-server.py'):
            expected += [f'sign-blob --yes --bundle {name}.sigstore.json {name}',
                         f'verify-blob --bundle {name}.sigstore.json --certificate-identity https://github.com/{WORKFLOW_REF} '
                         '--certificate-oidc-issuer https://token.actions.githubusercontent.com '
                         f'--certificate-github-workflow-sha {COMMIT} --certificate-github-workflow-trigger workflow_dispatch {name}']
        self.assertEqual(result.stdout.splitlines(), expected)
        self.assertNotEqual(self.shell(sign, tools=str(self.root)).returncode, 0)
        publish = '- name: Publish the exact signed release once'
        result = self.shell(publish, tools=str(self.root))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f'release create {TAG} --repo {REPO} --target {COMMIT} --verify-tag --latest', result.stdout)
        self.assertIn(' --notes-start-tag v0.18.0 --notes ', result.stdout)
        notes = result.stdout.split(' --notes ', 1)[1].split(' --generate-notes ', 1)[0]
        self.assertIn(f'[Install the CLI](https://github.com/{REPO}#install-the-cli)', notes)
        source = f'https://github.com/{REPO}/blob/{COMMIT}/docs/releases.md'
        self.assertIn(f'[Before upgrading]({source}#before-upgrading)', notes)
        self.assertIn(f'[Verify the download]({source}#verify-the-download)', notes)
        self.assertIn('skip `buzz-server update`', notes)
        self.assertIn('`--skip-dependencies`', notes)
        self.assertIn('\n\n### Verification\n\n', notes)
        self.assertEqual(result.stdout.split('--generate-notes ')[1].split(), list(public.FILES))
        (self.stage / 'buzz-server.pyz.sigstore.json').unlink()
        self.assertNotEqual(self.shell(publish, tools=str(self.root)).returncode, 0)

    def test_public_check_matches_every_asset_including_bundles_and_checksum(self):
        assets = []
        replies = {}
        for name in public.FILES:
            data = name.encode()
            (self.stage / name).write_bytes(data)
            url = f'https://github.com/{REPO}/releases/download/{TAG}/{name}'
            assets.append(dict(name=name, state='uploaded', browser_download_url=url, size=len(data),
                               digest='sha256:' + hashlib.sha256(data).hexdigest()))
            replies[url] = data
        api = f'https://api.github.com/repos/{REPO}'
        replies[f'{api}/git/ref/tags/{TAG}'] = json.dumps(self.api[f'git/ref/tags/{TAG}']).encode()
        release = dict(tag_name=TAG, target_commitish=COMMIT, draft=False, prerelease=False, assets=assets)
        replies[api + '/releases/latest'] = json.dumps(release).encode()
        with patch.object(public, 'fetch', side_effect=lambda url, limit: replies[url]), patch('builtins.print'):
            public.compare(TAG, COMMIT, self.stage)
            for asset in assets:
                url = asset['browser_download_url']
                with patch.dict(replies, {url: b'changed'}), self.assertRaises(SystemExit):
                    public.compare(TAG, COMMIT, self.stage)
            for changes in (dict(target_commitish=HEAD), dict(prerelease=True), dict(assets=assets[:-1])):
                replies[api + '/releases/latest'] = json.dumps(dict(release, **changes)).encode()
                with self.assertRaises(SystemExit):
                    public.compare(TAG, COMMIT, self.stage)

    def test_postpublication_install_checks_the_active_bytes_and_standard_launcher(self):
        url = f'https://raw.githubusercontent.com/{REPO}/main/buzz_server/bootstrap.py'
        command = f"fixture {url} {self.env['INSTALLER_SHA256']}"
        (self.root / 'README.md').write_text(f'```bash\n{command}\n```\n')

        def run(args, *, cwd, env, **kw):
            self.assertEqual(env, dict(HOME=str(cwd), PATH='/usr/bin:/bin', LANG='C.UTF-8'))
            if args[0] == '/bin/bash':
                self.assertEqual(args[-1], command + ' --json --skip-dependencies')
                self.assertEqual(list(cwd.iterdir()), [])
                path = cwd / '.local/buzz-server-cli/active/app.pyz'
                path.parent.mkdir(parents=True)
                path.write_bytes(b'buzz-server.pyz')
                out = json.dumps(dict(schema_version=1, operation='install', ok=True, data=dict(version=TAG[1:]))).encode()
            else:
                self.assertEqual(args, [cwd / '.local/bin/buzz-server', '--version'])
                out = b'1.2.3\n'
            return subprocess.CompletedProcess(args, 0, out, b'')

        with (patch.object(public, 'SOURCE', self.root), patch.object(subprocess, 'run', side_effect=run) as calls,
              patch('builtins.print')):
            public.install(TAG, self.stage)
            self.assertEqual(calls.call_count, 2)
            (self.stage / 'buzz-server.pyz').write_bytes(b'changed')
            with self.assertRaises(SystemExit):
                public.install(TAG, self.stage)
            self.assertEqual(calls.call_count, 3)
