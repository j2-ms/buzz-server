#!/usr/bin/python3
"""Stage the actual Pi tool bundles unprivileged, then test them on loopback only."""
import argparse
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import acceptance_harnesses
import acceptance_pi
from acceptance_reply import require, stage as stage_bridge
from buzz_server import pi_tools
from buzz_server.account_commands import CLEAN_ENV


def install(stage):
    require(not any(stage.iterdir()))
    with pi_tools.downloads() as get:
        for kind in pi_tools.SOURCE:
            directory = stage / kind
            directory.mkdir()
            directory.chmod(0o755)
            # Match the exact tar arguments, sealed input and resulting tree.
            # No sudo and no execution of the downloaded programs in this phase.
            with pi_tools.sealed(kind, get, print) as stream:
                subprocess.run(pi_tools.tar_command(directory), check=True, timeout=60,
                               stdin=stream, cwd="/", env=CLEAN_ENV.copy(), umask=0o077)
            pi_tools.verify_tree(directory, kind, uid=os.getuid())
            print(f"PASS {kind} package integrity, canonical archive and complete tree", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable", action="store_true", required=True)
    parser.add_argument("--stage", required=True, type=Path)
    parser.add_argument("--tools", type=Path)
    parser.add_argument("--install", action="store_true")
    args = parser.parse_args()
    args.stage = stage = args.stage.resolve(strict=True)
    if os.getuid() == 0 or stage.stat().st_uid != os.getuid() or stage.stat().st_mode & 0o077:
        raise SystemExit("Use a fresh private directory on an unprivileged disposable runner.")
    os.umask(0o077)
    if args.install:
        return install(stage)
    if not args.tools or {name for _, name in socket.if_nameindex()} != {"lo"}:
        raise SystemExit("Require --tools and an isolated loopback-only network namespace.")
    for kind in pi_tools.SOURCE:
        pi_tools.verify_tree(stage / kind, kind, uid=os.getuid())
        pi_tools.check_entries(stage / kind, kind, uid=os.getuid())
    print("PASS unprivileged Node probe and both Pi launcher manifests", flush=True)
    launchers = stage / "node_modules/.bin"
    require(launchers.resolve() == launchers)
    launchers.mkdir(parents=True, exist_ok=True)
    for name, (kind, entry) in pi_tools.ENTRIES.items():
        path = launchers / name.replace("_", "-")
        if not path.is_symlink():
            path.symlink_to(stage / kind / entry)
        require(path.readlink() == stage / kind / entry)
    # Exercise the same permission probe on all three real launchers. The
    # isolated runner already has the test UID, so this needs no sudo.
    probe = subprocess.run(["/usr/bin/python3", "-IBS", "-c", pi_tools.ACCESS_PROBE,
                            str(os.getuid()), str(os.getgid()), launchers / "node",
                            launchers / "pi", launchers / "pi-acp"], env=CLEAN_ENV.copy(),
                           cwd="/", stdin=subprocess.DEVNULL, capture_output=True, timeout=5, check=True)
    require(probe.stdout == b"111\n")
    print("PASS launcher permissions for the unprivileged test account", flush=True)
    args.node = stage / "node/bin/node"
    with tempfile.TemporaryDirectory(prefix="buzz-pi-tools-") as temp:
        root = Path(temp)
        stage_bridge(args.tools, root / "bridge")
        acceptance_harnesses.smoke("pi", root, stage, root / "bridge/buzz-acp", args.node)
        acceptance_pi.trial(root, args)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        sys.exit(f"FAIL isolated Pi tools ({type(error).__name__}, {getattr(error, 'code', 'check')}).")
