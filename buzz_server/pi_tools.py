"""Prepare Pi once, as the operator. Only sealed, separately pinned files reach sudo."""
import base64
import contextlib
import hashlib
import http.client
import io
import json
import lzma
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import signal
import ssl
import stat
import subprocess
import tarfile

from .errors import Error


NODE = "24.24.0"
NODE_NAME = f"node-v{NODE}-linux-x64"
NODE_PATH = f"/dist/v{NODE}/{NODE_NAME}.tar.xz"
NODE_BYTES = 32331820
NODE_SHA256 = "e18f625c59096773a08eabc889e41a9b44a265478ca3ad36441b66f8216dde17"
LIB = Path("/usr/local/lib")
BIN = Path("/usr/local/bin")
SYSTEM = Path("/usr/bin")
# One shared npm dependency tree. Publish only the missing entry points.
ENTRIES = {
    "node": ("node", "bin/node"),
    "pi": ("pi", "node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js"),
    "pi_acp": ("pi", "node_modules/pi-acp/dist/index.js"),
}
EXECUTABLES = {entry for _, entry in ENTRIES.values()}
MAX_BYTES = 160 * 1024 * 1024
MAX_MEMBERS = 20000
SOURCE = {"node": "nodejs.org", "pi": "registry.npmjs.org"}
SYSTEM_TOOLS = ("mkdir", "tar", "mv", "ln", "rm")


def require(ok):
    if not ok:
        raise Error("pi_tools_unverified", "A Pi download or host file failed verification. "
                    "Run buzz-server prepare again. If this repeats, ask the administrator to check "
                    "the download sources and installed files.")


def npm_path(package, version):
    # Both arguments come from the release, never from the network or user.
    require(re.fullmatch(r"(?:@[a-z0-9.-]+/)?[a-z0-9.-]+", package)
            and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version))
    return f"/{package}/-/{package.split('/')[-1]}-{version}.tgz"


@contextlib.contextmanager
def downloads():
    """Fixed public sources. No redirects, caller proxy, ambient CA or credentials."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cafile="/etc/ssl/certs/ca-certificates.crt")
    connections = {}

    def get(host, path, limit):
        require(host in SOURCE.values() and path.startswith("/") and 0 < limit <= NODE_BYTES)
        # Reuse a TLS connection for the npm tree. Retry a closed keep-alive once.
        if host not in connections:
            connections[host] = http.client.HTTPSConnection(host, timeout=15, context=context)
        client = connections[host]
        for attempt in range(2):
            try:
                client.request("GET", path)
                with client.getresponse() as response:
                    if response.status != 200:
                        raise OSError()
                    return response.read(limit + 1)
            except (http.client.RemoteDisconnected, ConnectionResetError, BrokenPipeError):
                client.close()
                if attempt:
                    raise

    def expired(*_):
        raise TimeoutError()

    previous = signal.signal(signal.SIGALRM, expired)
    try:
        # Bound DNS, slow responses and the complete set of downloads together.
        signal.setitimer(signal.ITIMER_REAL, 240)
        yield get
    except (OSError, http.client.HTTPException):
        raise Error("pi_download_failed", "Could not fetch the Pi tools. Check free space and direct "
                    "HTTPS access to nodejs.org and registry.npmjs.org. Retry buzz-server prepare.") from None
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
        for client in connections.values():
            client.close()


def fingerprint(records):
    return hashlib.sha256(json.dumps(sorted(records), separators=(",", ":")).encode()).hexdigest()


class HashedReader:
    def __init__(self, source):
        self.source = source
        self.digest = hashlib.sha256()

    def read(self, size):
        data = self.source.read(size)
        self.digest.update(data)
        return data


class Bundle:
    """Re-encode regular files only. No vendor headers, links, modes or install scripts."""

    def __init__(self, output):
        self.output = output
        self.files = set()
        self.directories = set()
        self.total = 0
        self.records = []

    def add(self, path, member, source):
        require(re.fullmatch(r"[-a-zA-Z0-9_@./]+", path) and len(path) <= 200
                and not set(path.split("/")) & {"", ".", ".."}
                and path not in self.files and path not in self.directories
                and member.type in (tarfile.REGTYPE, tarfile.AREGTYPE) and not member.issparse()
                and 0 <= member.size <= MAX_BYTES - self.total)
        self.total += member.size
        # Include parent directories explicitly so the sudo umask cannot change them.
        for parent in reversed(PurePosixPath(path).parents[:-1]):
            directory = str(parent)
            if directory not in self.directories:
                require(directory not in self.files)
                self.directories.add(directory)
                info = tarfile.TarInfo(directory)
                info.type, info.mode = tarfile.DIRTYPE, 0o755
                self.output.addfile(info)
                self.records.append((directory, 0o755, 0, ""))
        require(len(self.records) < MAX_MEMBERS)
        self.files.add(path)
        info = tarfile.TarInfo(path)
        info.mode = 0o755 if path in EXECUTABLES else 0o644
        info.size = member.size
        with source.extractfile(member) as stream:
            reader = HashedReader(stream)
            self.output.addfile(info, reader)
        self.records.append((path, info.mode, info.size, reader.digest.hexdigest()))

    def node(self, data):
        require(len(data) == NODE_BYTES and hashlib.sha256(data).hexdigest() == NODE_SHA256)
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:xz") as source:
            for member in source:
                if member.name in (NODE_NAME + "/bin/node", NODE_NAME + "/LICENSE"):
                    self.add(member.name.split("/", 1)[1], member, source)
        require(self.files == {"bin/node", "LICENSE"})

    def package(self, pin, data):
        install, _, size, integrity = pin
        require(len(data) == size and base64.b64encode(hashlib.sha512(data).digest()).decode() == integrity)
        package = install.split("/node_modules/")[-1]
        prefix = package.split("/")[-1] if package.startswith("@types/") else "package"
        root = "node_modules/" + install + "/"
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as source:
            for member in source:
                if member.isdir():
                    continue
                require(member.name.startswith(prefix + "/"))
                # These two tarballs also include a byte-identical ./ alias.
                if package in ("agent-base", "https-proxy-agent") and member.name == "package/./dist/index.js":
                    other = source.getmember("package/dist/index.js")
                    require(member.isreg() and other.isreg() and member.size == other.size <= 8192)
                    with source.extractfile(member) as alias, source.extractfile(other) as canonical:
                        require(alias.read() == canonical.read())
                    continue
                relative = member.name[len(prefix) + 1:]
                require("node_modules" not in relative.split("/"))
                self.add(root + relative, member, source)
        require(root + "package.json" in self.files)


def assemble(kind, stream, get, pins, progress=None):
    """Build the same deterministic, link-free tar as the maintainer's pin tool."""
    with tarfile.open(fileobj=stream, mode="w", format=tarfile.USTAR_FORMAT) as output:
        bundle = Bundle(output)
        if kind == "node":
            bundle.node(get(SOURCE[kind], NODE_PATH, NODE_BYTES))
        else:
            for index, pin in enumerate(pins, 1):
                install, version, size, _ = pin
                path = npm_path(install.split("/node_modules/")[-1], version)
                if progress and index % 30 == 0:
                    progress(f"Checking Pi packages ({index} of {len(pins)})…")
                bundle.package(pin, get(SOURCE[kind], path, size))
            require(EXECUTABLES - {"bin/node"} <= bundle.files)
    return fingerprint(bundle.records)


def archive_hash(stream):
    stream.seek(0)
    digest = hashlib.file_digest(stream, "sha256").hexdigest()
    stream.seek(0)
    return digest


