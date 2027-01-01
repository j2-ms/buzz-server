#!/usr/bin/python3 -I
"""Standalone installer and the operator CLI's public release verification.

Publish unchanged as install-buzz-server.py. Use only the standard library
here: no operator or downloaded Python may be imported before verification.
"""
import argparse
import ast
import contextlib
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import re
import ssl
import stat
import subprocess
import sys
import tempfile
import time
from typing import NamedTuple
import urllib.parse
import urllib.request
import zipfile

__version__ = '0.18.0'
REPO = 'repos/j2-ms/buzz-server'
ASSET = 'buzz-server.pyz'
INSTALLER = 'install-buzz-server.py'
BUNDLE = '.sigstore.json'
COSIGN_URL = 'https://github.com/sigstore/cosign/releases/download/v3.1.7/cosign-linux-amd64'
COSIGN_SIZE = 147611357
COSIGN_SHA256 = '51c91de4d1a42872db0067b48518175e8cb08f6c1d53c21bdc8cb1c552f53afe'
MAX_SIZE = 8 * 1024 * 1024
SYSTEM_PATH = '/usr/local/bin:/usr/bin:/bin'
MESSAGE = ('Could not verify the stable Buzz Server release. Check access to GitHub and retry. '
           'If this continues, check the project README for the current install command.')
PUBLISHER = ('Could not verify the Buzz Server publisher. Check access to GitHub and Sigstore, '
             'free space and the current install command in the project README. '
             'If the problem persists, contact the maintainer before installing.')
INCOMPLETE = ('Installation did not finish. Buzz Server may already be installed. '
              'Retry the same command to finish; keep the same prefix and directories.')


class Refused(Exception):
    pass


def version(tag):
    if not isinstance(tag, str) or not re.fullmatch(r'v(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})', tag):
        raise Refused(MESSAGE)
    return tag[1:]


class Asset(NamedTuple):
    name: str
    id: int
    size: int
    digest: str


class Candidate(NamedTuple):
    version: str
    revision: str
    cli: Asset
    installer: Asset
    signatures: tuple[Asset, ...]


def asset(metadata, number, name, limit):
    assets = metadata.get('assets')
    if not isinstance(assets, list):
        denied()
    matches = [a for a in assets if isinstance(a, dict) and a.get('name') == name]
    if len(matches) != 1:
        raise Refused(PUBLISHER)
    a = matches[0]
    if (type(a.get('id')) is not int or not 0 < a['id'] < 10**18 or
            type(a.get('size')) is not int or not 0 < a['size'] <= limit or
            not isinstance(a.get('digest'), str) or not re.fullmatch(r'sha256:[0-9a-f]{64}', a['digest']) or
            ('browser_download_url' in a and a['browser_download_url'] != asset_url(number, name))):
        denied()
    return Asset(name, a['id'], a['size'], a['digest'][7:])


# Until the first signed release, the reviewed README authorizes just this
# published pair for initial installation. Never consulted by the updater.
BRIDGE = Candidate('0.18.0', '4b0703aa67799eb1334723f0f85b8a62c03fc779',
                   Asset(ASSET, 955113043, 1161870, '880a42864a652a251b51a5b25fdd48c1ef32befe7f96a3dafb5b2d7a8a22fd06'),
                   Asset(INSTALLER, 955113052, 14922, '4fee752b474904a9b24743b7871884620086dc52530b03ecba52d0e2ab31cedf'),
                   ())


def candidate(metadata, *, first_install=False):
    if not isinstance(metadata, dict) or metadata.get('draft') is not False or metadata.get('prerelease') is not False:
        denied()
    number = version(metadata.get('tag_name'))
    revision = metadata.get('target_commitish')
    if not isinstance(revision, str) or not re.fullmatch(r'[0-9a-f]{40}', revision):
        raise Refused(PUBLISHER)
    cli = asset(metadata, number, ASSET, MAX_SIZE)
    installer = asset(metadata, number, INSTALLER, 256 * 1024)
    if (first_install and __version__ == BRIDGE.version and
            Candidate(number, revision, cli, installer, ()) == BRIDGE and
            not any(isinstance(item, dict) and item.get('name') in (INSTALLER + BUNDLE, ASSET + BUNDLE)
                    for item in metadata['assets'])):
        return BRIDGE
    signatures = tuple(asset(metadata, number, name + BUNDLE, 1024 * 1024) for name in (INSTALLER, ASSET))
    if len({a.id for a in (cli, installer, *signatures)}) != 4:
        denied()
    return Candidate(number, revision, cli, installer, signatures)


def styled():
    return ('NO_COLOR' not in os.environ and os.environ.get('TERM', '').lower() not in ('', 'dumb', 'unknown')
            and sys.stderr.isatty() and sys.stdout.isatty())


