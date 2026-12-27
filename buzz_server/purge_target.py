"""Pinned, bounded removal of selected files under one retired agent.

The dedicated helper runs as the service UID with an empty environment.
It accepts no filenames, commands or backup locations. Only fixed categories,
the public identity and opaque evidence cross the account boundary.
"""
from contextlib import contextmanager
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import pwd
import re
import stat
import sys
import time

from .identity import public


MAX_ENTRIES = 512
FOLDER = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
REGULAR = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
FIXED = {"identity.key": "key", "user-prompt.txt": "prompts", "prompt.txt": "prompts",
         "buzz-acp.toml": "runtime", "events.jsonl": "runtime"}
CATEGORIES = ("key", "prompts", "runtime", "work", "sessions")
SESSION_UUID = r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}"


class Refused(Exception):
    pass


def require(condition):
    if not condition:
        raise Refused()


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def fingerprint(value):
    return sha256(encode(value)).hexdigest()


def inode(fd):
    info = os.fstat(fd)
    return [info.st_dev, info.st_ino, info.st_uid]


def durable(fd):
    # A device number can be reassigned on reboot or remount.
    info = os.fstat(fd)
    return [info.st_ino, info.st_uid]


def mount(fd):
    # st_dev alone cannot distinguish a bind mount of a sibling directory.
    with open(f"/proc/self/fdinfo/{fd}", encoding="ascii") as stream:
        item, = re.findall(r"^mnt_id:\s+([0-9]+)$", stream.read(4096), re.MULTILINE)
    return os.fstat(fd).st_dev, item


def pinned(fd, path):
    current = os.open(path, FOLDER)
    try:
        require(inode(fd) == inode(current) and mount(fd) == mount(current))
    finally:
        os.close(current)


def metadata(folder, name):
    require(name not in ("", ".", "..") and "/" not in name)
    try:
        return os.stat(name, dir_fd=folder, follow_symlinks=False)
    except FileNotFoundError:
        return None


@contextmanager
def folder(parent, parts, *, optional=False, relaxed=0):
    """Walk single components on the pinned mount. Missing never includes unsafe."""
    fd = os.dup(parent)
    try:
        boundary = mount(parent)
        for index, name in enumerate(parts):
            info = metadata(fd, name)
            if info is None and optional:
                yield None
                return
            require(info and stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid())
            mode = stat.S_IMODE(info.st_mode)
            require(not mode & 0o022 if index < relaxed else mode == 0o700)
            child = os.open(name, FOLDER, dir_fd=fd)
            os.close(fd)
            fd = child
            require(os.path.samestat(info, os.fstat(fd)) and mount(fd) == boundary)
        yield fd
    finally:
        os.close(fd)


def regular(info, *, work=False):
    require(info and stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1)
    require(stat.S_IMODE(info.st_mode) in ((0o600, 0o700) if work else (0o600,)))


@contextmanager
def opened(parent, name, *, work=False):
    info = metadata(parent, name)
    regular(info, work=work)
    fd = os.open(name, REGULAR, dir_fd=parent)
    try:
        current = os.fstat(fd)
        regular(current, work=work)
        require(os.path.samestat(info, current) and info.st_ctime_ns == current.st_ctime_ns
                and mount(fd) == mount(parent))
        yield fd
    finally:
        os.close(fd)


@contextmanager
def locked(state, *, exclusive):
    # The ordinary CLI and target helper already use this lock. Never
    # initialize a missing store or a missing lock from a destructive command.
    with opened(state, ".lock") as fd:
        fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        require(os.path.samestat(os.fstat(fd), metadata(state, ".lock")))
        yield fd


def marker(data, name):
    if metadata(data, name) is None:
        return None
    with opened(data, name) as fd:
        raw = os.read(fd, 1025)
    value = json.loads(raw)
    require(isinstance(value, dict) and len(raw) <= 1024 and raw == encode(value) + b"\n"
            and type(value.get("version")) is int and value["version"] == 1
            and re.fullmatch("[a-f0-9]{32}", value["attempt"]))
    if name == ".recovery.json":
        # The operator has the original plan. Bind the complete marker to
        # that plan without sharing file counts, session details or names.
        return fingerprint(value)
    require(set(value) == {"version", "attempt"})
    return value["attempt"]


def token(parent, path, info):
    # Do not store a prompt digest or send a workspace filename to the operator.
    return fingerprint([durable(parent), path, info.st_ino, info.st_uid,
                        info.st_mode, info.st_size, info.st_ctime_ns])


def origin(state, lock):
    # The store directory changes during removal. Its private lock stays put.
    return token(state, (".lock",), os.fstat(lock))


