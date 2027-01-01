"""Synthetic anonymous downloads and a local stand-in for the Cosign process.

This models the input bindings, never cryptography. The separate public
compatibility trial uses the actual pinned Cosign binary and a signed blob.
"""
import hashlib
import json


CLI = 'buzz-server.pyz'
INSTALLER = 'install-buzz-server.py'
REVISION = '1a' * 20
BASE = 'https://github.com/j2-ms/buzz-server/'
API = 'https://api.github.com/repos/j2-ms/buzz-server/'
VERIFIER_URL = 'https://github.com/sigstore/cosign/releases/download/v3.1.7/cosign-linux-amd64'
VERIFIER = b'''#!/usr/bin/python3 -I
import hashlib, json, os, sys
from pathlib import Path

path = Path(sys.argv[-1])
proof = json.loads(Path(sys.argv[3]).read_bytes())
expected = ['verify-blob', '--bundle', str(path) + '.sigstore.json',
            '--certificate-identity', proof['workflow'],
            '--certificate-oidc-issuer', 'https://token.actions.githubusercontent.com',
            '--certificate-github-workflow-sha', proof['revision'],
            '--certificate-github-workflow-trigger', 'workflow_dispatch', str(path)]
print('private-verifier-output', file=sys.stderr)
if (expected != sys.argv[1:] or proof['digest'] != hashlib.sha256(path.read_bytes()).hexdigest()
        or Path.home() != Path.cwd() or os.getenv('GH_TOKEN') or os.getenv('HTTPS_PROXY')):
    sys.exit(1)
'''


def digest(data):
    return hashlib.sha256(data).hexdigest()


class SignedRelease:
    def __init__(self, payload, number='1.0.0', installer=b'synthetic installer'):
        tag = 'v' + number
        self.number = number
        self.url = BASE + 'releases/download/' + tag + '/'
        self.tag_url = API + 'git/ref/tags/' + tag
        self.ref = dict(ref='refs/tags/' + tag, object=dict(type='commit', sha=REVISION))
        self.files = {CLI: payload, INSTALLER: installer}
        for name in (INSTALLER, CLI):
            self.files[name + '.sigstore.json'] = json.dumps(dict(
                workflow=BASE + '.github/workflows/release.yml@refs/tags/' + tag,
                revision=REVISION, digest=digest(self.files[name]))).encode()
        self.metadata = dict(draft=False, prerelease=False, tag_name=tag, target_commitish=REVISION,
                             assets=[dict(name=name, id=index, size=len(data), digest='sha256:' + digest(data),
                                          browser_download_url=self.url + name)
                                     for index, (name, data) in enumerate(self.files.items(), 42)])
        self.tool = VERIFIER
        self.requests = []
        self.tools = []

    def fetch(self, url, target, limit):
        self.requests.append(url)
        if url == API + 'releases/latest':
            data = json.dumps(self.metadata).encode()
        elif url == self.tag_url:
            data = json.dumps(self.ref).encode()
        elif url == VERIFIER_URL:
            self.tools.append(target)
            data = self.tool
        else:
            assert url.startswith(self.url)
            data = self.files[url.removeprefix(self.url)]
        assert len(data) <= limit
        with target.open('xb') as stream:
            stream.write(data)

    @staticmethod
    def pin(module):
        module.COSIGN_SIZE = len(VERIFIER)
        module.COSIGN_SHA256 = digest(VERIFIER)

    @staticmethod
    def pins():
        return f'\nCOSIGN_SIZE = {len(VERIFIER)}\nCOSIGN_SHA256 = {digest(VERIFIER)!r}\n'

    def stage(self, root):
        """Publish fixture files and return the two pins for a disposable copy."""
        (root / 'metadata.json').write_text(json.dumps(self.metadata))
        (root / 'tag.json').write_text(json.dumps(self.ref))
        (root / 'cosign').write_bytes(self.tool)
        for name, data in self.files.items():
            (root / name).write_bytes(data)
        return self.pins()