@contextlib.contextmanager
def sealed(kind, get, progress=None):
    """Lock the exact bytes against writes before verification and sudo."""
    import fcntl
    with os.fdopen(os.memfd_create("buzz-pi", os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING), "w+b") as stream:
        try:
            tree = assemble(kind, stream, get, PACKAGES, progress)
            stream.flush()
            fcntl.fcntl(stream, fcntl.F_ADD_SEALS,
                        fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL)
            require((archive_hash(stream), tree) == HASHES[kind])
        except (tarfile.TarError, lzma.LZMAError, EOFError, ValueError, OverflowError):
            require(False)
        yield stream


def root_for(kind):
    return LIB / f"buzz-server-{kind}-{HASHES[kind][1][:16]}"


def verify_tree(root, kind, uid=0):
    """Verify all deployed paths and bytes, including transitive modules and modes."""
    records = []
    total = 0

    def walk(directory):
        nonlocal total
        info = directory.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == uid and stat.S_IMODE(info.st_mode) == 0o755)
        for path in directory.iterdir():
            name = path.relative_to(root).as_posix()
            require(len(name) <= 200 and name.isascii() and len(records) < MAX_MEMBERS)
            info = path.lstat()
            if stat.S_ISDIR(info.st_mode):
                records.append((name, 0o755, 0, ""))
                walk(path)
            else:
                mode = 0o755 if name in EXECUTABLES else 0o644
                total += info.st_size
                require(total <= MAX_BYTES and stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                        and info.st_uid == uid and stat.S_IMODE(info.st_mode) == mode)
                with path.open("rb") as stream:
                    records.append((name, mode, info.st_size, hashlib.file_digest(stream, "sha256").hexdigest()))

    walk(root)
    require(fingerprint(records) == HASHES[kind][1])


def check_entries(root, kind, *, uid=0):
    """Check usability after verifying the tree and before adding any launchers."""
    from . import pi, runtime
    for name, (bundle, entry) in ENTRIES.items():
        if bundle != kind:
            continue
        target = root / entry
        # A regular mode-0755 file can still be on a noexec filesystem.
        if not os.access(target, os.X_OK):
            raise Error("pi_tools_unusable", f"Cannot run {name.replace('_', '-')} from {LIB}. "
                        "Ask the administrator to check mount permissions or provide the tools.")
        if name == "node":
            # Probe only the verified Node binary, never via sudo or the caller's PATH.
            require(runtime.read_node_version(target) == tuple(map(int, NODE.split("."))))
        else:
            pi.manifest_version(target, *pi.PACKAGES[name], uid=uid)


def present(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def trusted(directory):
    for path in (*reversed(directory.parents), directory):
        info = path.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022)


def label(name, version):
    return {"node": "Node.js", "pi": "Pi", "pi_acp": "pi-acp"}[name] + " " + version


def locations(name):
    launcher = name.replace("_", "-")
    return BIN / launcher, SYSTEM / launcher


def unverified_link(name, launcher, available):
    """An older Buzz installation is not an independent admin-managed package."""
    if not launcher.is_symlink():
        return False
    # Allow relative npm-style links without following untrusted descendants.
    raw = os.path.normpath(launcher.parent / launcher.readlink())
    target = Path("/" + raw.lstrip("/"))
    if not target.is_relative_to(LIB):
        return False
    parts = target.relative_to(LIB).parts
    if parts and parts[0].lstrip(".").startswith(("buzz-server-pi-", "buzz-server-node-")):
        kind, entry = ENTRIES[name]
        return kind not in available or target != root_for(kind) / entry
    return False


def inspect_entry(name, available):
    """Use the same version and trust checks as preflight. Never probe a hidden tool."""
    from . import pi, runtime
    local, system = locations(name)
    try:
        has_local = present(local)
    except OSError:
        return {"path": str(local), "status": "inaccessible"}, None
    try:
        has_system = present(system)
    except OSError:
        return {"path": str(system), "status": "inaccessible"}, None
    launcher = system if name == "node" and has_system and not has_local else local
    check = {"path": str(launcher)}
    if has_local and has_system:
        check["shadows"] = str(system)
    if not has_local and not has_system:
        return {**check, "status": "missing"}, None
    if not has_local and name != "node":
        return {**check, "status": "conflict", "would_shadow": str(system)}, None
    try:
        if unverified_link(name, launcher, available):
            return {**check, "status": "unverified"}, None
    except OSError:
        return {**check, "status": "inaccessible"}, None
    try:
        return {**check, "status": "ready"}, pi.installed(name)
    except pi.ManifestError as exc:
        return {**check, "status": exc.reason}, None
    except Error:
        status = "unsafe"
        if not os.access(launcher, os.X_OK):
            status = "inaccessible"
        elif name == "node":
            # Distinguish a failed version probe from a failed trust check
            # without running Node twice or interpreting subprocess output.
            with contextlib.suppress(Error):
                runtime.check_system_tool(str(launcher))
                status = "incompatible"
        return {**check, "status": status}, None


def repair(name, check):
    from . import pi
    path = check["path"]
    status = check["status"]
    if status == "unverified":
        message = (f"This release cannot verify the Buzz Server installation at {path}. "
                   "Check the previous installation before replacing it.")
    elif status == "conflict":
        message = (f"Adding {path} would hide {check['would_shadow']}. "
                   "Review who uses that installation before providing the required version.")
    elif status == "inaccessible":
        files = "file permissions" if name == "node" else "package.json access"
        message = f"Cannot access or run {path}. Check the link target, {files} and execute permissions."
    elif status == "unsafe":
        message = (f"Unsafe installation at {path}. Check root ownership and look for group or "
                   "public write access on files and parent directories.")
    elif name == "node":
        message = f"{path} failed the version check. Provide Node.js 22.19.0 or newer."
    else:
        _, package, _, version = pi.PACKAGES[name]
        message = f"Incompatible package at {path}. Check the launcher and package.json for {package}@{version}."
    if "shadows" in check:
        message += f" This path takes precedence over {check['shadows']}, which was not checked."
    return message


def inspect():
    """Read-only inventory. No npm, package scripts, user PATH, network or sudo."""
    from . import dependencies, pi
    found, missing, blocked, available, checks = {}, [], [], [], {}
    damaged = set()
    for kind in SOURCE:
        root = root_for(kind)
        try:
            if present(root):
                trusted(LIB)
                verify_tree(root, kind)
                available.append(kind)
        except (OSError, Error):
            damaged.add(kind)
    for name, (kind, _) in ENTRIES.items():
        check, version = inspect_entry(name, available)
        checks[name] = check
        if version is not None:
            found[name] = version
            continue
        expected = NODE if name == "node" else pi.PACKAGES[name][3]
        if name == "node" and check["status"] != "missing":
            expected = "22.19.0+"
        missing.append(label(name, expected))
        if check["status"] != "missing":
            blocked.append(repair(name, check))
        elif kind in damaged:
            # An unused tree cannot invalidate an independent installation.
            # It does block a missing launcher that would need to reuse it.
            message = f"Check the files and permissions under {root_for(kind)}."
            if message not in blocked:
                blocked.append(message)
    if missing:
        try:
            dependencies.supported()
        except Error as exc:
            blocked.append(str(exc))
        for directory in (BIN, LIB, SYSTEM):
            try:
                trusted(directory)
            except (OSError, Error):
                blocked.append(f"Check that {directory} and its parents are safe, root-owned directories.")
        for name in ("sudo", *SYSTEM_TOOLS):
            if not os.access(SYSTEM / name, os.X_OK):
                blocked.append(f"Provide {SYSTEM / name}.")
    return {"ready": not missing and not blocked, "found": found, "missing": missing,
            "blocked": blocked, "available": available, "checks": checks}


