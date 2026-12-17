"""Offline NIP-OA signing on a trusted owner device, never the agent host."""
import argparse
import datetime
import getpass
import json
import os
from pathlib import Path
import re
import sys
import warnings

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from buzz_server.enrollment import NOTICE, signing_request
from buzz_server.errors import Error
from buzz_server.identity import ORDER, decode_key, public, schnorr_sign
from buzz_server.profile import verify_owner_tag


def checked_request(raw):
    if len(raw) > 4096:
        raise ValueError()
    response = json.loads(raw)
    if set(response) == {"identity", "owner", "conditions", "digest", "notice"}:
        data = response  # The Desktop page displays the request directly.
    elif (response.get("operation") == "owner" and response.get("schema_version") == 1
          and response.get("ok") is True):
        data = response["data"]
    else:
        raise ValueError()
    limit = re.fullmatch(r"kind=0&created_at<([1-9][0-9]{0,9})", data["conditions"])
    if not limit or not all(re.fullmatch("[0-9a-f]{64}", data[field]) for field in ("identity", "owner")):
        raise ValueError()
    expires = int(limit[1])
    request = signing_request(data["identity"], data["owner"], expires)
    if request["digest"] != data["digest"]:
        raise ValueError()
    return request, expires


def owner_secret(value):
    key = decode_key(value, "nsec") if value.lower().startswith("nsec1") else value
    if not key or not re.fullmatch(r"[0-9a-fA-F]{64}", key) or not 0 < int(key, 16) < ORDER:
        raise SystemExit("Invalid owner secret. Use a valid nsec1 key or 64 hexadecimal characters.")
    return key


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request", type=Path, help="Saved --json owner request output or Desktop signing request JSON")
    parser.add_argument("output", help="New private tag file in a trusted directory")
    args = parser.parse_args()
    if os.getuid() == 0 or not all(stream.isatty() for stream in (sys.stdin, sys.stderr, sys.stdout)):
        raise SystemExit("Use an unprivileged local terminal on your trusted owner device.")
    with args.request.open("rb") as source:
        request, expires = checked_request(source.read(4097))
    # Avoid prompting for a secret when the output already exists. O_EXCL
    # below remains authoritative if a file appears after this check.
    if os.path.lexists(args.output):
        raise FileExistsError()
    print(NOTICE)
    print("Other clients may trust older profiles even after the cutoff. The agent controls event timestamps.")
    print("Agent:", request["identity"])
    print("Owner:", request["owner"])
    print("Grant:", request["conditions"])
    print("Exclusive cutoff:", datetime.datetime.fromtimestamp(expires, datetime.UTC).isoformat())
    if input("Compare both keys independently. Sign this grant? Type yes to sign: ") != "yes":
        raise SystemExit("Cancelled.")
    # Forbid getpass's echoing fallback.
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        key = owner_secret(getpass.getpass("Local owner secret (nsec1 or 64 hex characters): "))
    if public(key) != request["owner"]:
        raise SystemExit("The secret does not match the requested owner. Check the owner public key.")
    signature = schnorr_sign(key, bytes.fromhex(request["digest"])).hex()
    tag = ["auth", request["owner"], request["conditions"], signature]
    verify_owner_tag(tag, request["identity"], request["owner"], int(datetime.datetime.now().timestamp()))
    fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as destination:
        json.dump(tag, destination)
    print("Saved the signed tag. Transfer only this output file.")


if __name__ == "__main__":
    try:
        main()
    except FileExistsError:
        sys.exit("The output file already exists. Choose a new private output path.")
    except (Error, ValueError, TypeError, KeyError, AttributeError, OSError, EOFError,
            RecursionError, KeyboardInterrupt, getpass.GetPassWarning):
        sys.exit("Signing failed. Check the request, key, terminal and unused output path.")