def available_work(name):
    lower = name.casefold()
    return (not lower.startswith(".") and lower not in {
        "auth.json", "settings.json", "models.json", "credentials.json", "secrets.yaml",
        "recovery-note.txt", "credentials", "secrets"}
        and not re.search(r"(^|[-_. ])(backups?|rollback|archive|snapshot)([-_. ]|$)", lower)
        and not lower.endswith(("~", ".bak", ".old", ".key", ".pem", ".p12", ".pfx",
                                ".tar", ".tgz", ".gz", ".bz2", ".xz", ".zst", ".zip", ".7z", ".rar")))


class Selection:
    """The only paths considered for removal are enumerated here, never supplied over stdin."""

    def __init__(self, agent, path, work, sessions, *, local_files=None):
        self.agent = agent
        self.files = []
        self.local_files = local_files
        self.identity = None
        self.deadline = time.monotonic() + 20
        self.remaining = MAX_ENTRIES
        require(metadata(agent, "definition.json") is None and metadata(agent, "ready.json") is None)
        for name, kind in FIXED.items():
            if metadata(agent, name) is not None:
                self.count()
                self.add(agent, (name,), kind)
        if work:
            self.visit(("work",), "work")
        if sessions:
            self.visit(("home", ".local", "share", "goose", "sessions"), "goose")
            workdir = str(path / "work")
            bucket = "--" + re.sub(r"[/\\:]", "-", workdir.lstrip("/")) + "--"
            self.visit(("home", ".pi", "agent", "sessions", bucket), "pi")
            project = re.sub("[^a-zA-Z0-9]", "-", workdir)
            self.visit(("home", ".claude", "projects", project), "claude")
            self.visit(("home", ".codex", "sessions"), "codex")

    def count(self):
        self.remaining -= 1
        require(self.remaining >= 0 and time.monotonic() < self.deadline)

    def add(self, parent, path, kind):
        with opened(parent, path[-1], work=kind == "work") as fd:
            info = os.fstat(fd)
            if kind == "key":
                require(info.st_size == 64)
                self.identity = public(os.read(fd, 65).decode("ascii"))
            if kind == "runtime" and path[-1] == "buzz-acp.toml":
                require(info.st_size == 0)
            require(info.st_ctime_ns == os.fstat(fd).st_ctime_ns)
            if self.local_files is not None:
                # Compare references under the same login only. File metadata
                # and names never leave a dedicated account or enter a receipt.
                self.local_files.add((info.st_dev, info.st_ino))
            self.files.append((path, kind, token(parent, path, info)))

    def visit(self, parts, source):
        require(len(parts) <= 16)
        with folder(self.agent, parts, optional=True) as fd:
            if fd is None:
                return
            with os.scandir(fd) as entries:
                for entry in entries:
                    self.count()
                    name = entry.name
                    if source == "work":
                        if not available_work(name):
                            continue
                        require(name.isprintable() and "\\" not in name)
                        if stat.S_ISDIR(metadata(fd, name).st_mode):
                            self.visit((*parts, name), source)
                            continue
                    elif source == "claude":
                        if not re.fullmatch(SESSION_UUID + r"\.jsonl", name):
                            continue
                    elif source == "codex":
                        if len(parts) < 6:
                            if re.fullmatch(r"[0-9]{4}" if len(parts) == 3 else r"[0-9]{2}", name):
                                self.visit((*parts, name), source)
                            continue
                        date = "-".join(parts[-3:])
                        if not re.fullmatch(f"rollout-{date}" + r"T[0-9]{2}(?:-[0-9]{2}){2}-"
                                            + SESSION_UUID + r"\.jsonl", name):
                            continue
                    elif not (source == "goose" and name in {
                            "sessions.db", "sessions.db-shm", "sessions.db-wal", "sessions.db-journal"}):
                        if not re.fullmatch(r"[0-9a-zA-Z_-]{1,150}\.jsonl", name):
                            continue
                    self.add(fd, (*parts, name), "work" if source == "work" else "sessions")

    def evidence(self):
        return {"identity": self.identity,
                "files": {kind: sorted(stamp for _, group, stamp in self.files if group == kind)
                          for kind in CATEGORIES}}

    def remove(self, state, ident, check):
        # First remove the signing key. No configuration, prompts, external
        # paths, transfer archives or previous deployments are interpreted.
        for path, kind, approved in self.files:
            require(time.monotonic() < self.deadline)
            with folder(state, ("agents", ident)) as agent:
                require(inode(agent) == inode(self.agent))
                require(metadata(agent, "definition.json") is None and metadata(agent, "ready.json") is None)
                with folder(agent, path[:-1]) as parent:
                    name = path[-1]
                    with opened(parent, name, work=kind == "work") as fd:
                        if kind == "key":
                            require(public(os.read(fd, 65).decode("ascii")) == self.identity)
                        check()
                        # Reopen every component after the last potentially
                        # blocking check. Never follow an earlier descriptor
                        # into a tree that has since moved out of this agent.
                        with folder(state, ("agents", ident)) as root, folder(root, path[:-1]) as current:
                            require(inode(root) == inode(agent) and inode(parent) == inode(current)
                                    and metadata(root, "definition.json") is None and metadata(root, "ready.json") is None)
                            info = metadata(current, name)
                            regular(info, work=kind == "work")
                            require(os.path.samestat(os.fstat(fd), info) and token(current, path, info) == approved)
                            os.unlink(name, dir_fd=current)
                            os.fsync(current)
                            require(os.fstat(fd).st_nlink == 0 and metadata(current, name) is None)


