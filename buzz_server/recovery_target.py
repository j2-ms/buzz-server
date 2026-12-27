"""Fixed Pi data operations for the unprivileged target UID.

Only public counts and a digest cross the account boundary. No worker,
agent extensions, stored commands or backup-supplied code are imported.
"""
from contextlib import contextmanager
import ctypes
import hashlib
import io
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import shutil
import stat
import sys

from .identity import public, decode_key, verify_full_grant


MAX_FILE = 16 * 1024 * 1024
MAX_BYTES = 64 * 1024 * 1024
MAX_ENTRIES = 2048
BACKUPS = ".buzz-server-recovery"
EXCLUDED = {"auth.json", "settings.json", "models.json"}
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


class Rejected(Exception):
    pass


def require(condition, reason="data"):
    if not condition:
        raise Rejected(reason)


def encode(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def parse(raw):
    def unique(pairs):
        require(len(dict(pairs)) == len(pairs))
        return dict(pairs)

    return json.loads(raw.decode("utf-8"), object_pairs_hook=unique,
                      parse_constant=lambda _: require(False))


def check_account(binding):
    user = pwd.getpwnam(binding["account"])
    require(os.getuid() == os.geteuid() == user.pw_uid == binding["uid"] != 0)
    require(os.getgid() == os.getegid() == user.pw_gid == binding["gid"] != 0)
    home = Path(user.pw_dir)
    require(home.is_absolute() and home != Path("/") and str(home) == binding["home"] and ".." not in home.parts)
    ident = binding["id"]
    require(re.fullmatch("[a-z][a-z0-9-]{0,39}", ident))
    unit = re.fullmatch(r"buzz-server-account-([a-f0-9]{24})-" + ident + r"\.service", binding["service"])
    require(unit)
    path = Path(".local/share/buzz-server-managed") / unit[1] / ident
    require(str(home / path) == binding["data"])
    return home, path


@contextmanager
def folder(parent, path, *, create=False, optional=False, trusted_home=False):
    """Walk relative to pinned directories. Never follow links, even on retries."""
    path = Path(path)
    require(not path.is_absolute() and ".." not in path.parts)
    fd = os.dup(parent)
    try:
        for i, name in enumerate(path.parts):
            if create:
                try:
                    os.mkdir(name, 0o700, dir_fd=fd)
                    os.fsync(fd)
                except FileExistsError:
                    pass
            try:
                child = os.open(name, DIRECTORY, dir_fd=fd)
            except FileNotFoundError:
                if not optional:
                    raise
                yield None
                return
            os.close(fd)
            fd = child
            if trusted_home and i + 1 < len(path.parts):
                continue  # Binding revalidation checks the account's home ancestors.
            info = os.fstat(fd)
            mode = stat.S_IMODE(info.st_mode)
            relaxed = path.parts[:i + 1] in ((".local",), (".local", "share"))
            require(info.st_uid == os.getuid() and (not mode & 0o022 if relaxed else mode == 0o700))
        yield fd
    finally:
        os.close(fd)


def names(fd):
    with os.scandir(fd) as stream:
        result = []
        for entry in stream:
            require(len(result) < MAX_ENTRIES)
            result.append(entry.name)
    return sorted(result)


def read(fd, name, limit=MAX_FILE, *, executable=False):
    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1)
    mode = stat.S_IMODE(info.st_mode)
    require(mode == 0o600 or executable and mode == 0o700)
    require(info.st_size <= limit)
    file = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(file, "rb") as stream:
        before = os.fstat(file)
        require(os.path.samestat(info, before) and info.st_ctime_ns == before.st_ctime_ns)
        raw = stream.read(limit + 1)
        require(len(raw) == info.st_size and before.st_ctime_ns == os.fstat(file).st_ctime_ns)
    return mode, raw


