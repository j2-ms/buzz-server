"""Disposable Ubuntu amd64 ACP initialization checks. No credentials or turns.

Stage npm packages with --install. Run the second phase as an unprivileged
UID in a resource-limited systemd unit with PrivateNetwork=yes, --tools
pointing at the verified Buzz package and --node at a Node 24 executable.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from buzz_server import dependencies, runtime
from buzz_server.storage import Store


# The adapters, runtimes and native Linux payloads are checked separately.
# npm checks fetched bytes against registry integrity with all scripts disabled.
PACKAGES = {
    "@agentclientprotocol/codex-acp": ("2.16.1", "N37j29uZeTTd56RZEIkAAMUy8ptRGstpopBOQAg6dVdlJcdp2DLsNSfa+SUw4EFcalQhJg75ZOOxd8xjvpn7uw=="),
    "@openai/codex": ("0.178.0", "DuGFizIjJCu0g9bAfstSBgZDlmAj1IxelDnzWQD0yzRp9AZP/ZSYnf8TcoAUA3znmi+kusmAvqZF+gugeB04AQ=="),
    "@earendil-works/pi-coding-agent": ("1.10.0", "9300XHCA+1ZeRH8QeDhA2JVKhDhRAtyUZ5/goIzDMy0dfmNH+K4/wtLZczrSy10KyULW3c2a6E8XLmHqr6rArg=="),
    "pi-acp": ("0.0.36", "/v+bzVxkHApmPWMbd1lVlN2DlgoWZ1mB/nYp3KqSvEkTpT0hT3ydv5c/5zsi6pCc5pjXKGN/nav/8hks6k8Dqg=="),
    "@agentclientprotocol/claude-agent-acp": ("0.118.1", "n7NQAQufMt8U+TGohmFpx+0/fc4SOXblDUxc+PoDphCwYKKgjw+pdiHk5tpHmldLFnaUwhAOT5uXBFS3NnCDRA=="),
    "@anthropic-ai/claude-agent-sdk": ("0.3.347", "EaFgkFe2yIOnDzmDGwBe0CCRvssdMRg2z674/R1H/iHED3yjXQ16rnIR3IX/ReyhRnIGTzHWkJDdwweiuuIAAw=="),
}
NATIVE = {
    "@openai/codex-linux-x64": ("0.178.0-linux-x64", "B/+rnXGqC65TJO29PE38R2W/q+fdUe3l/+EMtStML5l2+0RHWO++8U2nOYMz26CYIeXO4b/m6eQluGbi9Upb+g=="),
    "@anthropic-ai/claude-agent-sdk-linux-x64": ("0.3.347", "t+CTiMVVGnQm0nxAN5Pql87Gq5HaUvlnBGCAYlbfuD9wVyn3/nPnvidKNhfmBXTupkJzzseqYrxxW/W8Jir6Rg=="),
}


def verify(stage):
    lock = json.loads((stage / "package-lock.json").read_bytes())["packages"]
    for name, (version, integrity) in (PACKAGES | NATIVE).items():
        entry = lock["node_modules/" + name]
        if entry["version"] != version or entry["integrity"] != "sha512-" + integrity:
            raise RuntimeError(f"Unverified package: {name}")
    for path, entry in lock.items():
        if path and (not entry["resolved"].startswith("https://registry.npmjs.org/")
                     or not entry["integrity"].startswith("sha512-")):
            raise RuntimeError("Unexpected transitive source.")


def install(stage):
    if any(stage.iterdir()):
        raise RuntimeError("Use a fresh staging directory.")
    (stage / "package.json").write_text(json.dumps({
        "private": True, "dependencies": {name: value[0] for name, value in PACKAGES.items()}}))
    subprocess.run(["npm", "install", "--ignore-scripts", "--include=optional", "--no-audit",
                    "--no-fund", "--registry=https://registry.npmjs.org/"],
                   cwd=stage, env={"PATH": os.environ["PATH"], "HOME": str(stage)}, timeout=180, check=True)
    verify(stage)
    print("Verified Linux adapter and runtime package integrity.")


def smoke(kind, root, stage, bridge, node):
    bins = stage / "node_modules/.bin"
    adapter = bins / Path(runtime.ADAPTERS[kind]).name
    native, *setup = runtime.LOGIN[kind]
    cli = (stage / "node_modules/@anthropic-ai/claude-agent-sdk-linux-x64/claude"
           if kind == "claude-code" else bins / Path(native).name)
    # Keep all production paths unchanged. Substitute only the ephemeral
    # entry points and bypass root ownership checks for this scratch install.
    with (patch.dict(runtime.LOGIN, {kind: (str(cli), *setup)}),
          patch.object(runtime, "check_system_tool")):
        env, cwd = runtime.harness_context(Store(root / kind),
                                           {"id": "fixture", "config": {"harness": {"kind": kind}}},
                                           tools=bridge.parent)
    env["PATH"] = f"{node.parent}:{bins}:/usr/bin:/bin"

    def run(args):
        return subprocess.run(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                              check=True, timeout=20).stdout

    # Validate the setup interface without starting login or opening a URL.
    help_args = [arg for arg in setup if not arg.startswith("-")]
    help_text = run([cli, *help_args, "--help"])
    for arg in setup:
        if arg.startswith("-") and arg.encode() not in help_text:
            raise RuntimeError(f"{kind}: missing setup option {arg}.")
    print(f"PASS {kind}: native setup interface", flush=True)
    # auth-methods uses the bridge's normal initialize request over stdio.
    # It exits without creating a session or calling authenticate.
    result = json.loads(run([bridge, "auth-methods", "--agent-command", adapter,
                             "--agent-args", "", "--json"]))
    if not isinstance(result.get("methods"), list):
        raise RuntimeError(f"{kind}: missing ACP authMethods result.")
    print(f"PASS {kind}: pinned buzz-acp initialized the upstream adapter", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable", action="store_true", required=True)
    parser.add_argument("--stage", type=Path, required=True)
    parser.add_argument("--install", action="store_true")
    parser.add_argument("--tools", type=Path)
    parser.add_argument("--node", type=Path)
    args = parser.parse_args()
    stage = args.stage.resolve(strict=True)
    if os.getuid() == 0 or stage.stat().st_uid != os.getuid() or stage.stat().st_mode & 0o077:
        raise SystemExit("Use a private directory on an unprivileged disposable runner.")
    os.umask(0o077)
    if args.install:
        return install(stage)
    if not args.node or not args.tools or {name for _, name in socket.if_nameindex()} != {"lo"}:
        raise SystemExit("Require --node, --tools and an isolated loopback-only network namespace.")
    verify(stage)
    bridge = args.tools.resolve(strict=True) / "buzz-acp"
    expected = next(p["member_sha256"]["buzz-acp"] for p in dependencies.PACKAGES if p["name"] == "buzz")
    with bridge.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
            raise SystemExit("Unverified Buzz ACP bridge.")
    failed = []
    with tempfile.TemporaryDirectory(prefix="buzz-acp-") as scratch:
        for kind in ("codex", "pi", "claude-code"):
            try:
                smoke(kind, Path(scratch), stage, bridge, args.node)
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                print(f"FAIL {kind}: {type(error).__name__}", flush=True)
                failed.append(kind)
    if failed:
        raise SystemExit("ACP qualification failed for " + ", ".join(failed))


if __name__ == "__main__":
    main()
