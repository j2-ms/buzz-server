"""Offline release trial. Exercise the previous installer and updater in disposable homes."""
import argparse
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import zipfile


SOURCE = Path(__file__).resolve().parents[1]
PYTHON = ["/usr/bin/python3", "-IB"]
OLD = "0.17.0"
COMMIT = "73c853d458e7209b329351164814d82f7349ab86"
ARCHIVE = "buzz-server.pyz"
BOOTSTRAP = "install-buzz-server.py"
PUBLISHED = {ARCHIVE: "b611815a2603101467b072a3f97c02b2060ebba1eb582d1c23e3cc66ac037de6",
             BOOTSTRAP: "c785c7a15c8345048bee445fe4d52963ad3f151ac4b7a8eabd6e7cf4b3465868"}


def offline(event, args):
    if event.startswith("socket."):
        raise RuntimeError("Unexpected socket operation during the offline upgrade trial")


def baseline(directory, version=OLD, commit=COMMIT, published=PUBLISHED):
    """Rebuild from the pinned local commit. Never fetch a release or execute a moving tag."""
    # Older releases predate the LF policy. Reproduce their original Linux sources.
    tree = subprocess.run(["/usr/bin/git", "-c", "core.autocrlf=false", "archive", "--format=zip", commit,
                           "entry.py", "buzz_server", "scripts/build_release.py"], cwd=SOURCE,
                          check=True, capture_output=True, timeout=15).stdout
    with zipfile.ZipFile(io.BytesIO(tree)) as archive:
        archive.extractall(directory)
    installer = directory / "buzz_server/bootstrap.py"
    if installer.is_file():
        data = installer.read_bytes()
    else:
        data = subprocess.run(["/usr/bin/git", "show", f"{commit}:scripts/bootstrap.py"], cwd=SOURCE,
                              check=True, capture_output=True, timeout=15).stdout
    (directory / BOOTSTRAP).write_bytes(data)
    subprocess.run([*PYTHON, directory / "scripts/build_release.py", "--version", version,
                    "--output", directory / ARCHIVE], cwd=directory, check=True, timeout=15)
    for name, expected in published.items():
        assert hashlib.sha256((directory / name).read_bytes()).hexdigest() == expected


def local_release(module, candidate, version, invoke, *, corrupt=False):
    """Substitute only the two network responses. Keep the distribution checks intact."""
    payload = (candidate / ARCHIVE).read_bytes()
    url = f"https://github.com/j2-ms/buzz-server/releases/download/v{version}/{ARCHIVE}"
    metadata = dict(tag_name="v" + version, draft=False, prerelease=False, assets=[dict(
        name=ARCHIVE, id=73, size=len(payload), browser_download_url=url,
        digest="sha256:" + hashlib.sha256(payload).hexdigest())])
    if corrupt:
        payload = payload[:10] + bytes([payload[10] ^ 1]) + payload[11:]
    responses = [("https://api.github.com/repos/j2-ms/buzz-server/releases/latest", json.dumps(metadata).encode()),
                 (url, payload)]

    def fetch(address, target, limit):
        expected, data = responses.pop(0)
        assert address == expected and 0 < len(data) <= limit
        with target.open("xb") as stream:
            stream.write(data)

    module.fetch = fetch
    result = invoke()
    assert not responses
    return result


