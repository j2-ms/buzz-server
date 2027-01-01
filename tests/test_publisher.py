"""Fail closed on publication mistakes, before execution or activation."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from buzz_server import bootstrap, cli, release
from fixture_release import CLI, INSTALLER, REVISION, SignedRelease, VERIFIER, digest


class PublisherTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='buzz-publisher-')))
        self.home = root
        self.prefix = root / '.local/buzz-server-cli'
        self.state = root / '.local/share/buzz-server'
        self.units = root / '.config/systemd/user'
        self.enterContext(patch.dict(os.environ, HOME=str(root), GH_TOKEN='synthetic', HTTPS_PROXY='synthetic'))
        self.enterContext(patch.object(bootstrap, 'COSIGN_SIZE', len(VERIFIER)))
        self.enterContext(patch.object(bootstrap, 'COSIGN_SHA256', digest(VERIFIER)))
        self.source = Path(__file__).resolve().parents[1]
        self.archive = root / 'next.pyz'
        release.build(self.source, self.archive, '1.1.0')

    def signed(self):
        return SignedRelease(self.archive.read_bytes(), '1.1.0')

    @staticmethod
    def change(signed, name, data):
        # Simulate matching, updated GitHub metadata. Digests alone would pass.
        signed.files[name] = data
        asset = next(item for item in signed.metadata['assets'] if item['name'] == name)
        asset.update(digest='sha256:' + digest(data), size=len(data))

    def bad_releases(self):
        for name in (INSTALLER, CLI):
            bundle = name + bootstrap.BUNDLE
            for field, value in (('workflow', 'https://github.com/another/publisher'),
                                 ('revision', '2' * 40), ('digest', '3' * 64)):
                signed = self.signed()
                proof = json.loads(signed.files[bundle])
                proof[field] = value
                self.change(signed, bundle, json.dumps(proof).encode())
                yield f'{name} wrong {field}', signed
            signed = self.signed()
            signed.metadata['assets'] = [item for item in signed.metadata['assets'] if item['name'] != bundle]
            yield f'{name} missing evidence', signed
            signed = self.signed()
            self.change(signed, name, b'!' + signed.files[name][1:])
            yield f'{name} changed artifact', signed
            signed = self.signed()
            signed.files[bundle] = signed.files[bundle][:-1]
            yield f'{name} interrupted bundle', signed
        signed = self.signed()
        signed.ref['object']['sha'] = 'e' * 40
        yield 'tag moved', signed
        signed = self.signed()
        signed.metadata['target_commitish'] = signed.ref['object']['sha'] = 'e' * 40
        yield 'different commit and tag', signed
        signed = self.signed()
        signed.tool = b'!' + VERIFIER[1:]
        yield 'tampered verifier', signed
        signed = self.signed()
        signed.tool = VERIFIER[:-1]
        yield 'interrupted verifier', signed

    def refusal(self, signed, operation):
        out, err = io.StringIO(), io.StringIO()
        with (patch.object(bootstrap, 'fetch', side_effect=signed.fetch),
              contextlib.redirect_stdout(out), contextlib.redirect_stderr(err)):
            if operation == 'install':
                code = bootstrap.main(['--json', '--skip-dependencies'])
            else:
                code = cli.main(['--json', 'update', '--prefix', str(self.prefix)])
        self.assertEqual((code, out.getvalue()), (1, ''))
        reply = json.loads(err.getvalue())
        self.assertEqual((reply['schema_version'], reply['operation'], reply['ok']), (1, operation, False))
        self.assertEqual(reply['error']['code'], 'release_refused')
        self.assertIn('publisher', reply['error']['message'])
        self.assertNotIn('private-verifier-output', err.getvalue())
        self.assertFalse(list(self.home.glob('.buzz-verify-*')))
        self.assertFalse(any(path.parent.exists() for path in signed.tools))

    def test_unverified_installer_and_payload_never_run(self):
        run = subprocess.run
        def only_verifier(command, **kwargs):
            self.assertEqual(Path(command[0]).name, 'cosign')
            self.assertEqual(Path(command[0]).read_bytes(), VERIFIER)
            self.assertEqual(command[1], 'verify-blob')
            return run(command, **kwargs)
        for problem, signed in self.bad_releases():
            with self.subTest(problem=problem), patch.object(subprocess, 'run', side_effect=only_verifier):
                self.refusal(signed, 'install')
                self.assertFalse(self.prefix.exists())
                self.assertFalse(self.state.exists())

    def test_rejected_updates_leave_the_old_cli_and_state_usable(self):
        old = self.home / 'old.pyz'
        release.build(self.source, old, '1.0.0')
        release.install(old, self.prefix, self.state, self.units)
        release.set_auto(self.prefix, False)
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        retained = self.state / 'retained'
        retained.write_bytes(b'synthetic')
        before = (self.prefix / 'installation.json').read_bytes()
        active = (self.prefix / 'active').readlink()
        for problem, signed in self.bad_releases():
            with (self.subTest(problem=problem), patch.object(release, '_install') as activate,
                  patch.object(release, 'Systemd') as manager):
                self.refusal(signed, 'update')
                activate.assert_not_called()
                manager.assert_not_called()
                self.assertEqual((self.prefix / 'installation.json').read_bytes(), before)
                self.assertEqual((self.prefix / 'active').readlink(), active)
                self.assertEqual(retained.read_bytes(), b'synthetic')
        launcher = self.home / '.local/bin/buzz-server'
        self.assertEqual(subprocess.check_output([launcher, '--version'], timeout=5), b'1.0.0\n')
        signed = self.signed()
        with patch.object(bootstrap, 'fetch', side_effect=signed.fetch):
            result = release.update(self.prefix)
        self.assertFalse(result['auto_update'] or result['workers_restarted'])
        self.assertEqual(subprocess.check_output([launcher, '--version'], timeout=5), b'1.1.0\n')
        self.assertEqual(retained.read_bytes(), b'synthetic')
        self.assertFalse(list(self.home.glob('.buzz-verify-*')))
        self.assertEqual(len(signed.tools), 1)
        self.assertFalse(signed.tools[0].parent.exists())

    def test_verifier_never_runs_under_an_untrusted_home_or_temporary_parent(self):
        unsafe = self.home / 'shared'
        unsafe.mkdir()
        unsafe.chmod(0o777)
        child = unsafe / 'login'
        child.mkdir(mode=0o700)
        link = self.home / 'linked'
        link.symlink_to(child)
        for home in (unsafe, child, link, Path('relative')):
            signed = self.signed()
            with self.subTest(home=home), patch.dict(os.environ, HOME=str(home), TMPDIR=str(unsafe)):
                with patch.object(subprocess, 'run', side_effect=subprocess.TimeoutExpired('fixture', 90)):
                    self.refusal(signed, 'install')
            self.assertEqual(len(signed.tools), 1)
            stage = signed.tools[0].parent.parent
            self.assertEqual(stage.parent, Path('/tmp'))
            self.assertTrue(stage.name.startswith('buzz-first-install-'))
            self.assertFalse(stage.exists())

    def test_signature_requires_the_reviewed_commit_and_unique_fixed_assets(self):
        for rev in (None, 'main', REVISION[:7], REVISION.upper(), REVISION + '\n'):
            with self.subTest(rev=rev), self.assertRaises(bootstrap.Refused):
                bootstrap.candidate(dict(self.signed().metadata, target_commitish=rev))
        for index in range(4):
            for change in (dict(id=True), dict(size=0), dict(size=bootstrap.MAX_SIZE + 1),
                           dict(digest='invalid'), dict(browser_download_url='https://example.invalid/')):
                signed = self.signed()
                signed.metadata['assets'][index].update(change)
                with self.subTest(index=index, change=change), self.assertRaises(bootstrap.Refused):
                    bootstrap.candidate(signed.metadata)
            signed = self.signed()
            signed.metadata['assets'].append(signed.metadata['assets'][index])
            with self.assertRaises(bootstrap.Refused):
                bootstrap.candidate(signed.metadata)

    def test_unsigned_v018_is_refused_even_with_the_original_published_files(self):
        # These are the exact public assets that the transitional README once accepted.
        metadata = dict(tag_name='v0.18.0', target_commitish='4b0703aa67799eb1334723f0f85b8a62c03fc779',
                        draft=False, prerelease=False, assets=[
            dict(name=CLI, id=955113043, size=1161870,
                 digest='sha256:880a42864a652a251b51a5b25fdd48c1ef32befe7f96a3dafb5b2d7a8a22fd06'),
            dict(name=CLI + '.sha256', id=955113045, size=82,
                 digest='sha256:b46f8bc6ab4a25d394e7952c032addb84ed64b34ee285491fced116ce28cc787'),
            dict(name=INSTALLER, id=955113052, size=14922,
                 digest='sha256:4fee752b474904a9b24743b7871884620086dc52530b03ecba52d0e2ab31cedf'),
        ])
        out, err = io.StringIO(), io.StringIO()
        with (patch.object(bootstrap, 'document', return_value=metadata),
              patch.object(bootstrap, 'acquire') as acquire, patch.object(subprocess, 'run') as execute,
              contextlib.redirect_stdout(out), contextlib.redirect_stderr(err)):
            self.assertEqual(bootstrap.main(['--json', '--skip-dependencies']), 1)
        self.assertEqual(out.getvalue(), '')
        error = json.loads(err.getvalue())['error']
        self.assertEqual(error['code'], 'release_refused')
        self.assertIn('publisher', error['message'])
        acquire.assert_not_called()
        execute.assert_not_called()
        self.assertFalse(self.prefix.exists() or self.state.exists())
        with self.assertRaises(release.Error) as rejected:
            release.candidate(metadata, '0.17.0')
        self.assertEqual(rejected.exception.code, 'release_refused')

    def test_verifier_timeout_is_sanitized_and_cleans_up(self):
        signed = self.signed()
        with patch.object(subprocess, 'run', side_effect=subprocess.TimeoutExpired('private-verifier-output', 90)):
            self.refusal(signed, 'install')