def progress(message):
    if styled():
        message = '\033[1;36m... ' + message + '\033[0m'
    print(message, file=sys.stderr, flush=True)


def environment(home, *, interactive=False):
    # Payload execution inherits no credentials, proxies, loader or config overrides.
    result = dict(HOME=str(home), PATH=SYSTEM_PATH, LANG='C.UTF-8')
    if interactive and styled():
        # Pass only the decision. Never forward an ambient terminal name.
        result['TERM'] = 'ansi'
    return result


def denied():
    raise Refused(MESSAGE)


REQUEST_SECONDS = 30
MAX_REDIRECTS = 4
API_URL = 'https://api.github.com/' + REPO + '/releases/latest'


TAG_URL = 'https://api.github.com/' + REPO + '/git/ref/tags/'
DOWNLOAD = 'https://github.com/' + REPO.removeprefix('repos/') + '/releases/download/'
NAMES = (ASSET, INSTALLER, ASSET + BUNDLE, INSTALLER + BUNDLE)


def asset_url(number, name):
    version('v' + number)
    if name not in NAMES:
        denied()
    return DOWNLOAD + 'v' + number + '/' + name


def tag_url(number):
    version('v' + number)
    return TAG_URL + 'v' + number


def request_seconds(url):
    return 180 if url == COSIGN_URL else REQUEST_SECONDS


def destination(url, hosts):
    try:
        parsed = urllib.parse.urlsplit(url)
        if (parsed.scheme != 'https' or parsed.hostname not in hosts or
                parsed.port not in (None, 443) or parsed.username is not None or
                parsed.password is not None or parsed.fragment or
                any(ord(c) <= 32 or ord(c) == 127 for c in url) or '\\' in url):
            denied()
    except ValueError:
        denied()


class Redirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, hosts, deadline):
        super().__init__()
        self.hosts, self.deadline, self.count = hosts, deadline, 0

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self.count += 1
        if self.count > MAX_REDIRECTS or time.monotonic() >= self.deadline:
            denied()
        destination(newurl, self.hosts)
        return super().redirect_request(req, fp, code, msg, headers, newurl)

    def http_error_302(self, req, fp, code, msg, headers):
        # urllib's default handler drains redirect bodies with an unbounded read.
        # Close instead; each hop is validated before opening the next socket.
        try:
            location = headers.get('Location')
            if (not isinstance(location, str) or not location or
                    any(ord(c) <= 32 or ord(c) == 127 for c in location) or '\\' in location):
                denied()
            newurl = urllib.parse.urljoin(req.full_url, location)
            redirected = self.redirect_request(req, fp, code, msg, headers, newurl)
        finally:
            fp.close()
        return self.parent.open(redirected, timeout=min(10, self.deadline - time.monotonic()))

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


def transfer(url, target, limit):
    # No proxy discovery, netrc, client certs, auth handler or ambient TLS roots.
    api = url == API_URL or url.startswith(TAG_URL)
    hosts = ('api.github.com',) if api else ('github.com', 'release-assets.githubusercontent.com')
    destination(url, hosts)
    deadline = time.monotonic() + request_seconds(url)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cafile='/etc/ssl/certs/ca-certificates.crt')
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                        Redirect(hosts, deadline),
                                        urllib.request.HTTPSHandler(context=context))
    request = urllib.request.Request(url, headers={'Accept': 'application/vnd.github+json' if api else 'application/octet-stream',
                                                  'Cache-Control': 'no-store', 'User-Agent': 'buzz-server'})
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as output, opener.open(request, timeout=10) as response:
        destination(response.geturl(), hosts)
        if response.status != 200 or response.headers.get('Content-Encoding', 'identity') != 'identity':
            denied()
        total = 0
        while True:
            if time.monotonic() >= deadline:
                denied()
            block = response.read1(min(65536, limit + 1 - total))
            if not block:
                break
            total += len(block)
            if total > limit:
                denied()
            output.write(block)


def transfer_child(url, target, limit):
    try:
        os.environ.clear()
        os.environ.update(PATH='/usr/local/bin:/usr/bin:/bin', LANG='C.UTF-8')
        transfer(url, target, limit)
    except BaseException:
        # Never expose urllib errors, signed redirect queries or remote bodies.
        os._exit(1)


def fetch(url, target, limit):
    # Only product-constructed initial URLs; redirects have their own boundary.
    if url.startswith(TAG_URL):
        version(url.removeprefix(TAG_URL))
    elif url not in (API_URL, COSIGN_URL):
        tag, _, name = url.removeprefix(DOWNLOAD).partition('/')
        if asset_url(version(tag), name) != url:
            denied()
    # A process watchdog also bounds DNS, TLS, header reads and redirect bodies,
    # which a socket timeout or read-loop deadline alone cannot bound in total.
    child = multiprocessing.get_context('fork').Process(target=transfer_child, args=(url, target, limit))
    try:
        child.start()
        child.join(request_seconds(url))
        if child.is_alive() or child.exitcode != 0:
            denied()
    except (OSError, ValueError):
        denied()
    finally:
        if child.pid is not None:
            if child.is_alive():
                child.kill()
            child.join()
            child.close()


