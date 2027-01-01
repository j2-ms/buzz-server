"""Check real Cosign with a signed Stacksmith fixture. Never run the fixture or sign anything."""
import argparse
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch


# Immutable public release. Its workflow uses the same issuer, event and tag convention.
NUMBER = "0.6.0"
REVISION = "161292abc812f1aff7195236452bce876136d31a"
URL = f"https://github.com/j2-ms/stacksmith/releases/download/v{NUMBER}/"
FILES = {
    "install.sh": (29605, "3dbcf68579315df79baeb2c27624ccb001beaf41be4edef37e82ec1a02eed68e"),
    "install.sh.sigstore.json": (10115, "cf3344bdc5cf6c46b12587b0219dbcb563798f2ea921c7e60009302a2685a630"),
}


def trial(bootstrap, directory):
    if bootstrap.REPO != "repos/j2-ms/buzz-server":
        raise SystemExit("FAIL Unexpected Buzz Server publisher.")
    # The fixture is outside the product's download allowlist. Use only these two
    # fixed URLs and check both pins before giving the files to the verifier.
    for name, (size, digest) in FILES.items():
        path = directory / name
        bootstrap.transfer(URL + name, path, size)
        bootstrap.check_file(path, size, digest)
        if path.stat().st_mode & 0o111:
            raise SystemExit("FAIL Stacksmith fixtures must be non-executable.")
    payload = directory / "install.sh"
    tools = directory / "tools"
    tools.mkdir()
    print(f"Checked Stacksmith v{NUMBER} fixture pins. Downloading pinned Cosign.", flush=True)
    tool = bootstrap.verifier(tools)

    def refuse(case, number=NUMBER, revision=REVISION):
        try:
            bootstrap.verify_signature(tool, payload, number, revision)
        except bootstrap.Refused:
            return
        raise SystemExit(f"FAIL Cosign accepted {case}.")

    # Only the expected repository changes. Exercise the actual command, certificate
    # policy and trust roots with the original bundle and one mismatch at a time.
    print("Checking the real signature and synthetic mismatches.", flush=True)
    with patch.object(bootstrap, "REPO", "repos/j2-ms/stacksmith"):
        bootstrap.verify_signature(tool, payload, NUMBER, REVISION)
        refuse("a different revision", revision="0" + REVISION[1:])
        refuse("a different release tag", number="0.6.1")
        original = payload.read_bytes()
        payload.write_bytes(bytes([original[0] ^ 1]) + original[1:])
        refuse("a changed payload")
        payload.write_bytes(original)
        bootstrap.verify_signature(tool, payload, NUMBER, REVISION)
    refuse("a Stacksmith signature as the Buzz Server workflow")
    print(f"PASS pinned Cosign verified Stacksmith v{NUMBER} and refused wrong workflow, revision, tag and bytes.")


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--disposable", action="store_true", required=True)
    parser.parse_args()
    if (sys.platform != "linux" or os.uname().machine != "x86_64" or os.getuid() == 0 or
            os.geteuid() != os.getuid() or sys.version_info < (3, 12) or not sys.flags.isolated or
            not sys.dont_write_bytecode):
        parser.error("Use an unprivileged disposable Ubuntu amd64 runner with python3 -IB.")
    os.umask(0o077)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from buzz_server import bootstrap

    with tempfile.TemporaryDirectory(prefix=".buzz-publisher-", dir=Path.home()) as scratch:
        os.environ.clear()
        os.environ.update(HOME=scratch, PATH="/usr/bin:/bin", LANG="C.UTF-8")
        trial(bootstrap, Path(scratch))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # Transport diagnostics can include signed redirect queries.
        sys.exit(f"FAIL publisher compatibility check ({type(error).__name__}). Check GitHub, pins and Sigstore.")
