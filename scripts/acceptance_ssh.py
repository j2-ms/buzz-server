"""Exercise the plugin on a disposable runner with an unprivileged loopback sshd."""
import argparse
import json
import os
from pathlib import Path
import pwd
import shlex
import socket
import subprocess
import tempfile
import time


def run(root):
    if os.getuid() == 0:
        raise RuntimeError("Use an unprivileged disposable runner.")
    user = pwd.getpwuid(os.getuid()).pw_name
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]

    def key(name):
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-f", str(root / name), "-N", ""],
                       check=True, timeout=5)
        return (root / (name + ".pub")).read_text().strip()

    server = key("host")
    wrong = key("wrong")
    client = key("client")
    missing = key("missing")
    state = root / "untouched"
    source = Path(__file__).resolve().parents[1]
    command = (f"/usr/bin/python3 -IB {source}/entry.py --state-dir {state} --json "
               "desktop --grant assistant=fixture")
    (root / "keys").write_text(f'restrict,command="{command}" {client}\n'
                               f'restrict,command="/nonexistent/buzz-server" {missing}\n')
    (root / ".ssh").mkdir(mode=0o700)
    launcher = root / "buzz-server"
    launcher.write_text(f"#!/bin/sh\nexec /usr/bin/python3 -IB {shlex.quote(str(source / 'entry.py'))} "
                        f"--state-dir {shlex.quote(str(state))} \"$@\"\n")
    launcher.chmod(0o700)
    (root / "server").write_text(f"""ListenAddress 127.0.0.1
Port {port}
HostKey {root}/host
AuthorizedKeysFile {root}/keys {root}/.ssh/authorized_keys
PidFile {root}/pid
AllowUsers {user}
AuthenticationMethods publickey
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
DisableForwarding yes
PermitTTY no
""")
    config = root / "client-config"
    for name, public, identity in [("fixture", server, "client"), ("mismatch", wrong, "client"),
                                   ("denied", server, "wrong"), ("missing", server, "missing")]:
        known = root / (name + ".known")
        known.write_text(f"[127.0.0.1]:{port} {public}\n")
        with config.open("a") as file:
            file.write(f"Host {name}\n  HostName 127.0.0.1\n  Port {port}\n  User {user}\n"
                       f"  IdentityFile {root / identity}\n  UserKnownHostsFile {known}\n"
                       "  IdentityAgent none\n  GlobalKnownHostsFile /dev/null\n")
    with subprocess.Popen(["/usr/sbin/sshd", "-D", "-e", "-f", str(root / "server")]) as daemon:
        try:
            for _ in range(50):
                if daemon.poll() is not None:
                    raise RuntimeError("Loopback sshd failed to start.")
                if (root / "pid").exists():
                    break
                time.sleep(0.1)
            fixture = json.dumps({"root": str(root), "login": user, "port": str(port)})
            subprocess.run(["node", "--test", "tests/desktop.test.mjs"], cwd=source,
                           env={**os.environ, "BUZZ_SSH_FIXTURE_CONFIG": str(config),
                                "BUZZ_SSH_FIXTURE": fixture}, check=True, timeout=60)
            if state.exists():
                raise AssertionError("Connection Test touched the store.")
        finally:
            daemon.terminate()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable", required=True, action="store_true")
    parser.parse_args()
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="buzz-ssh-", dir=Path.home()) as directory:
        run(Path(directory))