def agent(seed):
    # Import the writer and the reader from the installed archives in separate processes.
    from buzz_server import enrollment, identity
    from buzz_server.storage import Store, atomic, read_private

    store = Store(Path.home() / ".local/share/buzz-server", create=False)
    root = store.directory("trial")
    if seed:
        assert not root.exists()
        key, public = identity.generate()
        owner_key, owner = identity.generate()
        signature = identity.schnorr_sign(owner_key, identity.owner_digest(public, "kind=0"))
        atomic(root / "identity.key", key.encode())
        atomic(root / "user-prompt.txt", b"synthetic instructions")
        atomic(root / "home/.config/goose/config.yaml", b"GOOSE_MODEL: synthetic-offline\n")
        atomic(root / "work/retained.txt", b"synthetic work")
        config = dict(owner=owner, relay_url="wss://relay.invalid", prompt_file=str(root / "user-prompt.txt"),
                      profile=dict(name="Trial", about="", avatar=""), provider=dict(kind="goose-managed"),
                      harness=dict(kind="goose", command="/usr/bin/true"), session_policy="thread",
                      memory_enabled=False, sender_policy=dict(mode="selected", allowlist=["ab" * 32]))
        store.save(dict(version=1, id="trial", revision=2, desired="stopped", identity=public,
                        config=config, owner_auth=["auth", owner, "kind=0", signature.hex()]))
    doc = store.load("trial")
    assert identity.public(read_private(root / "identity.key").decode()) == doc["identity"]
    assert enrollment.summary(doc) == {"owner_grant": {"state": "permanent", "scope": "profile"}}
    assert doc["desired"] == "stopped" and doc["config"]["memory_enabled"] is False
    assert doc["config"]["session_policy"] == "thread"
    assert doc["config"]["sender_policy"] == {"mode": "selected", "allowlist": ["ab" * 32]}


def child(action, candidate, version):
    home = Path.home()
    assert home == Path.cwd() and home.parent.parent == Path("/tmp") and home.parent.name.startswith("buzz-upgrade-")
    if action in ("old-installer", "new-installer"):
        location = home.parent / "previous" if action == "old-installer" else candidate
        spec = importlib.util.spec_from_file_location("installer", location / BOOTSTRAP)
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        assert installer.__version__ == (OLD if action == "old-installer" else version)
        return local_release(installer, candidate, version, lambda: installer.main(["--json", "--skip-dependencies"]))
    archive = (home / ".local/buzz-server-cli/active/app.pyz").resolve(strict=True)
    sys.path.insert(0, str(archive))
    sys.argv = [str(archive), "--json", "update"]
    from buzz_server import __version__, cli, release
    assert __version__ == (version if action == "read" else OLD)
    assert release.__loader__.archive == str(archive) and release.location() == archive.parents[2]
    if action in ("seed", "read"):
        return agent(action == "seed")
    assert action in ("corrupt", "retry")
    return local_release(release, candidate, version, cli.main, corrupt=action == "corrupt")


def run(home, command, operation=None, *, reject=None, columns=80):
    env = dict(HOME=str(home), LANG="C.UTF-8", PATH="/usr/bin:/bin", COLUMNS=str(columns))
    result = subprocess.run(command, cwd=home, stdin=subprocess.DEVNULL, capture_output=True,
                            timeout=25, env=env)
    assert result.returncode == int(reject is not None)
    output, other = (result.stderr, result.stdout) if reject else (result.stdout, result.stderr)
    assert not other
    if not operation:
        return output
    response = json.loads(output)
    assert response["schema_version"] == 1 and response["operation"] == operation
    assert response["ok"] is (not reject)
    if reject:
        assert response["error"]["code"] == reject
        return response["error"]["message"]
    return response["data"]


def returning_operator(home, launcher, version):
    """Use only the updated launcher with redirected streams and no input."""
    assert run(home, [launcher]) == f"{version}\n".encode()
    for columns in (44, 80):
        help_text = run(home, [launcher, "setup", "--help"], columns=columns)
        assert b"\x1b" not in help_text
        lines = {line.strip() for line in help_text.splitlines()}
        assert {b"buzz-server setup scout", b"buzz-server setup scout --account buzz-scout",
                b"buzz-server iron --help"} <= lines
        # Leave public help from the installed launcher for visual review.
        print(f"Setup help at {columns} columns\n{help_text.decode()}")

    typo = run(home, [launcher, "setpu"], reject="usage")
    assert b"Error [usage]" in typo and b"setpu" not in typo
    assert b"  buzz-server setup --help" in typo.splitlines()
    print(f"Typo recovery\n{typo.decode()}")
    message = run(home, [launcher, "--json", "setpu"], "unknown", reject="usage")
    assert isinstance(message, str) and message and "setpu" not in message

    text = run(home, [launcher, "licenses"]).decode()
    data = run(home, [launcher, "--json", "licenses"], "licenses")
    notice = (SOURCE / "NOTICE").read_text(encoding="utf-8")
    assert data["notice"] in notice.splitlines() and "Apache-2.0" in data["notice"]
    assert re.fullmatch("[0-9a-f]{40}", data["revision"]) and data["revision"] in notice
    assert data["license"] == (SOURCE / "LICENSE").read_text(encoding="utf-8")
    assert data["notice"] in text and data["revision"] in text and data["license"].rstrip() in text