def document(url, path):
    fetch(url, path, 1024 * 1024)
    try:
        return json.loads(path.read_bytes())
    except (ValueError, RecursionError):
        denied()


def check_file(path, size, digest):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size != size:
        denied()
    with path.open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != digest:
            denied()


def verifier_parent(private):
    # Prefer the login's executable filesystem on hosts with noexec /tmp.
    # An unsafe HOME must never let another account replace the checked tool.
    home = Path.home()
    if not home.is_absolute() or '..' in home.parts:
        return private
    try:
        for path in (*reversed(home.parents), home):
            info = path.lstat()
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, os.getuid()) or
                    info.st_mode & 0o022 and not (info.st_uid == 0 and info.st_mode & stat.S_ISVTX)):
                return private
        return home if info.st_uid == os.getuid() else private
    except OSError:
        return private


def verifier(directory):
    tool = directory / 'cosign'
    fetch(COSIGN_URL, tool, COSIGN_SIZE)
    check_file(tool, COSIGN_SIZE, COSIGN_SHA256)
    tool.chmod(0o700)
    return tool


def verify_signature(tool, path, number, revision):
    # Exact workflow, event, numeric tag and reviewed commit, for this blob.
    # Keep Sigstore roots, caches, credentials and diagnostics out of the login.
    identity = 'https://github.com/' + REPO.removeprefix('repos/') + '/.github/workflows/release.yml@refs/tags/v' + number
    command = [str(tool), 'verify-blob', '--bundle', str(path) + BUNDLE,
               '--certificate-identity', identity,
               '--certificate-oidc-issuer', 'https://token.actions.githubusercontent.com',
               '--certificate-github-workflow-sha', revision,
               '--certificate-github-workflow-trigger', 'workflow_dispatch', str(path)]
    try:
        subprocess.run(command, check=True, timeout=90, cwd=tool.parent,
                       env=dict(HOME=str(tool.parent), TMPDIR=str(tool.parent), PATH='/usr/bin:/bin', LANG='C.UTF-8'),
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        raise Refused(PUBLISHER) from None


def acquire(directory, selected, *, report=None):
    """Authenticate the same immutable selection on first install and after consent."""
    try:
        ref = document(tag_url(selected.version), directory / 'tag.json')
        if (not isinstance(ref, dict) or ref.get('ref') != 'refs/tags/v' + selected.version or
                not isinstance(ref.get('object'), dict) or ref['object'].get('type') != 'commit' or
                ref['object'].get('sha') != selected.revision):
            raise Refused(PUBLISHER)
        for item in (selected.cli, selected.installer, *selected.signatures):
            path = directory / item.name
            fetch(asset_url(selected.version, item.name), path, item.size)
            check_file(path, item.size, item.digest)
        if selected is BRIDGE and __version__ == BRIDGE.version:
            if report:
                report('Checked the pinned v0.18.0 files. This release predates publisher signatures. '
                       'Decline offers and avoid manual updates with this CLI. '
                       'Run the current README command again when the first signed release is available.')
        else:
            if report:
                report('Checking the publisher with a temporary copy of Cosign (141 MiB).')
            with tempfile.TemporaryDirectory(prefix='.buzz-verify-', dir=verifier_parent(directory)) as temp:
                tool = verifier(Path(temp))
                for name in (INSTALLER, ASSET):
                    verify_signature(tool, directory / name, selected.version, selected.revision)
            if report:
                report('Verified the installer and CLI from j2-ms/buzz-server.')
        return directory / ASSET
    except (OSError, Refused):
        raise Refused(PUBLISHER) from None


def verify(path, selected):
    # Hash and exact size precede even ZIP parsing, let alone execution/import.
    check_file(path, selected.cli.size, selected.cli.digest)
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            if (len(names) != len(set(names)) or len(names) > 64 or
                    any(not re.fullmatch(r'(VERSION|__main__\.py|buzz_server/[a-z_]+\.py)', n) for n in names) or
                    sum(i.file_size for i in archive.infolist()) > MAX_SIZE):
                raise Refused(MESSAGE)
            number = version('v' + archive.read('VERSION').decode('ascii').strip())
            tree = ast.parse(archive.read('buzz_server/__init__.py'))
            values = [ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign) and
                      any(isinstance(t, ast.Name) and t.id == '__version__' for t in n.targets)]
            if number != selected.version or values != [number] or '__main__.py' not in names or archive.testzip() is not None:
                raise Refused(MESSAGE)
    except (ValueError, KeyError, SyntaxError, UnicodeError, zipfile.BadZipFile, RuntimeError, NotImplementedError, EOFError):
        raise Refused(MESSAGE) from None


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Refused('Invalid installer arguments. Append --help to the README command. '
                      'Supply only nonsecret directory paths.')


