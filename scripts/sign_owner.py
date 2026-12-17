"""Offline NIP-OA signing on a trusted owner device, never the agent host."""
import argparse
import datetime
import errno
import getpass
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
import warnings

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from buzz_server.enrollment import signing_request
from buzz_server.errors import Error
from buzz_server.identity import ORDER, decode_key, public, schnorr_sign
from buzz_server.profile import verify_owner_tag


class InvalidRequest(ValueError):
    """Only fixed, safe diagnostics may reach the terminal."""


def checked_request(raw):
    if len(raw) > 4096:
        raise InvalidRequest("The request exceeds 4096 bytes. Save only the owner request JSON.")
    try:
        response = json.loads(raw)
    except (ValueError, RecursionError):
        raise InvalidRequest("The request is not valid JSON. Save a fresh owner request.") from None
    if not isinstance(response, dict):
        raise InvalidRequest("Expected an owner request object. Check that you selected the request file.")
    if (response.get("operation") == "owner" and response.get("schema_version") == 1
            and response.get("ok") is True):
        data = response.get("data")
    else:
        data = response  # The Desktop page displays the request directly.
    if not isinstance(data, dict) or set(data) != {"identity", "owner", "conditions", "digest", "notice"}:
        raise InvalidRequest("Unexpected request fields. Use --json owner request or the Desktop signing request.")
    for field in ("identity", "owner"):
        if not isinstance(data[field], str) or not re.fullmatch("[0-9a-f]{64}", data[field]):
            raise InvalidRequest(f"Invalid public key in request field '{field}'. Generate a new request.")
    if data["identity"] == data["owner"]:
        raise InvalidRequest("The owner and agent must have different public keys.")
    conditions = data["conditions"]
    limit = isinstance(conditions, str) and re.fullmatch(r"kind=0&created_at<([1-9][0-9]{0,9})", conditions)
    if conditions != "kind=0" and not limit:
        raise InvalidRequest("Unsupported grant scope. Request only a kind-0 profile grant.")
    expires = int(limit[1]) if limit else None
    if expires is not None and expires > 4294967295:
        raise InvalidRequest("The requested cutoff is out of range. Choose an earlier cutoff.")
    try:
        request = signing_request(data["identity"], data["owner"], expires)
    except Error:
        raise InvalidRequest("The request has expired. Check the clock and generate a fresh request.") from None
    if request["digest"] != data["digest"]:
        raise InvalidRequest("The request digest does not match the keys and scope. Discard it and request a new one.")
    return request, expires


def read_request(path):
    try:
        with path.open("rb") as source:
            return checked_request(source.read(4097))
    except InvalidRequest as error:
        raise SystemExit(str(error)) from None
    except FileNotFoundError:
        raise SystemExit("Request file not found. Check the input path.") from None
    except IsADirectoryError:
        raise SystemExit("The request path is a directory. Select the request JSON file.") from None
    except PermissionError:
        raise SystemExit("Permission denied reading the request. Check the input file permissions.") from None
    except OSError:
        raise SystemExit("Could not read the request file. Check the input path and storage.") from None


def owner_secret(value):
    if value.lower().startswith("npub1"):
        raise SystemExit("Invalid owner secret. An npub is public. Use your private nsec key.")
    if value.lower().startswith("nsec1"):
        key = decode_key(value, "nsec")
        if not key:
            raise SystemExit("Invalid owner secret. The nsec encoding or checksum is invalid. Copy the full key again.")
    elif re.fullmatch(r"[0-9a-fA-F]{64}", value):
        key = value
    else:
        raise SystemExit("Invalid owner secret. Use an nsec1 key or exactly 64 hexadecimal characters.")
    if not 0 < int(key, 16) < ORDER:
        raise SystemExit("Invalid owner secret. The private key is outside the valid range.")
    return key


