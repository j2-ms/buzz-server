"""Opt-in capture of only the configuration and local prompt for operator review."""
import base64
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import stat

from . import config, recovery_target as files, worker_payload
from .errors import Error


# Leave room for ASCII framing in the 64 KiB sudo transport. Each invocation
# rechecks both inputs, so a concurrent edit cannot silently splice two versions.
PAGE = 32768
CAPTURE = r'''
import base64

def capture_page():
    raw = sys.stdin.buffer.read(65537)
    require(len(raw) <= 65536)
    binding, expected, page = parse(raw)
    home, path = check_account(binding)
    require(type(page) is int and 0 <= page <= 4)
    root = os.open("/", DIRECTORY)
    try:
        agent = Path("state/agents") / binding["id"]
        with folder(root, home.relative_to("/"), trusted_home=True) as uid:
            with folder(uid, path / agent) as fd:
                doc = parse(read(fd, "definition.json", 131072)[1])
                candidate = validate(doc["config"])
                validate_relay_transport(candidate["relay_url"])
                require(candidate["harness"]["kind"] == "pi")
                require(candidate["prompt_file"] == str(home / path / agent / "user-prompt.txt"))
                require(encode(doc) == encode({**expected, "config": candidate}))
                prompt = read(fd, "user-prompt.txt", 65536)[1]
                require(text(prompt.decode(), 65536, True))
    finally:
        os.close(root)
    candidate["prompt_file"] = "/user-prompt.txt"
    config = json.dumps(candidate, sort_keys=True, ensure_ascii=False).encode()
    require(len(config) <= 65536)
    data = config + b"\n" + prompt
    start = page * PAGE
    print(base64.b64encode(hashlib.sha256(data).digest() + data[start:start + PAGE]).decode("ascii"))

try:
    capture_page()
except Exception:
    print("unavailable")
'''


def _read(commands, doc):
    # Reuse only the trusted account walker and file readers. The target never
    # imports its installed worker, or receives a path or script from the agent.
    readers = worker_payload.source("recovery_target").split("\ndef definition(", 1)[0]
    validators = worker_payload.source("config").replace("from .errors import Error", worker_payload.source("errors"))
    program = readers.replace("from .identity import public, decode_key, verify_full_grant", validators) + f"\nPAGE = {PAGE}\n" + CAPTURE
    expected = {"version": 1, **{key: doc[key] for key in ("id", "identity", "desired", "revision")}}
    files.require(doc["phase"] == "ready" and doc["harness"] == "pi" and doc["id"] == commands.binding.id)
    data, digest = bytearray(), None
    for page in range(5):
        request = json.dumps([commands.binding.document(), expected, page]).encode()
        raw = commands.target(program, input=request)
        files.require(len(raw) <= 65536)
        response = base64.b64decode(raw.removesuffix(b"\n"), validate=True)
        files.require(32 <= len(response) <= PAGE + 32)
        if page == 0:
            digest = response[:32]
        files.require(response[:32] == digest)
        data.extend(response[32:])
        if len(response) < PAGE + 32:
            break
    files.require(len(data) <= 131073 and sha256(data).digest() == digest)
    raw, newline, prompt = bytes(data).partition(b"\n")
    files.require(newline and len(raw) <= 65536 and len(prompt) <= 65536 and config.text(prompt.decode(), 65536, True))
    candidate = config.validate(files.parse(raw))
    config.validate_relay_transport(candidate["relay_url"])
    files.require(candidate["prompt_file"] == "/user-prompt.txt" and candidate["harness"]["kind"] == "pi"
                  and config.bridge_options(candidate) == config.bridge_options(doc)
                  and config.sender_policy(candidate) == config.sender_policy(doc))
    return candidate, prompt


@contextmanager
def _parent(output):
    files.require(output.name and ".." not in output.parts and config.absolute(str(output / "prompt.txt")))
    fd = os.open("/", files.DIRECTORY)
    try:
        for name in output.parent.relative_to("/").parts:
            child = os.open(name, files.DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
            info = os.fstat(fd)
            sticky = info.st_uid == 0 and info.st_mode & stat.S_ISVTX
            files.require(info.st_uid in (0, os.getuid()) and (sticky or not info.st_mode & 0o022))
        try:
            os.stat(output.name, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            yield fd
        else:
            raise FileExistsError()
    finally:
        os.close(fd)


def capture(lifecycle, doc, output: Path) -> None:
    """Capture private review inputs, without approving them or changing the agent."""
    try:
        output = output.absolute()
        with _parent(output) as parent:
            try:
                candidate, prompt = _read(lifecycle.commands, doc)
                candidate["prompt_file"] = str(output / "prompt.txt")
                raw = (json.dumps(candidate, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()
            except (KeyError, ValueError, TypeError, RecursionError, files.Rejected):
                raise Error("recovery_capture", "Check the Pi definition, local prompt, ownership and pending changes. "
                            "Capture requires a complete configuration without an owner grant.") from None
            os.mkdir(output.name, 0o700, dir_fd=parent)
            with files.folder(parent, output.name) as fd:
                tree = {"prompt.txt": (0o600, prompt), "config.json": (0o600, raw)}
                files.write_tree(fd, tree)
                files.verify_tree(fd, tree)
            os.fsync(parent)
    except (OSError, ValueError, files.Rejected):
        raise Error("recovery_capture", "Choose a new output directory under a trusted, writable parent. "
                    "Keep any partial review files private. Never reuse a directory or follow a link.") from None
