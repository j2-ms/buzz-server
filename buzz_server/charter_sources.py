"""Resolve a private operator approval to exact, ordered prompt bytes."""

from hashlib import sha1, sha256
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import time

from . import account_process, config
from .accounts import trusted_layout
from .errors import Error
from .storage import agent_id, read_private


MAX_TARGETS = 64
LIMIT = 65536
INVALID = "Check the v1 charter manifest, roles and agent assignments in docs/charters.md."
PRIVATE = "Keep the manifest and each local exception in separate operator-owned files outside the clone, mode 0600, without links."
GIT = "Check /usr/bin/git, the local clone, branch and committed files. Use a complete clone with ordinary files."
TEXT = "Use nonblank UTF-8 files with LF line endings. Keep each assembled charter within 64 KiB."


def require(condition, message=INVALID):
    if not condition:
        raise Error("charter_source", message)


def _unique(items):
    result = dict(items)
    require(len(result) == len(items), "Use each field, role and agent ID only once in the charter manifest.")
    return result


def _path(value):
    require(config.absolute(value) and "\t" not in value and not value.startswith("//")
            and str(Path(value)) == value and ".." not in Path(value).parts,
            "Use absolute, normalized paths for the local clone and private exceptions.")
    # A surrogate escape must not give the same Linux path two spellings.
    value.encode("utf-8")
    return Path(value)


def _private(path, limit):
    try:
        trusted_layout(path.parent)
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
        return read_private(path, limit)
    except (Error, OSError):
        raise Error("charter_source", PRIVATE) from None


def _name(value):
    return (isinstance(value, str) and len(value) <= 160 and value.count("/") < 8 and ".." not in value
            and all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", part) and not part.endswith((".", ".lock"))
                    for part in value.split("/")))


def _hash(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value)


def _revision(doc):
    require(_name(doc["branch"]) and isinstance(doc["commit"], str)
            and re.fullmatch("[0-9a-f]{40}([0-9a-f]{24})?", doc["commit"]),
            "Specify a local branch name and its reviewed, full lowercase commit ID.")


def _assignment(ident, entry):
    agent_id(ident)
    agent_id(entry["role"])
    require(_hash(entry["owner"]) and isinstance(entry["check"], str)
            and re.fullmatch("[A-Za-z0-9][A-Za-z0-9-]{5,47}", entry["check"]),
            "Give each agent a verifier's 64-digit lowercase hex public key and a short public behavior check token.")


def _files(paths):
    require(isinstance(paths, list) and 1 <= len(paths) <= 16 and all(map(_name, paths))
            and len(set(paths)) == len(paths), "Use 1–16 distinct relative Git file paths per shared or role list.")


def _text(raw):
    require(len(raw) <= LIMIT, TEXT)
    try:
        value = raw.decode()
    except UnicodeError:
        raise Error("charter_source", TEXT) from None
    require(config.text(value, LIMIT) and value.strip(), TEXT)
    return value