def plan(state_dir):
    report = inspect()
    if state_dir is not None and not report["ready"]:
        from .fleet import pi_impact
        return {**report, "impact": pi_impact(state_dir, node="node" not in report["found"])}
    return report


# Only the unprivileged account runs this probe. It reads no account files
# and never loads Node, Pi, the adapter, a user environment or a model.
ACCESS_PROBE = """
import os, sys
uid, gid = map(int, sys.argv[1:3])
if not (0 < uid == os.getuid() == os.geteuid() and 0 < gid == os.getgid() == os.getegid()):
    sys.exit(1)
node, pi, adapter = sys.argv[3:]
script = os.R_OK | os.X_OK
print(int(os.access(node, os.X_OK)), int(os.access(pi, script)), int(os.access(adapter, script)), sep="")
"""


def check_access(entry, report, *, interactive):
    """One explicit UID transition, before an agent or binding need exist."""
    from . import account_commands, accounts, terminal

    def revalidate():
        if accounts.account(entry.pw_name) != entry:
            accounts.refused()

    revalidate()
    if interactive:
        terminal.progress(f"Checking launcher permissions as {entry.pw_name} with sudo…")
        account_commands.validate_sudo()
        revalidate()
    uid, gid = str(entry.pw_uid), str(entry.pw_gid)
    paths = [report["checks"][name]["path"] for name in ("node", "pi", "pi_acp")]
    command = ["/usr/bin/sudo", "--non-interactive", "--user=#" + uid, "--group=#" + gid,
               "--", "/usr/bin/env", "-i", "PATH=/usr/bin:/bin", "LANG=C.UTF-8",
               "/usr/bin/python3", "-IBS", "-c", ACCESS_PROBE, uid, gid, *paths]
    try:
        result = account_commands.run(command, env=account_commands.CLEAN_ENV.copy(), cwd="/",
                                      umask=0o077, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        result = None
    revalidate()
    if not result or result.returncode or not re.fullmatch(rb"[01]{3}\n", result.stdout):
        raise Error("account_command_failed", f"Could not check permissions as {entry.pw_name}. "
                    "Check sudo access with your administrator or run /usr/bin/sudo --validate in this terminal.")
    failed = [path for path, bit in zip(paths, result.stdout) if bit == ord("0")]
    if failed:
        raise Error("prerequisite_missing", f"{entry.pw_name} cannot use " + ", ".join(failed)
                    + ". Ask the administrator to check directory traversal, launcher permissions "
                    "and read access to the scripts. No reinstall is required for a permission change.")
    if inspect() != report:
        raise Error("pi_tools_changed", "The shared tools changed during the check.")


def doctor(entry, state_dir, *, access, verbose, interactive):
    from . import pi
    again = f"buzz-server doctor --account {entry.pw_name} --harness pi"
    if access:
        again += " --check-access"
    try:
        tools = plan(state_dir)
        if not tools["ready"]:
            message = describe(tools, verbose=verbose, retry=False)
            if not tools["blocked"]:
                message += "\nWith your administrator's approval, add the missing tools with\n  buzz-server prepare"
            raise Error("prerequisite_missing", message)
        if access:
            check_access(entry, tools, interactive=interactive)
        return {**pi.report(tools["found"]), "checks": tools["checks"], "account_access_checked": access}
    except Error as exc:
        raise Error(exc.code, f"{exc}\nCheck again with\n  {again}") from None


def pending(report):
    return [name for name in ENTRIES if name not in report["found"]]


def needed(report):
    return [kind for kind in SOURCE if kind not in report["available"]
            and any(ENTRIES[name][0] == kind for name in pending(report))]


def describe(report, *, verbose=False, retry=True):
    lines = []
    if report["found"]:
        lines.append("Found " + ", ".join(label(*item) for item in report["found"].items()) + ".")
    if report["missing"]:
        lines.append("Need " + ", ".join(report["missing"]) + ".")
    if impact := report.get("impact"):
        if impact["pi_workers"]:
            lines.append("Your Pi workers share these tools: " + ", ".join(impact["pi_workers"]) + ".")
        if impact["possible_node_workers"]:
            lines.append("Other workers may use Node.js: " + ", ".join(impact["possible_node_workers"]) + ".")
        if impact.get("state_missing"):
            lines.append("No saved worker inventory here. Check with others before changing this host.")
        elif not impact["complete"]:
            lines.append("I couldn't check every worker. Check buzz-server fleet before changing shared tools.")
        else:
            lines.append("Changes affect the whole host. Check with other operators too.")
    if report["blocked"]:
        lines.append("Ask your host administrator to review these checks. Existing tools stay in place.")
        lines.extend("  " + message for message in report["blocked"])
        if retry:
            lines.append("Then try again with buzz-server prepare.")
    if verbose:
        for name in report["found"]:
            check = report.get("checks", {}).get(name, {})
            line = f"  {check.get('path', locations(name)[0])}"
            if "shadows" in check:
                line += f" takes precedence over {check['shadows']} (not checked)"
            lines.append(line)
        if not report["blocked"]:
            for kind in needed(report):
                lines.append(f"  {SOURCE[kind]} → {root_for(kind)}")
        lines.append("This checks the host tools only. It sends nothing to a model or Buzz.")
    return "\n".join(lines)


def _sudo(*command, stdin=None):
    """A fixed OS command or operator validation. Never pass vendor or project code."""
    from .account_commands import CLEAN_ENV
    from .account_process import run
    require(not command or command[0] in {"/usr/bin/" + name for name in SYSTEM_TOOLS})
    require((stdin is not None) == (command[:1] == ("/usr/bin/tar",)))
    argv = ["/usr/bin/sudo"]
    argv += ["--non-interactive", "--", *map(str, command)] if command else ["--validate"]
    try:
        result = run(argv, env=CLEAN_ENV.copy(), cwd="/", umask=0o077,
                     stdin=stdin if stdin is not None else subprocess.DEVNULL,
                     capture_output=bool(command), timeout=120)
        if result.returncode == 0:
            return
    except (OSError, subprocess.TimeoutExpired):
        pass
    if not command:
        raise Error("pi_install_failed", "Sudo did not authorize the installation. Use your operator login "
                    "or ask the host administrator to provide the tools. Retry buzz-server prepare.")
    raise Error("pi_install_failed", "Could not complete the host change with sudo. "
                "Ask the administrator to check permissions and space in /usr/local, then retry buzz-server prepare. "
                "Verified tools can be reused.")


def tar_command(stage):
    return ["/usr/bin/tar", "--extract", "--file=-", "--no-same-owner", "--same-permissions",
            "--keep-old-files", "--directory", str(stage)]


def publish(kind, stream):
    """Stage an entire verified tree before any launcher points to it."""
    import fcntl
    # Check the sealed descriptor at the authority boundary too, independently
    # of download verification. Only the pinned bytes may reach the extractor.
    immutable = fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK
    require(fcntl.fcntl(stream, fcntl.F_GET_SEALS) & immutable == immutable
            and archive_hash(stream) == HASHES[kind][0])
    trusted(LIB)
    destination = root_for(kind)
    require(not present(destination))
    stage = LIB / (".buzz-server-" + kind + "-" + secrets.token_hex(16))
    _sudo("/usr/bin/mkdir", "-m", "0755", "--", stage)
    trusted(stage)
    initial = stage.lstat()
    try:
        _sudo(*tar_command(stage), stdin=stream)
        verify_tree(stage, kind)
        _sudo("/usr/bin/mv", "-T", "--no-clobber", "--", stage, destination)
        require(not present(stage) and os.path.samestat(initial, destination.lstat()))
    finally:
        # Only the unique, just-created stage, never a published or foreign tree.
        if present(stage) and os.path.samestat(initial, stage.lstat()):
            with contextlib.suppress(Error):
                _sudo("/usr/bin/rm", "--recursive", "--one-file-system", "--", stage)


def install(report, progress, *, state_dir=None):
    from . import dependencies, terminal
    terminal.require_terminal()
    dependencies.supported()
    with contextlib.ExitStack() as staging:
        bundles = {}
        if needed(report):
            with downloads() as get:
                for kind in needed(report):
                    progress(f"Downloading and checking {'Node.js' if kind == 'node' else 'Pi and pi-acp'}…")
                    bundles[kind] = staging.enter_context(sealed(kind, get, progress))
        progress("Authorizing the host changes. Sudo may ask for your password.")
        _sudo()
        # Approval covers only this set of changes. A concurrent installer or
        # an updated admin installation requires a fresh review.
        if plan(state_dir) != report:
            raise Error("pi_tools_changed", "The tools or affected workers changed. Run buzz-server prepare to review them.")
        progress("Installing and checking the shared tools…")
        for kind, stream in bundles.items():
            publish(kind, stream)
        # Include previously published trees left by an interrupted attempt.
        # Check every candidate before exposing even the first launcher.
        names = pending(report)
        trusted(LIB)
        for kind in dict.fromkeys(ENTRIES[name][0] for name in names):
            root = root_for(kind)
            verify_tree(root, kind)
            check_entries(root, kind)
        if any(present(path) for name in names for path in locations(name)):
            raise Error("pi_tools_changed", "The installed tools changed. Run buzz-server prepare to review them.")
        for name in names:
            kind, entry = ENTRIES[name]
            trusted(BIN)
            trusted(SYSTEM)
            local, other = locations(name)
            require(not present(local) and not present(other))
            _sudo("/usr/bin/ln", "-sT", "--", root_for(kind) / entry, local)
    final = inspect()
    if not final["ready"]:
        raise Error("prerequisite_missing", describe(final))
    return final


def prepare(*, verbose=False, state_dir=None):
    from . import terminal
    report = plan(state_dir)
    if report["blocked"]:
        raise Error("prerequisite_missing", describe(report, verbose=verbose))
    if report["ready"]:
        return True
    terminal.require_terminal()
    terminal.say(describe(report, verbose=verbose))
    terminal.say("Node.js runs Pi. The pi-acp adapter connects Pi to Buzz.")
    kinds = needed(report)
    if kinds:
        size = sum(NODE_BYTES if k == "node" else sum(p[2] for p in PACKAGES) for k in kinds)
        sources = " and ".join(SOURCE[k] for k in kinds)
        terminal.say(f"Download and verify {size / 1_000_000:.0f} MB from {sources}.")
    names = ", ".join(name.replace("_", "-") for name in pending(report))
    terminal.say(f"Use sudo for permission to add shared tools under {LIB} and link {names} in {BIN}. "
                 "Your administrator must approve the sources and maintain these tools.")
    if not terminal.confirm("Install for everyone on this host?"):
        return False
    try:
        install(report, terminal.progress, state_dir=state_dir)
    except OSError:
        raise Error("pi_install_failed", "Check host permissions, memory and free space, then retry "
                    "buzz-server prepare. Verified tools can be reused.") from None
    return True


# Generated by scripts/pin_pi_tools.py. Review every pin before updating.
# SHA-256 of the canonical install archive, then the deployed tree.
HASHES = {
    "node": ("7987e15d6627dd91180b17ede23694a824816af627480b2da63d7c6b2b1b5fad",
             "ff5b7f49de24bc65bcf98955d932662cd941357a204059ee27d7328744fc99f1"),
    "pi": ("782a0e2a96c963ac0b79a35cd61c904993441f1bc8665188487b1f79dc0209e2",
             "32cf0f1de9f5b792db63191a0acf7eb51d9a95a87fed1ea53e75a40c2e1925aa"),
}
# npm install path below node_modules, version, bytes and SHA-512 (base64).
PACKAGES = (
    ("@agentclientprotocol/sdk", "0.26.0", 157348, "ialrcI+RzKOYe+fw+TfpyTdRmEoqIkXLlwbTi6XgaXXfdhNcdod7TmE1VsTnG3yTlox8TMTSMQgWbLLbz3r86Q=="),
    ("@anthropic-ai/sdk", "0.129.0", 1634005, "MH7LB20kNpGLUpPTe2OG5XvL/KhX8HUO9XyBaFjgFk6TLS4Xjt0VPIuMKywe7POKKPslX+QxSlVok9e+8kG5Nw=="),
    ("@aws-sdk/client-bedrock-runtime", "3.1127.0", 118992, "IDl/lrPb90aH+pZFHGNDmgH9nAUQj5PlZH1sJ3w7RikctyjHSnY3oNjZhrLoaBoQn/rNK0zsP6OHEqEhj2tdLA=="),
    ("@aws-sdk/core", "3.982.2", 99208, "HfR8wRRXRAXC1/baKX3oLhTd9oky9ZRaDLSRFx8wufNH0eiOgLBbiaaJ6cInbNePQ5Udl4dlP8KqX7f4wScFQg=="),
    ("@aws-sdk/credential-provider-env", "3.972.91", 6300, "GgRdYPoGrkkcNMs7PNdLuHpDsavV2MCk8EsVItNBIfjokkHVt1fQxNlXky+DvqRCJRUFwn4czcIqyLlbyKHBVA=="),
    ("@aws-sdk/credential-provider-http", "3.973.2", 5221, "6JhXZoHPcwtdS8e6F9Khlh+TIR/ZsqYLNUmlzXSNOTSHO5azJrn122OynhsDHHAdKT4tItU8MCmBygqDXzMTpA=="),
    ("@aws-sdk/credential-provider-http/node_modules/@smithy/node-http-handler", "4.14.2", 29107, "i1uORV1v3qBqP43ayRKzIdm1q5x14tf8N4Dd06/QUX1Szm6VxHMrTsu20X5E63UFsaNZCRjI4SXG0jDmqYa+3w=="),
    ("@aws-sdk/credential-provider-ini", "3.974.2", 12794, "3henlKD5rbOFFUR9S1ziuFHWMWm/S5uqm+cgfq6QBl2K0fOwdGRzjmQX/Kc1tExF/KZS+8Fw7jK/aWJfnuZmSw=="),
    ("@aws-sdk/credential-provider-login", "3.973.2", 6981, "Ly90DZaPvokalBRksHvd14g+ZXzAOUV7q/aUEpKdtkhEWtr8v7N2wXy9RV1lGoiPirDui7H1BPp75sEN/O+VNA=="),
    ("@aws-sdk/credential-provider-node", "3.972.82", 9828, "znDkEOGXB8W3kG1LJUKP3foBZY/9qLM0eil/DxWXSp37XsdsRLQHE/d/OaCGGVgKpA6znR38h/+INk8do1FjiA=="),
    ("@aws-sdk/credential-provider-process", "3.972.91", 7122, "vfehOZfYOy2w5u/YMaYUQQ685As9UBHSU34h3eksK7WBxdKvDQaqLpvzFt48GUK7RkJ/5454eDetJZcQ5sMR/Q=="),
    ("@aws-sdk/credential-provider-sso", "3.974.2", 9533, "Fb10YytbqRnzhVVdpEMoojbcuoKpg479fxLrh97Tv84PdEyLtvkJZ5nhvI7VruKxra7sMknJIXMSabY/+YGF6g=="),
    ("@aws-sdk/credential-provider-sso/node_modules/@aws-sdk/token-providers", "3.1197.0", 10175, "EpY4tCwWVPuP5f+w25TsKDt6UvewB/1PBbhb3KJp2+euNXkbW6OvcpBvwZfO5KYJnp5nYX4yc7u6oMCg+LsoZA=="),
    ("@aws-sdk/credential-provider-web-identity", "3.973.2", 9164, "bZLZZxkuDh0hmBQPKl+1PQTCMV+FhAo7zKt3VNQ1aJuKb6NN5kZUJMVK/LQgo9KEtBbRj7b4ISky3PGqPcd6bA=="),
    ("@aws-sdk/eventstream-handler-node", "3.972.46", 7496, "sV5uTbwvjuzQ2AKkreb6Pg1WUlAZhpl9h9nWEUNfk8qTKmCaIw0hFfTHu7HC1wwz7xmWwNy7na366CrZtWDryw=="),
    ("@aws-sdk/middleware-eventstream", "3.972.42", 6639, "j/nqd0qOWubeBC5JZgvWoLHXYWcuQuKyZSbWVuHhkZsgTnNsCm9c7A9YimiyojWhl4IwugGaZ4PWSn8DMGW9SQ=="),
    ("@aws-sdk/middleware-websocket", "3.972.73", 12792, "FVCX6boTzcf7RuXbjDphzVhjQXsDbl1Ap81DBI3aEt/BBZ/3SWAJo8pIaeOxtnRaBY6WYQriAwi7Hwo4OEHNXw=="),
    ("@aws-sdk/nested-clients", "3.998.10", 94590, "WMKqcts+bR+F6tWUuQD7k/B1W5swrHzB2sB0zrq+CqweUd6yLYsAPVHXXAeDZ43/yir0pJiWmmSZAb384JZ55g=="),
    ("@aws-sdk/nested-clients/node_modules/@smithy/node-http-handler", "4.14.2", 29107, "i1uORV1v3qBqP43ayRKzIdm1q5x14tf8N4Dd06/QUX1Szm6VxHMrTsu20X5E63UFsaNZCRjI4SXG0jDmqYa+3w=="),
    ("@aws-sdk/signature-v4-multi-region", "3.996.53", 8370, "Qsy2NibCVCoacZk3thQzWJ9OIsec64cCRhH+6vO/ugqty71Km/w+vnqX4dcJzj6ExaTmE4C1t6qei8Xg6I0W7w=="),
    ("@aws-sdk/token-providers", "3.1127.0", 10040, "Dv2TMWBshJ+tF6ahs2Sy5bh4Iabsd4GAQqVvE9XZmYmnoaVbpS2QKIKE/HRacc7bTtbjEEvP+laGzHvHlf1CiQ=="),
    ("@aws-sdk/types", "3.975.2", 15156, "i5x3rnVFwM3ILVRDwCYDEFME/ij1peaqXyS0QiQprTMlUSkjIDp/YQ54KvUkKSjowovJstHVkqafog25RzfTTg=="),
    ("@aws-sdk/xml-builder", "3.972.45", 9745, "sUQoJdm6x7UTNYZmHFG+gBiV7A66T+e4Olc1FupTmigT0wbARd/nmLZk0/KkC4qi9YXHE6RaALGiSZf0iETinQ=="),
    ("@aws/lambda-invoke-store", "0.3.0", 8318, "sl4Bm6yiMNYrZKkqqDFWN0UfnWhlS8ivKxrYl+6t0gCLrqr8y3B2IqZZbFRkfaVVp7C/baApyh71P+LeE1A2sQ=="),
    ("@babel/runtime", "7.29.20", 56189, "Q7uQeXR2XfuvErVZpkPQR71QDIuQ7jNCDgERD8JWLWyREcNj3MGHnt8DMstJPlCnwx5SwNcDsg7ZB/5GqcW+LQ=="),
    ("@earendil-works/pi-agent-core", "1.10.0", 63442, "dxsOeeJIWmTJyWPFvQkfCZcQCLlmqcmRRNnxjzJ6RbgedqqPqs1XfxyXgKd1zllgk7oXAk54Iw6tFb+1F6GC5g=="),
    ("@earendil-works/pi-ai", "1.10.0", 974856, "hLqgzg3X5kNHgNAHo38LX/er0U3nDpsoO/bWRpGu79LcHzXv95oN1kuGx3xJBBIOu4TdEWhbZ0os2Bz7DEon8g=="),
    ("@earendil-works/pi-codemode", "1.10.0", 154101, "IRnv8LrzH/6W7Eb84MZpOMZiMazBX6BrOvOeOGOoFVF09Aan7nAvv4RuFJ68PB33Jpt+GeZsdWKLqdA0ymXXBA=="),
    ("@earendil-works/pi-coding-agent", "1.10.0", 8130550, "9300XHCA+1ZeRH8QeDhA2JVKhDhRAtyUZ5/goIzDMy0dfmNH+K4/wtLZczrSy10KyULW3c2a6E8XLmHqr6rArg=="),
    ("@earendil-works/pi-mcp", "1.10.0", 195931, "GI0f3pUrA1i2wk3kVlMslHeRwc+euBygW2EiZTWrUxRdRxgVZUSy4Z8sq87YwDpzYnUd0y22Atmm9ZGvzQJyVA=="),
    ("@earendil-works/pi-schema", "1.10.0", 145278, "G3moKAoiX9rrv6OXdT4JFyOuzJB7rqbqWE2iYFS+gu0brg+vttdL3iitEoTqztcmPBVMHwtmCSt0fDE1f7WCBQ=="),
    ("@earendil-works/pi-telemetry", "1.10.0", 51975, "70R8gy/oSRns1e58w1JJQiQjOtWcUdd7+uw5JJmtwRXkPZRsQGsJsmrZVs2qzlzadUKv8eNS9H7E4odUTXIqHw=="),
    ("@earendil-works/pi-tui", "1.10.0", 567042, "EGXnXCExtIJ8Zl0VjSyeFz64rJ7Zu4Myheknr53R2AsfcPOrnoKbC1NlrNFK5H92B8S9SInXbOQVCMOWcsPIdg=="),
    ("@google/genai", "3.6.1", 2005050, "DQIkZkl+VoZc+RUSaJ41vRuywjQDpP0t/oUf5/ddQhNW6JsPjVULW2EgHmuJ1mrr6ACtrmUdPlqtNXF1yfKySg=="),
    ("@isaacs/nonrecursive-glob-match", "1.1.11", 55813, "sOusAQgGncjOTVw+B4F9fZOiyW4Azu+iMCg7zGOSCCUE6G3NgYL7FITkl2vb1sKbSTbZq+7vbd9OYqcGi4ls2g=="),
    ("@protobufjs/aspromise", "1.1.2", 2595, "j+gKExEuLmKwvz3OgROXtrJ2UG2x8Ch2YZUxahh+s1F2HZ+wAceUNLkvy6zKCPVRkU++ZWQrdxsUeQXmcg4uoQ=="),
    ("@protobufjs/base64", "1.1.2", 3245, "AZkcAA5vnN/v4PDqKyMR5lx7hZttPDgClv83E//FMNhR2TMcLUhfRUBHCmSl0oi9zMgDDqRUJkSxO3wm85+XLg=="),
    ("@protobufjs/codegen", "2.0.5", 3698, "zgXFLzW3Ap33e6d0Wlj4MGIm6Ce8O89n/apUaGNB/jx+hw+ruWEp7EwGUshdLKVRCxZW12fp9r40E1mQrf/34g=="),
    ("@protobufjs/eventemitter", "1.1.1", 3411, "vW1GmwMZNnL+gMRaovlh9yZX74kc+TTU3FObkkurpMaRtBfLP3ldjS9KQWlwZgraRE0+dheEEoAxdzcJQ8eXZg=="),
    ("@protobufjs/fetch", "1.1.1", 4454, "GpptLrs57adMSuHi3VNj0mAF8dwh36LMaYF6XyJ6JMWlVsc+t42tm1HSEDmOs3A8fC9yyeisgLhsTVQokOZ0zw=="),
    ("@protobufjs/float", "1.0.2", 6036, "Ddb+kVXlXst9d+R9PfTIxh1EdNkgoRe5tOX6t01f1lYWOvJnSPDBlG241QLzcyPdoNTsblLUdujGSE4RzrTZGQ=="),
    ("@protobufjs/path", "1.1.2", 2699, "6JOcJ5Tm08dOHAbdR3GrvP+yUUfkjG5ePsHYczMFLq3ZmMkAD98cDgcT2iA1lJ9NVwFd4tH/iSSoe44YWkltEA=="),
    ("@protobufjs/pool", "1.1.0", 2559, "0kELaGSIDBKvcgS4zkjz1PeddatrjYcmMWOlAuAPwAeccUrPHdUqo/J6LiymHHEiJT5NrF1UVwxY14f+fy4WQw=="),
    ("@protobufjs/utf8", "1.1.2", 10793, "b1UQwcEZ4yCnMCD8DAL1VlbvBJE9/IX4FTIp7BG1xYpf29SLazLSrqUkj4w7Y5y7cCVP6E5tcqqcI0xemPkHug=="),
    ("@silvia-odwyer/photon-node", "0.3.4", 728547, "bnly4BKB3KDTFxrUIcgCLbaeVVS8lrAkri1pEzskpmxu9MdfGQTy8b8EgcD83ywD3RPMsIulY8xJH5Awa+t9fA=="),
    ("@smithy/core", "3.43.3", 429444, "rCI4izVySauHo8TDsINIL/iaNoobsAG3jDJC+7+vDv7z1m5RCDaVR7kD5LbACVAG6f2Q62O6D5YOPYQsIUputw=="),
    ("@smithy/credential-provider-imds", "4.6.0", 18036, "cqIzl6UkKl2O/KvGhO0Ebgq72POAsYp6n65n5Zh2CtCCcCaMsaG0D8f58j0uI/M7YlYn9Lplc6e/jtQzCc/bOA=="),
    ("@smithy/fetch-http-handler", "5.8.1", 12370, "h8BdMUrUBhMhMaeK7QqAdINRZezCGuYOCpcOZZ1ewxbHST9rdTd09xwNpvLTYfzDRehxQiReK4SKbdYZxBA+ew=="),
    ("@smithy/node-http-handler", "4.12.1", 26840, "ThMkboGeONWXAelq9FvGsuJC4rOi+qyC4/zhUF58xYpxUg5sQKx2VXZYJmtNjr4dSuBJ1HeJXETQILCz3wOHvw=="),
    ("@smithy/signature-v4", "5.7.6", 21441, "pUD4rYByPT0JzealoFbIO5XkyeJxYjrXCjMAdKL16pOKH4aVIY3PnD3RUfWrHv0/NLxQDV4r/uS6RVDdB3sANw=="),
    ("@smithy/types", "4.21.0", 82832, "4zXqqxCPZFUQ5ByaqaCrMCiaKo2aJ7df05sVEy+hdWMtDzNXIkPoy8S0ZpgYZSrBAii/3YtLAAkfq92lNeEd0g=="),
    ("@types/node", "26.6.12", 480435, "h66s0eBOU3ft10iH445vz5xkINr7pxStqYUwrKDsTPlSFX8cpr95NvPL7//EXRZSWHAS5lhQMp+sRWO5a3teXg=="),
    ("@types/retry", "0.12.0", 2969, "wWKOClTTiizcZhXnPY4wikVAwmdYHp8q6DmC+EJUzAMsycb7HB32Kh9RN4+0gExjmPmZSAQjgURXIGATPegAvA=="),
    ("agent-base", "9.0.0", 6984, "TQf59BsZnytt8GdJKLPfUZ54g/iaUL2OWDSFCCvMOhsHduDQxO8xC4PNeyIkVcA5KwL2phPSv0douC0fgWzmnA=="),
    ("balanced-match", "4.0.4", 4199, "BLrgEcRTwX2o6gGxGOCNyMvGSp35YofuYzw9h1IMTRmKqttAZZVU67bdb9Pr2vUHA8+j3i2tJfjO6C6+4myGTA=="),
    ("base64-js", "1.5.1", 4109, "AKpaYlHn8t4SVbOHCy+b5+KKgvR4vrsD8vbvrbiQJps7fKDTkjkDry6ji0rUJjC0kzbNePLwzxq8iypo41qeWA=="),
    ("bignumber.js", "9.3.1", 79843, "Ko0uX15oIUS7wJ3Rb30Fs6SkVbLmPBAKdlm7q9+ak9bbIeFf0MwuBsQV6z7+X768/cHsfg+WlysDWJcmthjsjQ=="),
    ("bowser", "2.15.1", 89524, "ma47ABeUiTsmG4McKDtGCgQSiTCatM97Mlbn13K42N1kPSFE14oN3WFMjtyL4KubhGvQTqYheKl4Qx2bJtMXLQ=="),
    ("brace-expansion", "5.0.12", 12620, "YovQ3rzhaLMIrDjNDMkNS01tea93qhEhG5xy8f6+R0l+dw3Ki+5sCoIoI942iuLZTHWogWktgwVDhU09iNEimQ=="),
    ("buffer-equal-constant-time", "1.0.1", 3125, "zRpUiDwd/xk6ADqPMATG8vc9VPrkck7T07OIx0gnjmJAnHnTVXNQG3vfvWNuiZIkwu9KrKdA1iJKfsfTVxE6NA=="),
    ("chalk", "6.0.0", 16388, "2uNTXIuTTxk7ciZgAU1BQcgnchcG0xXnrs6jzkQfj9SsRa9M2s5zE8WT96hS6KmG4MzWHSrvH43DF1m4XRkrFg=="),
    ("cross-spawn", "7.1.2", 8790, "8BPK2r+sKWC8sDinRwLwrFMq2lXTBBwzYYEB9LiCznfMurOi4FOvQflq3XOLGG+HPdMSVpe+k/s96+AtDEOgPg=="),
    ("data-uri-to-buffer", "4.0.1", 3680, "0R9ikRb668HB7QDxT1vkpuUBtqc53YyAwMwGeUFKRojY/NWKvdZ+9UYtRfGmhqNbRkTSVpMbmyhXipFFv2cb/A=="),
    ("debug", "4.4.3", 13449, "RGwwWnwQvkVfavKVt22FGLw+xYSdzARwm0ru6DhTVA3umU5hZc28V3kO4stgYryrTlLpuvgI9GiijltAjNbcqA=="),
    ("diff", "8.0.4", 126146, "DPi0FmjiSU5EvQV0++GFDOJ9ASQUVFh5kD+OzOnYdi7n3Wpm9hWWGfB/O2blfHcMVTL5WkQXSnRiK9makhrcnw=="),
    ("ecdsa-sig-formatter", "1.0.11", 7104, "nagl3RYrbNv6kQkeJIpt6NJZy8twLB/2vtz6yN9Z4vRKHN4/QZJIEbqohALSgwKdnksuY3k5Addp5lg8sVoVcQ=="),
    ("extend", "3.0.2", 7258, "fjquC59cD7CyW6urNXK0FBufkZcoiGG80wTuPujX590cB5Ttln20E2UB4S/WARVqhXffZl2LNgS+gQdPIIim/g=="),
    ("fetch-blob", "3.2.0", 7689, "7yAQpD2UMJzLi1Dqv7qFYnPbaPx7ZfFK6PiIxQ4PfkGPyNyl2Ugx+a/umUonmKqjhM4DnfbMvdX6otXq83soQQ=="),
    ("formdata-polyfill", "4.0.10", 11359, "buewHzMvYL29jdeQTVILecSaZKnt/RJWjoZCF5OW60Z67/GmSLBkOFM7qh1PI3zFNtJbaZL5eQu1vLfazOwj4g=="),
    ("gaxios", "7.3.1", 107881, "kB3rzJV7d9juLZh8/56QTXCwQfxyhdOMdyYk1HdQKFtF8TJTDTZQJtixWIwXdE9Jji91mC41DUNpjleo4L4eAQ=="),
    ("gaxios/node_modules/agent-base", "7.1.4", 7812, "MnA+YT8fwfJPgBx3m60MNqakm30XOkyIoH1y6huTQvC0PwZG7ki8NacLBcrPbNoo8vEZy7Jpuk7+jMO+CUovTQ=="),
    ("gaxios/node_modules/https-proxy-agent", "7.0.6", 8998, "vK9P5/iUfdl95AI+JVyUuIcVtd4ofvtrOr3HNtM2yxC9bnMbEdp3x01OhQNnjb8IJYi38VlTE3mBXwcfvywuSw=="),
    ("gcp-metadata", "8.1.2", 17285, "zV/5HKTfCeKWnxG0Dmrw51hEWFGfcF2xiXqcA3+J90WDuP0SvoiSO5ORvcBsifmx/FoIjgQN3oNOGaQ5PhLFkg=="),
    ("get-east-asian-width", "1.6.0", 5310, "QRbvDIbx6YklUe6RxeTeleMR0yv3cYH6PsPZHcnVn7xv7zO1BHN8r0XETu8n6Ye3Q+ahtSarc3WgtNWmehIBfA=="),
    ("google-auth-library", "10.9.1", 131875, "i1ydyHrqcIxXkWh/uBmVkzCvIuq5yiK2ATndIe5XxKholrG/MTYP9xGYka4sQhrbIAgGjL2B6NOE7rFaiF3fXw=="),
    ("google-logging-utils", "1.1.3", 19040, "eAmLkjDjAFCVXg7A1unxHsLf961m6y17QFqXqAXGj/gVkKFrEICfStRfwUlGNfeCEjNRa32JEWOUTlYXPyyKvA=="),
    ("graceful-fs", "4.2.12", 9935, "iuyGF2E4oafQfPsRrG2wtY2ILupMhvtdrhzrxB+0VcjsPpSPttpfYdjnGFGsTi5MaJFjI1jOKHPQ6UTbTj9TAw=="),
    ("highlight.js", "10.7.3", 467893, "tzcUFauisWKNHaRkN4Wjl/ZA07gENAjFl3J/c480dprkGTg5EQstgaNFqBfUqCq54kZRIEcreTsAgF/m2quD7A=="),
    ("hosted-git-info", "9.0.3", 8129, "Hc+ghLoSt6QaYZUv0WBiIvmMDZuZZ7oaDvdH8MbfOO4lOsxdXLEvuC6ePoGs9H1X9oCLyq6+NVN0MKqD+ydxyg=="),
    ("http-proxy-agent", "9.1.0", 5983, "2NxoveTT58mjYT4n3RPTEfCZGLMbidoO8XEieXfpSYxu+PQJ1qpx4ypwH6N+uF9twBPIvRRgvkvW5HUTYWENig=="),
    ("https-proxy-agent", "9.1.0", 9651, "ag87y7cJJ9/3+GxFr8Oy4O5faDsGRGnBGsJj/YjOSsSx/5eadKLYTMPlzuR6obgoCDDm0abAAZitXXQkMOPSpA=="),
    ("ignore", "7.0.8", 37488, "YYNsSlXBjMk92SKnkwvB5LOVSa6OznlFUGcsvrFgNJbJCd0M1XKeFVRc8ZByeCqz32FivYNHJVooLmdqrmvp/Q=="),
    ("isexe", "2.0.0", 3756, "RHxMLp9lnKHGHRng9QFhRCMbYAcVpn69smSGcq3f36xjgVVWThj4qqLbTLlq7Ssj8B+fIQ1EuCEGI2lKsyQeIw=="),
    ("jiti", "2.7.0", 427320, "AC/7JofJvZGrrneWNaEnJeOLUx+JlGt7tNa0wZiRPT4MY1wmfKjt2+6O2p2uz2+skll8OZZmJMNqeke7kKbNgQ=="),
    ("json-bigint", "1.0.0", 11238, "SiPv/8VpZuWbvLSMtTDU8hEfrZWg/mH/nV/b4o0CYbSxu1UIQPLdwKOCIyLQX+VIPO5vrLX3i8qtqFyhdPSUSQ=="),
    ("json-schema-to-ts", "3.1.1", 27152, "+DWg8jCJG2TEnpy7kOm/7/AxaYoaRbjVB4LFZLySZlWn8exGs3A4OLJR966cVvU26N7X9TWxl+Jsw7dzAqKT6g=="),
    ("jwa", "2.0.2", 5144, "mDU7wIfQ2BLa8FpQfK96Kj+yzTGklqQSVMv8lE4xxffUPtPU/IDPIAgvl+x8alQ0+/mqKmQYaQOHSB7WQO3HMg=="),
    ("jws", "4.0.1", 6190, "EKI/M/yqPncGUUh44xz0PxSidXFr/+r0pA70+gIYhjv+et7yxM+s29Y+VGDkovRofQem0fs7Uvf4+YmAdyRduA=="),
    ("long", "5.3.2", 26736, "mNAgZ1GmyNhD7AuqnTG3/VQ26o760+ZYBPKjPvugO8+nLbYfX6TVpJPseBvopbdY+qpZ/lKUnmEc1LeZYS3QAA=="),
    ("lovely-mermaid", "0.3.3", 182094, "EMLJS934qwt2MLO/a5o+T/89HGbuXZPwmCpHIhHO+DVrm+y5tHlEHgpZzlC2o4yW/rFPHRFO9xSMafzqH4wH5A=="),
    ("lru-cache", "11.6.6", 366620, "Heyr7jU6mBSH7OHibrSrq9YqnGbWmIoYpJgGwhht+5bKBRHK1yPNf/OFk+1MnWTewID1IoALBqctcte5zvu/Kw=="),
    ("marked", "18.0.11", 119809, "HnslJfsZkRPBDJRHvVtAaWlZHEpSu7u8LgQuJCELjRKuWR+hpq4A7sLq3p8HaI9ypVoXDXxV34CsQJEe1+J5Aw=="),
    ("marked-cjk-friendly", "0.1.2", 7473, "GUj8HjiEbur9yhgUo52FBgKizggF1QtT6gVdrYdWW6ZB4lVVjgS3EyyXPyfyRD0V4ghGRPlO7MO80rgSWbm0eA=="),
    ("minimatch", "11.0.9", 123285, "KCFkfyjqerNlSstjlhIGNXIKZGA/6O4V4RlhZ+Dsr621SPPw0mzlypE9D9ZOoPiVefHID+j7/XuMMlqfD/F60Q=="),
    ("ms", "2.1.3", 2967, "6FlzubTLZG3J2a/NVCAleEhjzq5oxgHyaCU9yYXvcLsvoVaHJq/s5xXI6/XXP6tz7R9xAOtHnSO/tXtF3WRTlA=="),
    ("node-domexception", "1.0.0", 3614, "/jKZoMpw0F8GRwl4/eLROPA3cfcXtLApP0QzLmUT/HuPCZWyB7IY9ZrMeKw2O/nFIqPQB3PVM9aYm0F312AXDQ=="),
    ("node-fetch", "3.3.2", 31722, "dRB78srN/l6gqWulah9SrxeYnxeddIG30+GOqK/9OlLVyLg3HPnr6SqOWTWOXKRwC2eGYCkZ59NNuSgvSrpgOA=="),
    ("openai", "7.59.0", 3733234, "wPYKJkLPFEdNJ2tThSg4jE1Ptsv4X3u8g8LIvu0Qz/UIhsKeCzl73rl48PtQsDVrJL/ku0liXOsbyd2TsRsPJw=="),
    ("p-retry", "4.6.2", 3897, "312Id396EbJdvRONlngUx0NydfrIQ5lsYu0znKVUzVvArzEIt08V1qhtyESbGVd1FGX7UKtiFp5uwKZdM8wIuQ=="),
    ("partial-json", "0.1.7", 6304, "Njv/59hHaokb/hRUjce3Hdv12wd60MtM9Z5Olmn+nehe0QDAsRtRbJPvJ0Z91TusF0SuZRIvnM+S4l6EIP8leA=="),
    ("path-key", "3.1.1", 2258, "ojmeN0qd+y0jszEtoY48r0Peq5dwMEkIlCOu6Q5f41lfkswXuKtYrhgoTpLnyIcHm24Uhqx+5Tqm2InSwLhE6Q=="),
    ("pi-acp", "0.0.36", 102052, "/v+bzVxkHApmPWMbd1lVlN2DlgoWZ1mB/nYp3KqSvEkTpT0hT3ydv5c/5zsi6pCc5pjXKGN/nav/8hks6k8Dqg=="),
    ("proper-lockfile", "4.1.2", 8728, "TjNPblN4BwAWMXU8s9AEz4JmQxnD1NNL7bNOY/AKUzyamc379FWASUhc/K1pL2noVb+XmZKLL68cjzLsiOAMaA=="),
    ("proper-lockfile/node_modules/retry", "0.12.0", 10431, "9LkiTwjUh6rT555DtE9rTX+BKByPfrMzEAtnlEtdEwr3Nkffwiihqe2bWADg+OQRjt9gl6ICdmB/ZFDCGAtSow=="),
    ("protobufjs", "7.6.6", 641865, "dYDWdjSl5RNb7SgPxGQcRU+GtvP7s2fpkrY0r432PcOIaZ0/rBcxEZnQN67iJhFuQiVw754JDoPruPCNdGsbjg=="),
    ("proxy-agent-negotiate", "1.1.0", 1924, "N8IBcM3UgCVzz2L2Lqv8DVntDnnC8/hiV4nEDUPkqq72TPUgYWjQc+bdZlBPZK9LzPAvOY//gAt0S0DApoOXWQ=="),
    ("quickjs-wasi", "3.6.2", 568844, "FCqGtGOrMgzUiIrMNMA2YnsOxCNwo31dzqXvclXUC6xeT35NJLKXQJsvbeCTjvoFAwZgEAPg8U6+KAPDGXn8Mg=="),
    ("retry", "0.13.1", 6547, "XQBQ3I8W1Cge0Seh+6gjj03LbmRFWuoszgK9ooCpwYIrhhoO80pfq4cUkU5DkknwfOfFteRwlZ56PYOGYyFWdg=="),
    ("safe-buffer", "5.2.1", 9972, "rp3So07KcdmmKbGvgaNxQSJr7bGVSVk5S9Eq1F+ppbRo70+YeaDxkw5Dd8NPN+GD6bjnYm2VuPuCXmpuYvmCXQ=="),
    ("semver", "7.8.5", 29399, "Y7/KDsb8LjooZpwaqGyulO6DQlksgCncchHGk+sZIY4SBvUocMBEFH5Ur1fI4dV+Jvl0w6cjvucaIi40puRioA=="),
    ("shebang-command", "2.0.0", 1506, "kHxr2zZpYtdmrN1qDjrrX/Z1rR1kG8Dx+gkpK1G4eXmvXswmcE1hTWBWYUzlraYw1/yZp6YuDY77YtvbN0dmDA=="),
    ("shebang-regex", "3.0.0", 1503, "7++dFhtcx3353uBaq8DDR4NuxBetBzC7ZQOhmTQInHEd6bSrXdiEyzCvG07Z44UYdLShWUyXt5M/yhz8ekcb1A=="),
    ("signal-exit", "3.0.7", 3851, "wnD2ZE+l+SPC/uoS0vXeE9L1+0wuaMqKlfz9AMUo38JsyLSBWSFcHR1Rri62LZc12vLr1gb3jl7iwQhgwpAbGQ=="),
    ("standardwebhooks", "1.4.2", 173625, "o+vfJtMhDfyEYh9d8qdPcr4OWN7uhru7CARM+sGaGtvc4c8+Sc/tCCFIsixuZK+lGFexM1TRXY4rAKUe7QUHbA=="),
    ("ts-algebra", "2.0.0", 18774, "FPAhNPFMrkwz76P7cdjdmiShwMynZYN6SgOujD1urY4oNm80Ou9oMdmbR45LotcKOXoy7wSmHkRFE6Mxbrhefw=="),
    ("tslib", "2.9.1", 19229, "a4Ux9VKuIMHsOS7ENbEq6hK2ZGYIT27Rtl0E4eD9KqwxhKiQeMZE/9xb3IdYwWaSOyIBQLExhQgXDTYoiCxnWA=="),
    ("typebox", "1.3.27", 264178, "zu+jc1pcy4UiNThxikUr36f0Rybk9PEeCg/NE6adeWr/SKsdNO4EzZHYRDlv2YCVAfj3Odq3dESSo/jNyoBXzA=="),
    ("undici", "8.12.4", 547266, "8Mx+uNKKER2bA4AdtedkqRbwUCIJFr2nJckXRe5yrDqzePqwLP7VNcctN8/XdmDSbF7mS+jJKIszlL+vbam1VA=="),
    ("undici-types", "8.9.0", 29764, "KTDyRTYX8sWmKXAikPHHSyc63CRPETMctyjKFupcC6OBLXT3xsN0e9aF7m+mIXutFWpUXuedtowG7iLOzp0kQg=="),
    ("web-streams-polyfill", "3.3.3", 1579083, "d2JWLCivmZYTSIoge9MsgFCZrt571BikcWGYkjC1khllbTeDlGqZ2D8vD8E/lJa8WGWbb7Plm8/XJYV7IJHZZw=="),
    ("which", "2.0.2", 4496, "BLI3Tl1TW3Pvl70l3yq3Y64i+awpwXqsGBYWkkqMtnbXgrMD+yj7rhW0kuEDxzJaYXGjEW5ogapKNMEKNMjibA=="),
    ("ws", "8.23.4", 36752, "fCvBW950sCPQdxt9hnxMvBNfEuoVX+yoX47AfFV1lrNkH2UVa51ek9M44MbNYqJ8yL6akB3JNdzSYGjeDv3DMw=="),
    ("yaml", "2.9.0", 112086, "2AvhNX3mb8zd6Zy7INTtSpl1F15HW6Wnqj0srWlkKLcpYl/gMIMJiyuGq2KeI2YFxUPjdlB+3Lc10seMLtL4cA=="),
    ("zod", "3.25.76", 583600, "gzUt/qt81nXsFGKIFcC3YnfEAx5NkunCfnDlvuBSSFS02bcXu4Lmea0AFIUwbLWxWPx3d9p8S5QoaujKcNQxcQ=="),
)
