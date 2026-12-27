from contextlib import ExitStack, contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import socket
import stat
import subprocess
import threading
import time

from .config import (ADAPTERS, bridge_options, current, require_current, require_sender_policy,
                     sender_policy, validate_relay_transport)
from .errors import Error
from . import dependencies
from .identity import public
from .observations import Observations
from .profile import full_auth_env, publish_profile
from .storage import atomic, private_dir, read_private, write_json


STARTUP_EXIT = {"profile_unconfirmed": 75, "local_runtime": 76, "local_setup": 77,
                "local_setup_refused": 78, "profile_refused": 79, "iron_unavailable": 80}


def executable(path):
    p = Path(path)
    if not p.is_file() or not os.access(p, os.X_OK):
        raise Error("prerequisite_missing", "A required executable is missing or not executable. Install buzz-acp, buzz, OpenSSL and Goose; use an absolute Goose command in configuration.")
    return str(p)


def tool(name, root=None):
    path = dependencies.resolve(name, root)
    if not path:
        raise Error("prerequisite_missing", "Install compatible buzz, buzz-acp and Goose in fixed system paths or retry install --install-dependencies; configure an absolute Goose path.")
    return executable(path)


def help_check(path, flags, *, unavailable=None):
    try:
        result = subprocess.run([path, "--help"], capture_output=True, timeout=5,
                                env={"PATH": "/usr/bin:/bin"})
        if result.returncode or any(flag.encode() not in result.stdout for flag in flags):
            raise Error("unsupported_runtime", "Installed buzz-acp does not expose the supported headless interface. Check the documented required flags and install a compatible release.")
    except (OSError, subprocess.TimeoutExpired):
        raise Error("unsupported_runtime", unavailable or "Cannot verify runtime help. Check the installed buzz-acp and buzz executables locally.")


LOGIN = {"codex": ("/usr/local/bin/codex", "login", "--device-auth"),
         "pi": ("/usr/local/bin/pi", "--no-session", "--no-tools", "--no-extensions"),
         "claude-code": ("/usr/local/bin/claude", "auth", "login", "--console")}


def check_system_tool(name):
    """Require a system-managed entry point, allowing a single npm-style link."""
    try:
        path = Path(name)
        target = path.parent / path.readlink() if path.is_symlink() else path
        for parent in (*path.parents, *target.parents):
            info = parent.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid or info.st_mode & 0o022:
                raise ValueError()
        info = target.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid or info.st_mode & 0o6022
                or not os.access(path, os.X_OK)):
            raise ValueError()
        return Path(os.path.normpath(target))
    except (OSError, ValueError):
        raise Error("prerequisite_missing", f"Check the system installation of {name} and its permissions. See docs/harnesses.md.") from None


def node_version():
    # Match /usr/bin/env node in the npm launchers. Reject an unsafe shadow
    # of the system binary even when the next PATH entry would be usable.
    path = "/usr/local/bin/node" if os.path.lexists("/usr/local/bin/node") else "/usr/bin/node"
    check_system_tool(path)
    return read_node_version(path)


def read_node_version(path):
    try:
        result = subprocess.run([path, "--version"], cwd="/", env={"PATH": dependencies.SYSTEM_PATH},
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=5, check=True)
        match = re.fullmatch(rb"v([0-9]{1,4})\.([0-9]{1,4})\.([0-9]{1,4})\n?", result.stdout)
        if match and (version := tuple(map(int, match.groups()))) >= (22, 19, 0):
            return version
    except (OSError, subprocess.SubprocessError):
        pass
    raise Error("prerequisite_missing", "Pi requires Node.js 22.19.0 or newer on the fixed system path. See docs/pi.md.")


def check_harness(kind):
    if kind != "goose":
        check_system_tool(ADAPTERS[kind])
        check_system_tool(LOGIN[kind][0])
        if kind == "pi":
            node_version()