class _Git:
    """Read from the local object store without loading repository config."""

    def __init__(self, directory, repository, doc):
        git = repository / ".git"
        try:
            for name in ("objects", "refs"):
                trusted_layout(git / name)
            require(git.stat().st_uid == repository.stat().st_uid == os.getuid())
            require(not os.path.lexists(git / "objects/info/alternates"))
        except (Error, OSError):
            raise Error("charter_source", GIT) from None

        self.directory = directory
        self.commit = doc["commit"]
        self.ref = "refs/heads/" + doc["branch"]
        self.deadline = time.monotonic() + 10
        self.trees = {}
        # No checkout, index, hooks, user configuration, replacement refs,
        # remote helpers or clean/smudge filters in this temporary Git dir.
        for name in ("objects", "refs", "packed-refs"):
            (directory / name).symlink_to(git / name)
        (directory / "HEAD").write_text("ref: refs/heads/unused\n")
        if len(self.commit) == 64:
            (directory / "config").write_text("[core]\nrepositoryFormatVersion = 1\n[extensions]\nobjectFormat = sha256\n")
        self.check_branch()
        line = self._object("commit", self.commit).partition(b"\n")[0]
        require(re.fullmatch(b"tree [0-9a-f]+", line) and len(line) == len(self.commit) + 5, GIT)
        self.root = line[5:].decode()

    def _run(self, *args):
        remaining = self.deadline - time.monotonic()
        require(remaining > 0, GIT)
        try:
            result = account_process.run(
                ["/usr/bin/git", "--no-replace-objects", "--git-dir=.", *args],
                env={"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
                     "GIT_ALLOW_PROTOCOL": "", "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"},
                cwd=self.directory, umask=0o077, stdin=subprocess.DEVNULL, timeout=min(remaining, 3))
        except (OSError, subprocess.SubprocessError):
            raise Error("charter_source", GIT) from None
        require(result.returncode == 0, GIT)
        return result.stdout

    def check_branch(self):
        if self._run("show-ref", "--verify", "--hash", self.ref) != self.commit.encode() + b"\n":
            raise Error("charter_changed", "The local branch differs from the approved commit. Review its new tip and preview a fresh plan.")

    def _object(self, kind, oid):
        # Check size before asking Git to expand an object. The subprocess
        # transport also enforces its own absolute 64 KiB output limit.
        size = self._run("cat-file", "-s", oid)
        require(re.fullmatch(b"[0-9]{1,5}\n", size) and int(size) <= LIMIT,
                "Keep each selected Git file, tree and commit within 64 KiB.")
        # Git can read loose and packed objects without verifying the digest
        # of their contents. Bind every step, including each containing tree.
        raw = self._run("cat-file", kind, oid)
        digest = sha256 if len(oid) == 64 else sha1
        require(digest(f"{kind} {len(raw)}\0".encode() + raw).hexdigest() == oid, GIT)
        return raw

    def _entry(self, oid, wanted):
        # Cache only bounded raw bytes. A directory can contain thousands
        # of unrelated entries even in a small tree object.
        if oid not in self.trees:
            self.trees[oid] = self._object("tree", oid)
        raw = self.trees[oid]
        entry = None
        pos = 0
        while pos < len(raw):
            end = raw.find(b"\0", pos)
            mode, _, name = raw[pos:end].partition(b" ")
            pos = end + 1 + len(oid) // 2
            require(end >= 0 and pos <= len(raw) and name, GIT)
            if name == wanted:
                require(entry is None, GIT)
                entry = mode, raw[end+1:pos].hex()
        require(entry is not None, GIT)
        return entry

    def file(self, path):
        oid = self.root
        parts = path.split("/")
        for index, part in enumerate(parts):
            mode, oid = self._entry(oid, part.encode())
            require(mode == (b"100644" if index == len(parts) - 1 else b"40000"), GIT)
        return self._object("blob", oid)