def snapshot(root):
    result = {}
    for path in [root, *root.rglob("*")]:
        info = path.lstat()
        assert info.st_uid == os.getuid()
        if stat.S_ISLNK(info.st_mode):
            value = os.readlink(path)
        else:
            assert not info.st_mode & 0o077 and (path.is_file() or path.is_dir())
            value = hashlib.sha256(path.read_bytes()).digest() if path.is_file() else None
        result[path.relative_to(root)] = (info.st_mode, value)
    return result


def trial(root, candidate):
    previous = root / "previous"
    baseline(previous)
    home = root / "upgrade"
    home.mkdir()
    version = run(home, [*PYTHON, candidate / ARCHIVE, "--version"]).decode().strip()
    probe = [*PYTHON, __file__, "--disposable", "--candidate", candidate, "--child", version]
    prefix = home / ".local/buzz-server-cli"
    state = home / ".local/share/buzz-server"
    launcher = home / ".local/bin/buzz-server"
    run(home, [*PYTHON, previous / ARCHIVE, "--json", "install", "--prefix", prefix, "--skip-dependencies"], "install")
    assert run(home, [launcher, "--version"]) == f"{OLD}\n".encode()
    assert not run(home, [launcher, "--json", "update", "--auto", "off"], "update")["auto_update"]
    assert not run(home, [*probe, "seed"])
    before, original = snapshot(prefix), snapshot(state)
    run(home, [*probe, "corrupt"], "update", reject="release_refused")
    assert snapshot(prefix) == before and snapshot(state) == original
    assert run(home, [launcher, "--version"]) == f"{OLD}\n".encode()
    print(f"PASS {OLD} rejected a same-size damaged archive without changing private state or the installation")
    result = run(home, [*probe, "retry"], "update")
    assert result["updated"] and not result["workers_restarted"] and result["version"] == version
    assert run(home, [launcher, "--version"]) == f"{version}\n".encode()
    assert (prefix / "active/app.pyz").read_bytes() == (candidate / ARCHIVE).read_bytes()
    assert json.loads((prefix / "installation.json").read_bytes())["auto_update"] is False
    installed = snapshot(prefix)
    returning_operator(home, launcher, version)
    assert snapshot(prefix) == installed
    assert not run(home, [*probe, "read"])
    assert snapshot(state) == original
    print("PASS updated launcher reported version, setup help, typo recovery and licenses without changing agent state")
    print(f"PASS {OLD} to {version} retained identity, grant, sender policy, instructions, settings and work")
    for action in ("old-installer", "new-installer"):
        fresh = root / action
        fresh.mkdir()
        assert run(fresh, [*probe, action], "install")["version"] == version
        assert run(fresh, [fresh / ".local/bin/buzz-server", "--version"]) == f"{version}\n".encode()
        print(f"PASS {action} installed and launched {version} in a clean home")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable", action="store_true", required=True)
    parser.add_argument("--candidate", required=True, type=Path, help="Directory with the CLI and installer")
    parser.add_argument("--child", nargs=2, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not __debug__ or not sys.flags.isolated or sys.platform != "linux" or os.getuid() == 0:
        parser.error("Use an unprivileged disposable Linux guest and python3 -IB.")
    os.umask(0o077)
    sys.addaudithook(offline)
    if args.child:
        sys.exit(child(args.child[1], args.candidate, args.child[0]))
    with tempfile.TemporaryDirectory(prefix="buzz-upgrade-", dir="/tmp") as private:
        trial(Path(private), args.candidate.resolve(strict=True))