def harness_context(store, doc, *, tools=None, iron=None):
    """Deterministic per-agent environment shared by setup and ACP; no ambient keys."""
    directory = store.directory(doc["id"])
    work = private_dir(directory / "work")
    home = private_dir(directory / "home")
    config_home = home / ".config"
    data_home = home / ".local/share"
    private_dir(config_home)
    private_dir(home / ".local")
    private_dir(data_home)
    path = str(tools) + ":/usr/bin:/bin" if tools is not None else dependencies.child_path(store.root)
    env = {"PATH": path, "HOME": str(home),
           "XDG_CONFIG_HOME": str(config_home), "XDG_DATA_HOME": str(data_home),
           "LANG": "C.UTF-8"}
    kind = doc["config"]["harness"]["kind"]
    if kind == "goose":
        env["GOOSE_DISABLE_KEYRING"] = "1"
    else:
        check_harness(kind)
        # Keep the worker's own Buzz tools first. Only search system paths
        # beyond those, including for Node in an adapter's shebang.
        env["PATH"] = str(tools or dependencies.bin_dir(store.root)) + ":" + dependencies.SYSTEM_PATH
        if kind == "codex":
            env["CODEX_PATH"] = LOGIN[kind][0]
            env["CODEX_HOME"] = str(private_dir(home / ".codex"))
        elif kind == "pi":
            if os.path.lexists((tools or dependencies.bin_dir(store.root)) / "node"):
                raise Error("prerequisite_missing", "Remove the unexpected Node.js override from the worker tools directory.")
            env["PI_ACP_PI_COMMAND"] = LOGIN[kind][0]
            env["PI_SKIP_VERSION_CHECK"] = "1"
            env["PI_CODING_AGENT_DIR"] = str(private_dir(private_dir(home / ".pi") / "agent"))
        elif kind == "claude-code":
            env["CLAUDE_CODE_EXECUTABLE"] = LOGIN[kind][0]
            # The pinned bridge advertises version 2 with v1 clientInfo.
            # Modern ACP v2 requires info, so negotiate v1 explicitly.
            env["CLAUDE_AGENT_ACP_PROTOCOL"] = "v1"
            env["CLAUDE_CONFIG_DIR"] = str(private_dir(home / ".claude"))
            env["DISABLE_AUTOUPDATER"] = "1"
    if iron is not None:
        from . import iron_route
        env.update(iron_route.environment(iron, kind))
    return env, work


def configure_harness(store, doc, *, tools=None):
    require_current(doc["config"])
    env, work = harness_context(store, doc, tools=tools)
    for key in ("TERM", "COLORTERM"):
        if key in os.environ:
            env[key] = os.environ[key]
    kind = doc["config"]["harness"]["kind"]
    if kind == "goose":
        goose = tools / "goose" if tools is not None else doc["config"]["harness"]["command"]
        command = [executable(goose), "configure"]
    else:
        command = list(LOGIN[kind])
    child = None
    previous = signal.getsignal(signal.SIGTERM)

    def interrupted(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupted)
    try:
        # Inherit the terminal, never capture wizard output or put it in logs.
        child = subprocess.Popen(command, env=env, cwd=work, umask=0o077)
        code = child.wait()
    except KeyboardInterrupt:
        raise Error("inference_cancelled", "Harness setup was interrupted; existing setup may have been changed by the harness. Buzz reply remains unverified.") from None
    except OSError:
        raise Error("inference_failed", "Cannot run harness setup. Buzz reply remains unverified.") from None
    finally:
        # Keep the caller's Store and prefix locks until the wizard is reaped.
        # Repeated interrupts cannot release mutation exclusion during cleanup.
        old_int = signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        try:
            if child is not None and child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
        finally:
            signal.signal(signal.SIGINT, old_int)
            signal.signal(signal.SIGTERM, previous)
    if code:
        raise Error("inference_failed", "Harness setup exited without success; existing setup may have been changed by the harness. Buzz reply remains unverified.")
    return {"id": doc["id"], "setup_exited": True, "buzz_response_verified": False}


def credential_prompt():
    credentials = os.environ.get("CREDENTIALS_DIRECTORY")
    try:
        if not credentials or not Path(credentials).is_absolute():
            raise ValueError()
        path = Path(credentials) / "prompt"
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            # systemd uses a root-owned file with a UID ACL or a UID-owned
            # file on a read-only mount. The ACL mask may set the group read bit.
            if (not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, os.getuid())
                    or stat.S_IMODE(info.st_mode) not in (0o400, 0o440)):
                raise ValueError()
            prompt = stream.read(65537)
        if len(prompt) > 65536:
            raise ValueError()
        return path, prompt
    except (OSError, ValueError):
        raise Error("invalid_config", "The managed prompt credential is unavailable or invalid.") from None


SELECTED_REQUIREMENT = ("Selected senders require the verified Buzz Desktop v0.5.30 buzz-acp binary, "
                        "sealed Linux files and same-user /proc access to the worker's open files. "
                        "Check the installed tools or upgrade the dedicated worker.")
# This path cannot resolve. A caller must bind the exact rules before launch.
SELECTED_FLAGS = ["--subscribe", "config", "--config", "/proc/self/fd/selected-required"]