def _assemble(path, raw, doc, state_dir):
    require(isinstance(doc, dict) and set(doc) == {"version", "repository", "branch", "commit", "shared", "roles", "agents"}
            and type(doc["version"]) is int and doc["version"] == 1)
    _revision(doc)
    repository = _path(doc["repository"])
    require(not path.is_relative_to(repository), PRIVATE)
    if state_dir is not None:
        require(not state_dir.resolve(strict=True).is_relative_to(repository),
                "Use a private operator state directory outside the shared Git clone.")
    roles, agents = doc["roles"], doc["agents"]
    require(isinstance(roles, dict) and 1 <= len(roles) <= MAX_TARGETS
            and isinstance(agents, dict) and 1 <= len(agents) <= MAX_TARGETS)
    _files(doc["shared"])
    paths = set(doc["shared"])
    for role, files in roles.items():
        agent_id(role)
        _files(files)
        require(set(files).isdisjoint(doc["shared"]), "A shared rule is already included. Remove it from the role list.")
        paths.update(files)
    require(len(paths) <= 128, "Use at most 128 distinct Git files in one charter manifest.")
    local = {}
    private = {path}
    for ident, entry in agents.items():
        require(isinstance(entry, dict) and set(entry) - {"local"} == {"role", "owner", "check"})
        _assignment(ident, entry)
        require(entry["role"] in roles, "Give each agent a role defined in the manifest.")
        if "local" in entry:
            source = _path(entry["local"])
            require(source not in private and not source.is_relative_to(repository), PRIVATE)
            private.add(source)
            local[ident] = source, _private(source, LIMIT)

    targets = {}
    with tempfile.TemporaryDirectory(prefix="buzz-charter-", dir="/tmp") as temp:
        git = _Git(Path(temp), repository, doc)
        files = {name: git.file(name) for name in sorted(paths)}
        for ident, entry in sorted(agents.items()):
            parts = [({"kind": kind, "path": name}, files[name])
                     for kind, names in (("shared", doc["shared"]), ("role", roles[entry["role"]])) for name in names]
            if ident in local:
                parts.append(({"kind": "local"}, local[ident][1]))
            sources = [{**source, "sha256": sha256(data).hexdigest(), "bytes": len(data)} for source, data in parts]
            targets[ident] = {"role": entry["role"], "owner": entry["owner"], "check": entry["check"],
                              "sources": sources, "text": _text(b"\n\n".join(data for _, data in parts))}
        plan = validate({"commit": doc["commit"], "branch": doc["branch"],
                         "approval": sha256(raw).hexdigest(), "targets": targets})
        git.check_branch()
        # An operator edit during a long Git read invalidates the whole preview.
        require(all(_private(source, LIMIT) == data for source, data in local.values()),
                "A local exception changed during assembly. Review it and preview again.")
        require(_private(path, 131072) == raw, "The manifest changed during assembly. Review it and preview again.")
    return plan


def load(path, *, state_dir=None):
    """Re-resolve the approval, branch and private exceptions on every call."""
    try:
        path = _path(str(Path(path).absolute()))
        raw = _private(path, 131072)
        return _assemble(path, raw, json.loads(raw.decode(), object_pairs_hook=_unique), state_dir)
    except (OSError, ValueError, RecursionError):
        raise Error("charter_source", INVALID) from None


def validate(plan):
    """Check a private pinned plan offline, including the exact source boundaries."""
    require(isinstance(plan, dict) and set(plan) == {"commit", "branch", "approval", "targets"}
            and _hash(plan["approval"]) and isinstance(plan["targets"], dict) and 1 <= len(plan["targets"]) <= MAX_TARGETS)
    _revision(plan)
    groups = {}
    digests = {}
    for ident, target in plan["targets"].items():
        require(isinstance(target, dict) and set(target) == {"role", "owner", "check", "text", "sources"}
                and isinstance(target["sources"], list) and 2 <= len(target["sources"]) <= 33
                and config.text(target["text"], LIMIT))
        _assignment(ident, target)
        try:
            data = target["text"].encode()
        except UnicodeError:
            raise Error("charter_source", TEXT) from None
        require(len(data) <= LIMIT, TEXT)
        paths = {"shared": [], "role": []}
        pos = 0
        for i, source in enumerate(target["sources"]):
            require(isinstance(source, dict) and set(source) >= {"kind", "bytes", "sha256"}
                    and type(source["bytes"]) is int and 0 < source["bytes"] <= LIMIT)
            if i:
                require(data[pos:pos+2] == b"\n\n")
                pos += 2
            part = data[pos:pos+source["bytes"]]
            pos += source["bytes"]
            require(sha256(part).hexdigest() == source["sha256"])
            _text(part)
            kind = source["kind"]
            if kind == "local":
                require(len(source) == 3 and i == len(target["sources"]) - 1)
            else:
                require(kind in ("shared", "role") and len(source) == 4 and _name(source.get("path")))
                require(kind == "role" or not paths["role"])
                paths[kind].append(source["path"])
                require(digests.setdefault(source["path"], source["sha256"]) == source["sha256"])
        require(pos == len(data) and len(digests) <= 128 and set(paths["shared"]).isdisjoint(paths["role"]))
        for kind, names in paths.items():
            _files(names)
            key = None if kind == "shared" else target["role"]
            require(groups.setdefault(key, names) == names)
    return plan
