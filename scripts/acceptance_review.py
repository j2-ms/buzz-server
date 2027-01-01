"""Exercise the release review check with a read-only Actions token on a disposable runner."""
import itertools
import os
from pathlib import Path
import sys
import textwrap


WORKFLOW = (Path(__file__).resolve().parents[1] / '.github/workflows/release.yml').read_text()


def step(marker, workflow=WORKFLOW):
    """Use the workflow body itself without a YAML dependency."""
    lines = workflow.split(marker + '\n', 1)[1].split('        run: |\n', 1)[1].splitlines()
    body = itertools.takewhile(lambda line: not line or line.startswith('          '), lines)
    return textwrap.dedent('\n'.join(body))


def check_review(commit):
    """Use the exact review guard, stopping before any dispatch-specific code."""
    definitions, boundary, _ = step('- &authorize').partition("tag, commit = env['GITHUB_REF_NAME'], env['GITHUB_SHA']")
    if not boundary:
        raise SystemExit('Cannot isolate the review check in release.yml.')
    scope = {}
    exec(compile(definitions, 'release.yml', 'exec'), scope)
    scope['reviewed_merge'](commit)


if __name__ == '__main__':
    if (sys.argv[1:] != ['--disposable'] or sys.platform != 'linux' or os.getuid() == 0
            or os.getenv('GITHUB_REPOSITORY') != 'j2-ms/buzz-server'
            or os.getenv('GITHUB_EVENT_NAME') not in ('pull_request', 'push') or not os.getenv('GH_TOKEN')):
        raise SystemExit('Run only in the read-only Verify job.')
    check_review(os.environ['REVIEW_COMMIT'])
    print('Verified independent approval on the final PR commit and the matching merged tree.')