def selected_rules(settings):
    """Narrow the pinned bridge's default mention rules to verified raw authors."""
    require_sender_policy(settings)
    policy = sender_policy(settings)
    owner = settings.get("owner")
    if policy["mode"] != "selected" or not isinstance(owner, str) or not re.fullmatch("[0-9a-f]{64}", owner):
        raise Error("invalid_config", "Select a valid owner and sender policy.")
    keys = [owner, *policy["allowlist"]]
    # ACP verifies NIP-01 first, then applies the normal author gate (including
    # the narrower DM rule), then these filters *before* queueing or steering.
    # 'author' is event.pubkey even for a delegated workflow. No tag, name or
    # message body is interpolated. Each expression fits ACP's 4096-byte cap.
    rules = []
    for offset in range(0, len(keys), 40):
        expression = " || ".join(f'author == "{key}"' for key in keys[offset:offset + 40])
        rules.append(f'[[rules]]\nname = "selected-{offset}"\nchannels = "all"\n'
                     'kinds = [9, 40003, 46010, 40007]\nrequire_mention = true\nprompt_tag = "@mention"\n'
                     f"filter = '{expression}'\n")
    return "\n".join(rules).encode("ascii")


@contextmanager
def bridge(command, settings):
    """Keep the verified executable and sealed rules in the worker until the bridge exits."""
    if sender_policy(settings)["mode"] != "selected":
        yield command
        return
    rules = selected_rules(settings)
    with ExitStack() as handles:
        try:
            if command[-len(SELECTED_FLAGS):] != SELECTED_FLAGS:
                raise ValueError()
            # Use the same open file for verification and execution. A path
            # replacement while the profile is being published cannot switch it.
            binary = os.open(command[0], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            handles.callback(os.close, binary)
            info = os.fstat(binary)
            size, digest = dependencies.SELECTED_ACP
            if (not stat.S_ISREG(info.st_mode) or info.st_mode & 0o6022 or info.st_size != size
                    or info.st_uid not in (0, os.getuid())):
                raise ValueError()
            check = hashlib.sha256()
            while size:
                block = os.read(binary, min(size, 131072))
                if not block:
                    raise ValueError()
                size -= len(block)
                check.update(block)
            if check.hexdigest() != digest or os.read(binary, 1):
                raise ValueError()
            os.lseek(binary, 0, os.SEEK_SET)
            fd = os.memfd_create("buzz-subscription", os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
            handles.callback(os.close, fd)
            if os.write(fd, rules) != len(rules):
                raise ValueError()
            os.fchmod(fd, 0o400)
            fcntl.fcntl(fd, fcntl.F_ADD_SEALS, fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW |
                        fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL)
            # Resolve self in the worker's procfs before exec. Neither descriptor
            # needs to survive exec into buzz-acp, the harness or its tools.
            files = Path("/proc/self/fd").resolve(strict=True)
            argv = [f"{files}/{binary}", *command[1:-1], f"{files}/{fd}"]
            if (not os.path.samestat(os.stat(argv[0]), info)
                    or not os.path.samestat(os.stat(argv[-1]), os.fstat(fd))
                    or Path(argv[-1]).read_bytes() != rules):
                raise ValueError()
        except (AttributeError, OSError, ValueError):
            raise Error("unsupported_runtime", SELECTED_REQUIREMENT) from None
        yield argv


def check_selection(acp, settings, flags=()):
    options = [*dependencies.ACP_FLAGS, "--subscribe", *flags]
    if sender_policy(settings)["allowlist"]:
        options.append("--respond-to-allowlist")
    with bridge([acp, *SELECTED_FLAGS], settings) as argv:
        help_check(argv[0], options, unavailable=SELECTED_REQUIREMENT)


def prepare(store, doc, snapshot=True, *, tools=None, managed_prompt=False, iron=None):
    directory = store.directory(doc["id"])
    c = doc["config"]
    require_current(c)
    # Enforce on every launch too. Draft definitions with an insecure relay
    # remain readable by stop/delete so they can still be taken out of service.
    validate_relay_transport(c["relay_url"])
    authorization = full_auth_env(doc)
    key = read_private(directory / "identity.key", 64).decode("ascii")
    if public(key) != doc["identity"]:
        raise Error("identity_mismatch", "Identity file does not match the managed public identity; restore the correct key before starting.")
    prompt_path = directory / "prompt.txt"
    if managed_prompt:
        # systemd passes a per-unit, read-only credential mount to the worker.
        # The agent's configuration and writable snapshot never select this path.
        prompt_path, prompt = credential_prompt()
    else:
        prompt = read_private(c["prompt_file"], 65536)
    try:
        prompt.decode("utf-8")
    except UnicodeError:
        raise Error("invalid_config", "Prompt file must be UTF-8 text, at most 64 KiB, owned by the service user with mode 0600.")
    if tools is None:
        acp = tool("buzz-acp", store.root)
        tool("buzz", store.root)
    else:
        acp = executable(tools / "buzz-acp")
        executable(tools / "buzz")
    kind = c["harness"]["kind"]
    if kind == "goose":
        adapter = executable(tools / "goose" if tools is not None else c["harness"]["command"])
        arguments = "acp"
    else:
        # An omitted --agent-args implies "acp" in the pinned bridge.
        # It normalizes an explicit empty argument to a zero-argument launch.
        adapter, arguments = ADAPTERS[kind], ""
    require_sender_policy(c)
    policy = sender_policy(c)
    mode = policy["mode"]
    selected = mode == "selected"
    extra = []
    if selected:
        mode = "allowlist" if policy["allowlist"] else "owner-only"
    elif mode == "allowlist":
        extra.extend(("--respond-to-allowlist", ",".join(policy["allowlist"])))
    options = bridge_options(c)
    if options["session_policy"] == "thread":
        extra.extend(("--session-policy", "thread"))
    if not options["memory_enabled"]:
        extra.append("--no-memory")
    flags = [arg for arg in extra if arg.startswith("--")]
    if selected:
        check_selection(acp, c, flags)
    else:
        help_check(acp, [*dependencies.ACP_FLAGS, *flags])
    env, work = harness_context(store, doc, tools=tools, iron=iron)
    if snapshot and not managed_prompt:
        atomic(prompt_path, prompt)
    # Deployed workers use the packaged empty config from the read-only payload.
    acp_config = tools / "buzz-acp.toml" if tools is not None else directory / "buzz-acp.toml"
    if snapshot and tools is None and not selected:
        atomic(acp_config, b"")
    env["BUZZ_PRIVATE_KEY"] = key
    env.update(authorization)
    if kind == "pi":
        # A background worker must not refresh Pi's remote model catalogue.
        # The operator's interactive setup still uses the native catalogue.
        env["PI_OFFLINE"] = "1"
    if kind == "codex":
        # Supply the thread tool via the adapter's session configuration. No
        # signing key or persistent edits to the provider's login settings.
        payload = (tools or store.root.parent) / "worker.pyz"
        server = {"command": "/usr/bin/python3", "required": True,
                  "args": ["-I", str(payload), "--reply-tool", str(store.root), doc["id"]]}
        env["CODEX_CONFIG"] = json.dumps({"mcp_servers": {"buzz_thread": server},
                                          "shell_environment_policy": {"exclude": ["BUZZ_PRIVATE_KEY", "BUZZ_AUTH_TAG"]}})
    command = [acp, "--relay-url", c["relay_url"], "--agent-owner", c["owner"],
               "--agent-command", adapter, "--agent-args", arguments,
               "--system-prompt-file", str(prompt_path), "--session-title", c["profile"]["name"]]
    if not selected:
        command += ["--config", str(acp_config)]
    command += ["--respond-to", mode, "--permission-mode", "dont-ask", *extra]
    if selected:
        if policy["allowlist"]:
            # Keep the selected peer list out of command lines.
            env["BUZZ_ACP_RESPOND_TO_ALLOWLIST"] = ",".join(policy["allowlist"])
        command += SELECTED_FLAGS
    return command, env, work


def event(directory, code):
    # Fixed vocabulary only. No child stdout/stderr, prompts, config or exceptions.
    allowed = {"worker_starting", "profile_applied", "runtime_started", "runtime_exited", "worker_failed", "worker_stopped"}
    if code not in allowed:
        raise ValueError("unknown event")
    path = directory / "events.jsonl"
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        if os.fstat(f.fileno()).st_size > 524288:
            os.ftruncate(f.fileno(), 0)
        f.write(json.dumps({"time": int(time.time()), "event": code}) + "\n")


def profile_accepted(result):
    return isinstance(result, dict) and result.get("accepted") is True


def profile_refused(result):
    # Only a structured Nostr write refusal with an explicit policy prefix is
    # terminal. HTTP errors, generic rejection and missing responses may recur
    # for unrelated reasons and receive the ordinary retry budget.
    return (isinstance(result, dict) and result.get("accepted") is False
            and isinstance(result.get("message"), str)
            and result["message"].startswith(("blocked: ", "restricted: ", "auth-required: ")))


def notify_startup(status, *, ready=False):
    address = os.environ.get("NOTIFY_SOCKET")
    if not address:
        return
    if address.startswith("@"):
        address = "\0" + address[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as connection:
            connection.settimeout(0.5)
            connection.sendto(("STATUS=buzz-server:" + status + ("\nREADY=1" if ready else "")).encode("ascii"), address)
    except OSError:
        # With Type=notify, systemd's startup timer handles an undelivered READY.
        pass


def worker(store, ident, *, dedicated=False, tools=None, managed_prompt=False, iron=None):
    directory = store.directory(ident)
    child = None
    stopping = False
    publishing = False
    observations = Observations(notify_startup) if dedicated else None

    def terminate_child():
        if child is not None and child.poll() is None:
            try:
                child.terminate()
            except ProcessLookupError:
                pass

    def stop(*_):
        nonlocal stopping
        stopping = True
        if publishing:
            raise InterruptedError
        terminate_child()

    def profile_timeout(*_):
        raise TimeoutError

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    phase = "local_setup"
    refusal = None
    files = ExitStack()
    try:
        if dedicated:
            observations.update(0, phase)
        doc = store.load(ident)
        if doc["desired"] != "running":
            return 0
        if not current(doc["config"]):
            # An obsolete definition needs an operator, not a systemd restart loop.
            return STARTUP_EXIT["local_setup_refused"] if dedicated else 0
        event(directory, "worker_starting")
        try:
            command, env, work = prepare(store, doc, tools=tools, managed_prompt=managed_prompt, iron=iron)
        except Error as error:
            if error.code in {"identity_mismatch", "invalid_config", "invalid_attestation", "obsolete_provider",
                              "prerequisite_missing", "unsupported_runtime"}:
                refusal = "local_setup_refused"
            elif error.code in {"iron_trust", "iron_invalid", "iron_unavailable"}:
                refusal = "iron_unavailable"
            raise
        if stopping:
            return 0
        phase = "profile_unconfirmed"
        if dedicated:
            observations.update(0, phase)
        previous_alarm = signal.signal(signal.SIGALRM, profile_timeout)
        try:
            publishing = True
            if stopping:
                return 0
            signal.setitimer(signal.ITIMER_REAL, 20)
            config = doc["config"]
            result = publish_profile(config["relay_url"], config["profile"], env["BUZZ_PRIVATE_KEY"], doc["identity"],
                                     owner_tag=doc.get("owner_auth"), principal=config.get("owner"))
        finally:
            publishing = False
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous_alarm)
        if stopping:
            return 0
        if not profile_accepted(result):
            if dedicated and profile_refused(result):
                refusal = "profile_refused"
                observations.update(1, "refused")
            raise Error("profile_failed", "Profile update failed.")
        event(directory, "profile_applied")
        phase = "local_runtime"
        if dedicated:
            observations.update(1, "admitted")
            observations.update(0, phase)
            env["RUST_LOG"] = "buzz_acp=info,pool::prompt=error"
        if stopping:
            return 0
        argv = files.enter_context(bridge(command, config))
        child = subprocess.Popen(argv, env=env, cwd=work, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.PIPE if dedicated else subprocess.DEVNULL)
        if dedicated:
            watcher = threading.Thread(target=observations.watch, args=(child.stderr,), daemon=True)
            watcher.start()
        if stopping:
            terminate_child()
            child.wait(timeout=5)
            return 0
        time.sleep(0.5)
        if stopping:
            child.wait(timeout=5)
            return 0
        if child.poll() is not None:
            raise Error("runtime_failed", "Runtime exited during startup.")
        write_json(directory / "ready.json", {"worker_pid": os.getpid(), "child_pid": child.pid, "revision": doc["revision"]})
        event(directory, "runtime_started")
        if dedicated:
            observations.update(0, "ready", ready=True)
        code = child.wait()
        if dedicated:
            watcher.join(0.2)
            observations.update(0, "stopped" if stopping else "exited")
        event(directory, "worker_stopped" if stopping else "runtime_exited")
        return 0 if stopping else (STARTUP_EXIT[phase] if dedicated else code or 1)
    except Exception:
        if dedicated and not stopping:
            observations.update(0, "failed")
        event(directory, "worker_failed")
        if child is not None and child.poll() is None:
            terminate_child()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
        return (0 if stopping else STARTUP_EXIT[refusal or phase]) if dedicated else 1
    finally:
        files.close()
        (directory / "ready.json").unlink(missing_ok=True)