def sign(request, expires):
    try:
        # Forbid getpass's echoing fallback.
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            key = owner_secret(getpass.getpass("Local owner secret (nsec1 or 64 hex characters): "))
    except getpass.GetPassWarning:
        raise SystemExit("Cannot hide the secret input. Use a private local terminal.") from None
    except (EOFError, OSError):
        raise SystemExit("Could not read the secret from the terminal. Retry in a private terminal.") from None
    try:
        if public(key) != request["owner"]:
            raise SystemExit("The secret does not match the requested owner. Check the owner public key.")
        signature = schnorr_sign(key, bytes.fromhex(request["digest"])).hex()
    except Error:
        raise SystemExit("OpenSSL failed. Check /usr/bin/openssl and its secp256k1 support.") from None
    tag = ["auth", request["owner"], request["conditions"], signature]
    now = int(time.time())
    if expires is not None and now >= expires:
        raise SystemExit("The request expired during signing. Generate a fresh request.")
    try:
        verify_owner_tag(tag, request["identity"], request["owner"], now)
    except Error:
        raise SystemExit("The generated signature failed verification. No grant was saved.") from None
    return tag


EXISTS = "The output file already exists. Choose a new private output path."


def check_output(path):
    # O_EXCL in save_grant remains authoritative after these early checks.
    if os.path.lexists(path):
        raise SystemExit(EXISTS)
    try:
        mode = Path(path).parent.stat().st_mode
    except PermissionError:
        raise SystemExit("Permission denied accessing the output directory. Choose a private directory you control.") from None
    except (FileNotFoundError, NotADirectoryError):
        raise SystemExit("The output directory does not exist. Choose an existing private directory.") from None
    except OSError:
        raise SystemExit("Cannot inspect the output directory. Check the destination filesystem.") from None
    if not stat.S_ISDIR(mode):
        raise SystemExit("The output parent is not a directory. Check the destination path.")


def save_grant(path, tag):
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise SystemExit(EXISTS) from None
    except (FileNotFoundError, NotADirectoryError):
        raise SystemExit("The output directory does not exist. Choose an existing private directory.") from None
    except PermissionError:
        raise SystemExit("Permission denied creating the grant. Choose a writable private directory.") from None
    except OSError as error:
        if error.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)):
            raise SystemExit("No space to create the grant. Check free space and quota.") from None
        raise SystemExit("Cannot create the output file. Check the destination filesystem.") from None
    try:
        with os.fdopen(fd, "w") as destination:
            json.dump(tag, destination)
    except OSError:
        raise SystemExit("Writing the grant failed. Do not use the partial file. Retry with a new path.") from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request", type=Path, help="Saved --json owner request output or Desktop signing request JSON")
    parser.add_argument("output", help="New private tag file in a trusted directory")
    args = parser.parse_args()
    if os.getuid() == 0:
        raise SystemExit("Run the signer as an unprivileged user on your trusted owner device.")
    if not all(stream.isatty() for stream in (sys.stdin, sys.stderr, sys.stdout)):
        raise SystemExit("The signer needs an interactive local terminal with no redirection.")
    request, expires = read_request(args.request)
    check_output(args.output)
    # checked_request reconstructed the notice locally from the signed scope.
    print(request["notice"])
    if expires is not None:
        print("Other clients may trust older profiles even after the cutoff. The agent controls event timestamps.")
    print("Agent:", request["identity"])
    print("Owner:", request["owner"])
    print("Grant:", request["conditions"])
    if expires is not None:
        print("Exclusive cutoff:", datetime.datetime.fromtimestamp(expires, datetime.UTC).isoformat())
    question = "Sign this permanent grant with no expiry?" if expires is None else "Sign this temporary grant?"
    if input(f"Compare both keys independently. {question} Type yes to sign: ") != "yes":
        raise SystemExit("Cancelled.")
    save_grant(args.output, sign(request, expires))
    print("Saved the signed tag. Transfer only this output file.")


if __name__ == "__main__":
    try:
        main()
    except (EOFError, KeyboardInterrupt):
        sys.exit("Signing interrupted. Check the output before retrying.")
    except OSError:
        sys.exit("Terminal I/O failed. Check the output before retrying.")
