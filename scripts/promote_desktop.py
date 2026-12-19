"""Advance the Desktop Git install branch from a full checkout of main in CI."""
import json
import re
import subprocess
import sys


NUMBER = r'(0|[1-9][0-9]*)'
TAG = re.compile(rf'desktop-v{NUMBER}\.{NUMBER}\.{NUMBER}')
BRANCH = 'refs/heads/desktop'


def git(*args):
    return subprocess.check_output(['git', *args], text=True).strip()


def require_ancestor(older, newer, reason):
    if subprocess.run(['git', 'merge-base', '--is-ancestor', older, newer]).returncode:
        raise SystemExit(reason)


def version(tag):
    match = TAG.fullmatch(tag)
    if not match:
        raise SystemExit('Expected a stable desktop-vX.Y.Z tag.')
    return tuple(map(int, match.groups()))


def promote(tag, sha, runs):
    candidate = version(tag)
    if git('rev-parse', '--verify', f'refs/tags/{tag}^{{commit}}') != sha:
        raise SystemExit('Release tag does not match the push commit.')
    require_ancestor(sha, 'refs/remotes/origin/main', 'Release commit must be on main.')

    expected = dict(path='.github/workflows/verify.yml', event='push', head_branch='main',
                    head_sha=sha, status='completed', conclusion='success')
    if not runs or not expected.items() <= runs[0].items():
        raise SystemExit('Require a successful Verify push run for this exact main commit.')

    current = git('ls-remote', '--refs', 'origin', BRANCH)
    if current:
        previous = current.split()[0]
        if previous == sha:
            print('Desktop already points to this commit.')
            return
        require_ancestor(previous, sha, 'Desktop cannot fast-forward to this commit.')
        tags = git('tag', '--points-at', previous, '--list', 'desktop-v*').splitlines()
        stable = [version(name) for name in tags if TAG.fullmatch(name)]
        if not stable or candidate <= max(stable):
            raise SystemExit('Require a newer version and a tagged Desktop branch tip.')

    try:
        git('push', 'origin', f'{sha}:{BRANCH}')
    except subprocess.CalledProcessError:
        raise SystemExit('Push failed. Check the remote desktop ref and Git diagnostics before retrying.') from None
    if git('ls-remote', '--refs', 'origin', BRANCH) != f'{sha}\t{BRANCH}':
        raise SystemExit('Desktop branch verification failed.')
    print(f'{tag}: desktop now points to {sha}.')


if __name__ == '__main__':
    promote(sys.argv[1], sys.argv[2], json.load(sys.stdin)['workflow_runs'])