def definition(fd, root, ident, request):
    config = {**request["config"], "prompt_file": str(root / "user-prompt.txt")}
    require(config["harness"] == {"kind": "pi", "command": "/usr/local/bin/pi-acp"}
            and config["provider"] == {"kind": "pi-managed"}, "definition")
    revision = request["revision"]
    require(type(revision) is int and revision > 0 and type(request["approved"]) is bool, "definition")
    doc = parse(read(fd, "definition.json", 131072)[1])
    require(doc["desired"] in ("running", "stopped"), "definition")
    if request["operation"] in {"backup", "reconcile", "verify"}:
        require(doc["desired"] == "stopped", "definition")
    # Only an adoption can pin a grant. Ordinary recovery still rejects it.
    expected = {"version": 1, "id": ident, "identity": request["identity"], "revision": revision,
                "desired": doc["desired"], "config": config}
    if request.get("grant_sha256") is not None:
        require(request["operation"] in {"adopt-check", "adopt-stage", "reconcile"}, "definition")
        tag = doc.get("owner_auth")
        require(grant_digest(tag, request) == request["grant_sha256"], "grant")
        expected["owner_auth"] = tag
    require(encode(doc) == encode(expected), "definition")
    if request["operation"] in {"adopt-check", "adopt-stage"}:
        require(doc["desired"] == request["desired"], "definition")
        prompt = read(fd, "user-prompt.txt", 65536)[1]
        require(hashlib.sha256(prompt).hexdigest() == request["prompt_sha256"], "definition")
    elif not request["approved"]:
        require(read(fd, "user-prompt.txt", 65536)[1] == request["prompt"].encode("utf-8"), "definition")
    # Consume the private import only after verifying the committed definition.
    # Publication retries take this same path after a lost apply acknowledgement.
    if request["operation"] in {"adopt-check", "adopt-stage"} and "owner-auth.json" in names(fd):
        require(request["operation"] == "adopt-stage" and "owner_auth" in expected, "grant")
        require(read(fd, "owner-auth.json", 512)[1] == encode(expected["owner_auth"]).rstrip(b"\n"), "grant")
        os.unlink("owner-auth.json", dir_fd=fd)
        os.fsync(fd)


def bucket(work):
    name = "--" + re.sub(r"[/\\:]", "-", str(work).lstrip("/")) + "--"
    require(len(name.encode()) <= 255)
    return name


def session(raw, name, source, destination):
    """Normalize just the Pi v3 header. Leave all conversation bytes intact."""
    first, newline, body = raw.partition(b"\n")
    require(newline and len(first) <= 16384 and raw.endswith(b"\n"))
    header = parse(first)
    require(header["type"] == "session" and header["version"] == 3
            and header["cwd"] == str(source) and header.get("parentSession") is None)
    require(re.fullmatch("[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", header["id"]))
    require(name == re.sub("[:.]", "-", header["timestamp"]) + "_" + header["id"] + ".jsonl")
    for line in io.BytesIO(body):
        require(len(line) <= 2 * 1024 * 1024)
        item = parse(line)
        require(isinstance(item, dict) and isinstance(item.get("type"), str) and item["type"] != "session")
    result = encode({**header, "cwd": str(destination)}) + body
    require(len(result) <= MAX_FILE)
    return result


class Snapshot:
    """A bounded private tree. Directories participate in the digest too."""
    def __init__(self, fd, identity):
        key = read(fd, "identity.key", 64)
        require(public(key[1].decode("ascii")) == identity, "definition")
        self.tree = {"identity.key": key}
        self.entries = 1
        self.size = 64

    def count(self, size=0):
        self.entries += 1
        self.size += size
        require(self.entries <= MAX_ENTRIES and self.size <= MAX_BYTES)

    def workspace(self, fd, *, archive, depth=0):
        require(depth <= 32)
        result = {}
        for name in names(fd):
            if name.startswith(".") or name.casefold() in EXCLUDED:
                require(not archive)
                continue
            require(name.isprintable() and "\\" not in name)
            name.encode("utf-8")
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                self.count()
                with folder(fd, name) as child:
                    result[name] = self.workspace(child, archive=archive, depth=depth + 1)
            else:
                result[name] = read(fd, name, executable=True)
                self.count(len(result[name][1]))
        return result

    def collect(self, fd, work=None):
        archive = work is None
        with folder(fd, "work") as child:
            self.tree["work"] = self.workspace(child, archive=archive)
        sessions = self.tree["sessions"] = {}
        source = "sessions" if archive else "home/.pi/agent/sessions/" + bucket(work)
        with folder(fd, source, optional=not archive) as directory:
            if directory is not None:
                for name in names(directory):
                    require(re.fullmatch(r"[0-9a-zA-Z_-]{1,150}\.jsonl", name))
                    mode, raw = read(directory, name)
                    data = session(raw, name, work or ".", ".")
                    require(not archive or data == raw, "backup")
                    self.count(len(data))
                    sessions[name] = (mode, data)

    def report(self):
        digest = hashlib.sha256(b"buzz-server-pi-v1\n")
        files = 0

        def visit(tree, path=""):
            nonlocal files
            for name, entry in sorted(tree.items()):
                label = path + name
                if isinstance(entry, dict):
                    digest.update(encode([label, "dir"]))
                    visit(entry, label + "/")
                else:
                    mode, data = entry
                    files += 1
                    digest.update(encode([label, mode, hashlib.sha256(data).hexdigest()]))

        visit(self.tree)
        return {"digest": digest.hexdigest(), "files": files, "bytes": self.size,
                "sessions": len(self.tree.get("sessions", {}))}

    def restore_tree(self, ident, work, marker):
        sessions = {name: (mode, session(data, name, ".", work))
                    for name, (mode, data) in self.tree["sessions"].items()}
        pi = {"sessions": {bucket(work): sessions}}
        agent = {"identity.key": self.tree["identity.key"], "work": self.tree["work"], "home": {".pi": {"agent": pi}}}
        return {"state": {"agents": {ident: agent}}, ".recovery.json": marker}