def parser():
    p = Parser(prog='install-buzz-server.py',
               description='Verify and install the latest stable Buzz Server CLI as your usual user. '
                           'No GitHub login, new accounts or service changes.')
    p.add_argument('--version', action='version', version=__version__, help='Show the installer version offline')
    p.add_argument('--json', action='store_true', help='Use the versioned CLI JSON contract')
    p.add_argument('--verbose', action='store_true', help='Show download sources, versions and destinations')
    choice = p.add_mutually_exclusive_group()
    choice.add_argument('--install-dependencies', action='store_true', help='Install missing private worker tools')
    choice.add_argument('--skip-dependencies', action='store_true', help='Leave optional worker tools alone')
    p.add_argument('--prefix', default=str(Path.home() / '.local/buzz-server-cli'), help='Private CLI installation directory')
    p.add_argument('--state-dir', default=str(Path.home() / '.local/share/buzz-server'), help='Private agent state directory')
    p.add_argument('--unit-dir', default=str(Path.home() / '.config/systemd/user'), help='User systemd unit directory')
    return p


@contextlib.contextmanager
def terminal(args):
    # A curl pipe is source input, never consent input. Reopen only the controlling
    # terminal, and only when output is also terminal-bound. Batch flags and JSON
    # must not access it. The verified installer receives an actual terminal fd.
    if not args.json and all(s.isatty() for s in (sys.stdout, sys.stderr)):
        if sys.stdin.isatty():
            yield None, True
            return
        if not (args.install_dependencies or args.skip_dependencies):
            try:
                stream = open('/dev/tty', 'r')
            except OSError:
                stream = None
            if stream is not None:
                with stream:
                    if stream.isatty():
                        yield stream, True
                        return
    yield subprocess.DEVNULL, False


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    structured = '--json' in argv
    code = 'release_refused'
    try:
        args = parser().parse_args(argv)
        if sys.platform != 'linux':
            raise Refused('Buzz Server requires Linux and Python 3.12+. See docs/releases.md for prerequisites.')
        if sys.version_info < (3, 12):
            raise Refused('Install Python 3.12+ before running this installer.')
        if os.getuid() == 0:
            raise Refused('Run this installer as the existing unprivileged install account.')
        with terminal(args) as (stdin, interactive), tempfile.TemporaryDirectory(prefix='buzz-first-install-', dir='/tmp') as temp:
            directory = Path(temp)
            metadata = directory / 'metadata.json'
            if interactive:
                progress('Checking the public Buzz Server release.')
            selected = candidate(document(API_URL, metadata), first_install=True)
            if interactive:
                progress(f"Downloading Buzz Server {selected.version}.")
            artifact = acquire(directory, selected, report=progress if interactive else None)
            if interactive:
                progress('Verifying the installer payload.')
            verify(artifact, selected)
            command = ['/usr/bin/python3', '-I', str(artifact)]
            if args.json:
                command.append('--json')
            elif args.verbose and tuple(map(int, selected.version.split('.'))) > (0, 14, 0):
                command.append('--verbose')
            command += ['--state-dir', str(Path(args.state_dir).absolute()), '--unit-dir', str(Path(args.unit_dir).absolute()),
                        'install', '--prefix', str(Path(args.prefix).absolute())]
            if args.install_dependencies:
                command.append('--install-dependencies')
            if args.skip_dependencies:
                command.append('--skip-dependencies')
            # This is the first execution of the verified CLI. Its own install
            # handles state binding and per-step limits. Do not time a user's
            # decision at the consent prompt with the noninteractive deadline.
            try:
                result = subprocess.run(command, stdin=stdin,
                                        env=environment(Path.home(), interactive=interactive), cwd=directory,
                                        timeout=None if interactive else 600)
                if result.returncode >= 0:
                    return result.returncode
            except (subprocess.TimeoutExpired, KeyboardInterrupt):
                pass
            code, message = 'install_incomplete', INCOMPLETE
    except KeyboardInterrupt:
        message = 'Installation interrupted. Retry the same prefix and directories; no successful installation is claimed.'
    except Refused as error:
        message = str(error)
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        message = MESSAGE
    if structured:
        print(json.dumps(dict(schema_version=1, operation='install', ok=False,
                              error=dict(code=code, message=message)), sort_keys=True), file=sys.stderr)
    else:
        print(f'Error [{code}]: {message}', file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())
