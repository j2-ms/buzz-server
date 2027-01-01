"""After publication, compare public assets and try the reviewed README on a disposable runner."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile


SOURCE = Path(__file__).resolve().parents[1]
REPO = 'j2-ms/buzz-server'
FILES = ('buzz-server.pyz', 'buzz-server.pyz.sha256', 'install-buzz-server.py',
         'buzz-server.pyz.sigstore.json', 'install-buzz-server.py.sigstore.json')


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def fetch(url, limit):
    result = subprocess.run(['/usr/bin/curl', '-qfsSL', '--proto', '=https', '--proto-redir', '=https',
                             '--max-redirs', '4', '--max-time', '90', '--max-filesize', str(limit), url],
                            env={'PATH': '/usr/bin:/bin'}, stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=100)
    require(result.returncode == 0 and 0 < len(result.stdout) <= limit,
            'Anonymous download failed. Check GitHub availability and release visibility.')
    return result.stdout


def compare(tag, commit, stage):
    api = f'https://api.github.com/repos/{REPO}'
    ref = json.loads(fetch(f'{api}/git/ref/tags/{tag}', 1 << 20))
    require(ref['ref'] == f'refs/tags/{tag}' and ref['object']['type'] == 'commit' and ref['object']['sha'] == commit,
            'The public tag differs from the reviewed commit.')
    release = json.loads(fetch(f'{api}/releases/latest', 1 << 20))
    require(release['tag_name'] == tag and release['target_commitish'] == commit
            and release['draft'] is False and release['prerelease'] is False,
            'GitHub Latest does not confirm publication. Inspect the release before taking action.')
    require(sorted(a['name'] for a in release['assets']) == sorted(FILES), 'The public asset list changed.')
    for asset in release['assets']:
        name = asset['name']
        expected = (stage / name).read_bytes()
        url = f'https://github.com/{REPO}/releases/download/{tag}/{name}'
        require(asset['state'] == 'uploaded' and asset['browser_download_url'] == url
                and type(asset['size']) is int and asset['size'] == len(expected)
                and asset['digest'] == 'sha256:' + hashlib.sha256(expected).hexdigest(),
                f'GitHub metadata differs for {name}.')
        require(fetch(url, len(expected)) == expected, f'Public bytes differ for {name}.')
        print('Verified public download of', name)


def install(tag, stage):
    # The reviewed checkout supplies the command. Never run text from a release or the API.
    command = (SOURCE / 'README.md').read_text().split('```bash\n', 1)[1].split('\n```', 1)[0]
    require(f'https://raw.githubusercontent.com/{REPO}/main/buzz_server/bootstrap.py' in command
            and hashlib.sha256((stage / 'install-buzz-server.py').read_bytes()).hexdigest() in command,
            'The README does not pin this installer.')
    with tempfile.TemporaryDirectory(prefix='buzz-public-check-') as directory:
        home = Path(directory)
        env = dict(HOME=directory, PATH='/usr/bin:/bin', LANG='C.UTF-8')
        result = subprocess.run(['/bin/bash', '-ec', command + ' --json --skip-dependencies'],
                                cwd=home, env=env, capture_output=True, stdin=subprocess.DEVNULL, timeout=360)
        require(result.returncode == 0 and not result.stderr, 'Fresh installation failed. Check public verification.')
        reply = json.loads(result.stdout)
        number = tag[1:]
        require(reply['schema_version'] == 1 and reply['operation'] == 'install' and reply['ok'] is True
                and reply['data']['version'] == number, 'The installer did not confirm the published version.')
        require((home / '.local/buzz-server-cli/active/app.pyz').read_bytes() == (stage / 'buzz-server.pyz').read_bytes(),
                'The active CLI differs from the signed file.')
        version = subprocess.run([home / '.local/bin/buzz-server', '--version'], cwd=home, env=env,
                                 capture_output=True, stdin=subprocess.DEVNULL, timeout=15)
        require((version.returncode, version.stdout, version.stderr) == (0, (number + '\n').encode(), b''),
                'The standard launcher did not confirm the installed version.')
        print('Verified clean public installation and launcher for', tag)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('tag')
    parser.add_argument('commit')
    parser.add_argument('stage', type=Path, help='Exact files from the signing job')
    args = parser.parse_args()
    require(os.getuid() != 0 and re.fullmatch(r'v[0-9]+\.[0-9]+\.[0-9]+', args.tag)
            and re.fullmatch('[0-9a-f]{40}', args.commit), 'Use a non-root runner and the approved version and revision.')
    compare(args.tag, args.commit, args.stage)
    install(args.tag, args.stage)