def operate(state, root, ident, work, sessions, *, expected=None, check, data=None, local_files=None):
    require(os.getuid() == os.geteuid() != 0 and re.fullmatch("[a-z][a-z0-9-]{0,39}", ident))
    require(type(work) is bool and type(sessions) is bool)
    with folder(state, ("agents", ident)) as agent, opened(state, ".lock") as lock:
        path = root / "agents" / ident
        selected = Selection(agent, path, work, sessions, local_files=local_files)
        result = {**selected.evidence(), "anchor": fingerprint([origin(state, lock), durable(agent)]),
                  "mount": fingerprint(mount(state)), "adoption": None, "recovery": None, "creation": None}
        if data is not None:
            result.update(adoption=marker(data, ".adoption.json"), recovery=marker(data, ".recovery.json"))
            # Fresh key generation leaves a witness. An imported key never
            # needs one. The editable work directory cannot establish origin.
            if metadata(agent, ".creation") is not None:
                with opened(agent, ".creation") as fd:
                    created = os.fstat(fd)
                    raw = os.read(fd, 33)
                    require(created.st_size == len(raw) == 32 and created.st_ctime_ns == os.fstat(fd).st_ctime_ns)
                    result["creation"] = sha256(raw).hexdigest()
                    result["anchor"] = fingerprint([result["anchor"], token(agent, (".creation",), created)])
        if expected is not None:
            require(encode(expected) == encode(result))
            selected.remove(state, ident, check)
            require(not Selection(agent, path, work, sessions).files)
        return result


def account(binding):
    require(set(binding) == {"id", "account", "uid", "gid", "version", "service", "home", "data"}
            and all(type(binding[key]) is int for key in ("uid", "gid", "version"))
            and binding["version"] == 1 and re.fullmatch("[a-z_][a-z0-9_-]{0,31}", binding["account"]))
    user = pwd.getpwnam(binding["account"])
    require(user.pw_name == binding["account"])
    require(os.getuid() == os.geteuid() == binding["uid"] == user.pw_uid != 0)
    require(os.getgid() == os.getegid() == binding["gid"] == user.pw_gid != 0)
    home = Path(user.pw_dir)
    require(str(home) == binding["home"] and home.is_absolute() and home != Path("/") and ".." not in home.parts)
    ident = binding["id"]
    require(re.fullmatch("[a-z][a-z0-9-]{0,39}", ident))
    match = re.fullmatch(r"buzz-server-account-([a-f0-9]{24})-" + ident + r"\.service", binding["service"])
    require(match)
    parts = (".local", "share", "buzz-server-managed", match[1], ident)
    require(str(home.joinpath(*parts)) == binding["data"])
    return home, parts


def target(binding, request):
    require(set(request) == {"operation", "work", "sessions", "expected"})
    remove = request["operation"] == "remove"
    require((remove and isinstance(request["expected"], dict))
            or request["operation"] == "inspect" and request["expected"] is None)
    home, parts = account(binding)
    top = os.open(home, FOLDER)
    try:
        info = os.fstat(top)
        require(info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700)
        with (folder(top, parts, relaxed=2) as data, folder(data, ("state",)) as state,
              locked(state, exclusive=remove) as lock):
            def recheck():
                pinned(top, home)
                with folder(top, (*parts, "state"), relaxed=2) as current:
                    require(inode(state) == inode(current))
                    with opened(current, ".lock") as actual:
                        require(inode(actual) == inode(lock))

            result = operate(state, Path(binding["data"]) / "state", binding["id"],
                             request["work"], request["sessions"], expected=request["expected"],
                             check=recheck, data=data)
            recheck()
            return {"removed": True} if remove else result
    finally:
        os.close(top)


def main():
    try:
        raw = sys.stdin.buffer.read(65537)
        require(len(raw) <= 65536)
        binding, request = json.loads(raw)
        require(encode([binding, request]) == raw)
        result = target(binding, request)
    except Exception:
        result = {"refused": True}
    sys.stdout.buffer.write(encode(result))