def write_tree(fd, tree):
    for name, entry in tree.items():
        if isinstance(entry, dict):
            os.mkdir(name, 0o700, dir_fd=fd)
            with folder(fd, name) as child:
                write_tree(child, entry)
        else:
            mode, data = entry
            file = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode, dir_fd=fd)
            with os.fdopen(file, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(file)
    os.fsync(fd)


def verify_tree(fd, tree):
    require(names(fd) == sorted(tree), "occupied")
    for name, entry in tree.items():
        if isinstance(entry, dict):
            with folder(fd, name) as child:
                verify_tree(child, entry)
        else:
            require(read(fd, name, executable=True) == entry, "occupied")


def publish(parent, name, tree, *, prefix=".recovery-"):
    """Commit a whole directory once. An interrupted caller can verify an exact retry."""
    with folder(parent, name, optional=True) as existing:
        if existing is not None:
            verify_tree(existing, tree)
            return
    stage = prefix + secrets.token_hex(16)
    os.mkdir(stage, 0o700, dir_fd=parent)
    try:
        with folder(parent, stage) as fd:
            write_tree(fd, tree)
        # Linux RENAME_NOREPLACE also refuses an empty directory racing publication.
        renameat2 = ctypes.CDLL(None).renameat2
        require(renameat2(parent, os.fsencode(stage), parent, os.fsencode(name), 1) == 0, "occupied")
    except BaseException:
        shutil.rmtree(stage, dir_fd=parent)
        raise
    os.fsync(parent)
    with folder(parent, name) as fd:
        verify_tree(fd, tree)


def grant_digest(tag, request):
    """Verify against the operator's independent inputs, never the source's own claims."""
    try:
        return verify_full_grant(tag, request["identity"], request["config"]["owner"])
    except Exception:
        raise Rejected("grant") from None


def fresh_pi(fd):
    """Before first publication only. No inherited work, sessions, settings or provider login."""
    require(names(fd) == ["definition.json", "home", "identity.key", "user-prompt.txt", "work"], "occupied")
    with folder(fd, "work") as work:
        verify_tree(work, {})
    with folder(fd, "home") as home:
        verify_tree(home, {".config": {}, ".local": {"share": {}}, ".pi": {"agent": {}}})


def adopt(home, path, binding, request):
    """Only the dedicated UID handles the standalone key. Never export a key or its digest."""
    ident, operation = binding["id"], request["operation"]
    if operation == "adopt-vacant":
        # Check for transfer copies and partial private imports without opening
        # them. Unexpected names, links and inaccessible folders fail closed.
        for base, name in ((".buzz-server-adopt", ident), (path.parent.parent, path.parent.name)):
            with folder(home, base, optional=True) as parent:
                if parent is not None and names(parent):
                    require(names(parent) == [name], "occupied")
                    with folder(parent, name) as child:
                        require(not names(child), "occupied")
        return {"vacant": True}
    identity, config = request["identity"], request["config"]
    attempt = request["attempt"]
    if operation != "adopt-preview":
        require(re.fullmatch("[a-f0-9]{32}", attempt))
        marker = (0o600, encode({"version": 1, "attempt": attempt}))
    prefix = f".adopt-{attempt}-"
    # Recheck the entire managed namespace on resume too. A hard interruption
    # can leave an unpublished private stage from just this attempt.
    with folder(home, path.parent.parent, optional=True) as root:
        if root is not None:
            require(names(root) in ([], [path.parent.name]), "occupied")
            with folder(root, path.parent.name, optional=True) as namespace:
                if namespace is not None:
                    for name in names(namespace):
                        require(name == ident or operation != "adopt-preview"
                                and re.fullmatch(re.escape(prefix) + "[a-f0-9]{32}", name), "occupied")
    if operation in {"adopt-check", "adopt-stage"}:
        with folder(home, path) as data:
            require(read(data, ".adoption.json", 256) == marker, "occupied")
            if operation == "adopt-stage":
                require(names(data) == [".adoption.json", "state"], "occupied")
        with folder(home, path / "state/agents") as agents:
            require(names(agents) == [ident], "occupied")
        root = Path(binding["data"]) / "state/agents" / ident
        with folder(home, path / "state/agents" / ident) as fd:
            definition(fd, root, ident, request)
            require(public(read(fd, "identity.key", 64)[1].decode("ascii")) == identity, "identity")
            if operation == "adopt-stage":
                fresh_pi(fd)
        return {"checked": True}

    require(operation in ("adopt-preview", "adopt-import"))
    with folder(home, ".buzz-server-adopt") as parent:
        require(names(parent) == [ident], "source")
        with folder(parent, ident) as fd:
            require(names(fd) == ["identity.key", "source.json"], "source")
            source = parse(read(fd, "source.json", 131072)[1])
            require(isinstance(source, dict) and "owner_auth" in source, "source")
            tag = source["owner_auth"]
            harness = source.get("harness")
            expected = {"version": 1, "bridge": "buzz-acp", "harness": harness, "identity": identity,
                        "owner_auth": tag, **{key: config[key] for key in ("owner", "relay_url", "profile", "sender_policy")}}
            require(harness in ("claude-code", "codex", "goose", "pi") and encode(source) == encode(expected), "source")
            key = read(fd, "identity.key", 65)[1].removesuffix(b"\n").decode("ascii")
            require(key == key.lower(), "data")
            key = decode_key(key, "nsec") or key
            require(public(key) == identity, "identity")
    digest = grant_digest(tag, request) if tag is not None else None
    if operation == "adopt-preview":
        with folder(home, path, optional=True) as existing:
            require(existing is None, "occupied")
    else:
        require(harness == request["source_harness"], "source")
        require(digest == request.get("grant_sha256"), "grant")
        agent = {"identity.key": (0o600, key.encode("ascii"))}
        if tag is not None:
            agent["owner-auth.json"] = (0o600, encode(tag).rstrip(b"\n"))
        tree = {"state": {"agents": {ident: agent}}, ".adoption.json": marker}
        with folder(home, path.parent, create=True) as parent:
            publish(parent, ident, tree, prefix=prefix)
    return {"harness": harness, **({"grant_sha256": digest} if digest is not None else {})}


def recover(home, path, binding, request):
    operation, attempt, ident = request["operation"], request["attempt"], binding["id"]
    require(re.fullmatch("[0-9a-f]{32}", attempt))
    root = Path(binding["data"]) / "state/agents" / ident
    if operation in ("preview", "backup", "verify", "configuration", "reconcile"):
        with folder(home, path / "state/agents" / ident) as fd:
            if operation == "reconcile":
                try:
                    os.stat("definition.json", dir_fd=fd, follow_symlinks=False)
                except FileNotFoundError:
                    return {"configured": False}
                definition(fd, root, ident, request)
                Snapshot(fd, request["identity"])
                return {"configured": True}
            definition(fd, root, ident, request)
            snapshot = Snapshot(fd, request["identity"])
            if operation != "configuration":
                snapshot.collect(fd, root / "work")
    else:
        require(operation in ("rehearse", "restore"))
        with folder(home, Path(BACKUPS) / attempt) as fd:
            require(names(fd) == ["identity.key", "manifest.json", "sessions", "work"], "backup")
            manifest = read(fd, "manifest.json", 512)
            snapshot = Snapshot(fd, request["identity"])
            snapshot.collect(fd)

    report = snapshot.report()
    expected = request.get("expected")
    if operation != "configuration" and (expected is not None or operation == "restore"):
        require(expected == report["digest"], "backup")
    marker = (0o600, encode({"version": 1, "attempt": attempt, **report}))
    if operation == "backup":
        with folder(home, BACKUPS, create=True) as parent:
            publish(parent, attempt, {**snapshot.tree, "manifest.json": marker})
    elif operation in ("rehearse", "restore"):
        require(manifest == marker, "backup")
        tree = snapshot.restore_tree(ident, root / "work", marker)
        if operation == "rehearse":
            with folder(home, path, optional=True) as existing:
                require(existing is None, "occupied")
        else:
            with folder(home, path.parent, create=True) as parent:
                publish(parent, ident, tree)
    return report


def run(binding, request):
    home, path = check_account(binding)
    root = os.open("/", DIRECTORY)
    try:
        with folder(root, home.relative_to("/"), trusted_home=True) as fd:
            if request["operation"].startswith("adopt-"):
                return adopt(fd, path, binding, request)
            return recover(fd, path, binding, request)
    finally:
        os.close(root)


def main():
    os.umask(0o077)
    try:
        raw = sys.stdin.buffer.read(512 * 1024 + 1)
        require(len(raw) <= 512 * 1024)
        result = run(*parse(raw))
    except Rejected as error:
        result = {"error": error.args[0]}
    except Exception:
        result = {"error": "data"}
    print(json.dumps(result, sort_keys=True))
