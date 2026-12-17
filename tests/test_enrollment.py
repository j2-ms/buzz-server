import errno
import getpass
import io
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from buzz_server.enrollment import read_tag, signing_request
from buzz_server.errors import Error
from buzz_server.identity import ORDER, public, schnorr_sign, schnorr_verify
from buzz_server.profile import owner_digest, publish_profile, verify_owner_tag
from scripts.sign_owner import check_output, checked_request, main, owner_secret, read_request, save_grant, sign


OWNER = "0" * 63 + "1"
AGENT = "0" * 63 + "2"
# Synthetic scalar 1, the same fixture as the offline move tests.
OWNER_NSEC = "nsec1" + "q" * 51 + "smhltgl"


class EnrollmentTests(unittest.TestCase):
    def test_upstream_nip_oa_vector_and_noncanonical_signature(self):
        owner = public(OWNER)
        agent = public(AGENT)
        message = owner_digest(agent, "kind=1&created_at<1713957000")
        self.assertEqual(message.hex(), "08cdecd55af4c28d3801fd69615dcf5cc04fab3bc134b38a840bf157197069a6")
        signature = bytes.fromhex("8b7df2575caf0a108374f8471722b233c53f9ff827a8b0f91861966c3b9dd5cb"
                                  "2e189eae9f49d72187674c2f5bd244145e10ff86c9f257ffe65a1ee5f108b369")
        self.assertTrue(schnorr_verify(bytes.fromhex(owner), message, signature))
        for key, sig in [(owner, signature[:-1]), (agent, signature), ("ff" * 32, signature),
                         ("00" * 32, signature), (owner, signature[:32] + ORDER.to_bytes(32, "big")),
                         (owner, b"\xff" * 32 + signature[32:])]:
            self.assertFalse(schnorr_verify(bytes.fromhex(key), message, sig))

    def test_reject_wrong_binding_invalid_signature_expired_and_other_scopes(self):
        agent, owner = public(AGENT), public(OWNER)
        for conditions in ("kind=0&", "created_at<200", "kind=1&created_at<200", "kind=0&created_at<0200",
                           "kind=0&created_at<4294967296", "kind=0&created_at<200&", "kind=0&created_at<100"):
            tag = ["auth", owner, conditions, schnorr_sign(OWNER, owner_digest(agent, conditions)).hex()]
            with self.subTest(conditions=conditions), self.assertRaises(Error):
                verify_owner_tag(tag, agent, owner, 100)
        grant = "kind=0&created_at<200"
        tag = ["auth", owner, grant, schnorr_sign(OWNER, owner_digest(agent, grant)).hex()]
        verify_owner_tag(tag, agent, owner, 199)
        for invalid, key, principal in [(tag, public("03" * 32), owner), (tag, owner, owner),
                                        (tag, agent, "00" * 32), (tag + [""], agent, owner),
                                        ([*tag[:3], "00" * 64], agent, owner), ([tag, tag], agent, owner),
                                        (None, agent, owner)]:
            with self.assertRaises(Error):
                verify_owner_tag(invalid, key, principal, 100)

    def test_local_signer_reconstructs_digest_and_rejects_untrusted_scope(self):
        request = signing_request(public(AGENT), public(OWNER), None)
        self.assertEqual(request["conditions"], "kind=0")
        self.assertIn("outlast", signing_request(public(AGENT), public(OWNER), 4294967295)["notice"])
        for warning in ("NIP-AA", "read and write", "indefinitely", "NIP-IA"):
            self.assertIn(warning, request["notice"])
        response = {"schema_version": 1, "operation": "owner", "ok": True, "data": request}
        self.assertEqual(checked_request(json.dumps(request)), checked_request(json.dumps(response)))
        with tempfile.TemporaryDirectory() as temp:
            source, dest = Path(temp) / "request", Path(temp) / "tag"
            source.write_text(json.dumps(response))
            with (patch("sys.argv", ["sign_owner.py", str(source), str(dest)]),
                  patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True),
                  patch("sys.stderr.isatty", return_value=True), patch("builtins.input", return_value="yes"),
                  patch("builtins.print") as output, patch("getpass.getpass", return_value=OWNER)):
                main()
            tag = read_tag(dest)
            self.assertNotIn(OWNER, str(output.call_args_list))
            self.assertNotIn(tag[3], str(output.call_args_list))
            verify_owner_tag(tag, public(AGENT), public(OWNER), int(time.time()))
            dest.chmod(0o644)
            with self.assertRaises(Error):
                read_tag(dest)
        for change in ({"digest": "ff" * 32}, {"conditions": ""}, {"conditions": "kind=0&created_at<1"}):
            with self.assertRaises((ValueError, Error)):
                checked_request(json.dumps({**response, "data": {**request, **change}}))
        with patch("sys.stdin", io.TextIOWrapper(io.BytesIO(b"[]" + b" " * 1023))), self.assertRaises(Error):
            read_tag("-")

    def test_signer_accepts_nsec_and_keeps_malformed_secrets_private(self):
        self.assertEqual(owner_secret(OWNER_NSEC), OWNER)
        self.assertEqual(owner_secret(OWNER_NSEC.upper()), OWNER)
        self.assertEqual(owner_secret(OWNER), OWNER)
        for invalid in (OWNER_NSEC[:-1] + "q", OWNER_NSEC.capitalize(), "npub" + OWNER_NSEC[4:],
                        "0" * 64, f"{ORDER:064x}", "not-a-secret"):
            with self.assertRaisesRegex(SystemExit, "Invalid owner secret") as failure:
                owner_secret(invalid)
            self.assertNotIn(invalid, str(failure.exception))

    def test_nsec_signs_only_for_matching_owner(self):
        agent, owner = public(AGENT), public(OWNER)
        with tempfile.TemporaryDirectory() as temp:
            source, dest = Path(temp) / "request", Path(temp) / "tag"
            with (patch("sys.argv", ["sign_owner.py", str(source), str(dest)]),
                  patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True),
                  patch("sys.stderr.isatty", return_value=True), patch("builtins.input", return_value="yes"),
                  patch("builtins.print") as output, patch("getpass.getpass", return_value=OWNER_NSEC) as secret):
                source.write_text(json.dumps(signing_request(owner, agent, None)))
                with self.assertRaisesRegex(SystemExit, "does not match"):
                    main()
                self.assertFalse(dest.exists())
                source.write_text(json.dumps(signing_request(agent, owner, None)))
                main()
                secret.reset_mock()
                with self.assertRaisesRegex(SystemExit, "already exists"):
                    main()
                secret.assert_not_called()
            tag = json.loads(dest.read_bytes())
            verify_owner_tag(tag, agent, owner, int(time.time()))
            for secret in (OWNER_NSEC, OWNER):
                self.assertNotIn(secret, str(output.call_args_list))
                self.assertNotIn(secret, dest.read_text())
            self.assertNotIn(tag[3], str(output.call_args_list))

    def test_request_diagnostics_are_specific_and_never_echo_untrusted_data(self):
        request = signing_request(public(AGENT), public(OWNER), None)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "input"
            with self.assertRaisesRegex(SystemExit, "not found"):
                read_request(path)
            with (patch.object(Path, "open", side_effect=IsADirectoryError()),
                  self.assertRaisesRegex(SystemExit, "directory")):
                read_request(path.parent)
            with (patch.object(Path, "open", side_effect=PermissionError(OWNER_NSEC)),
                  self.assertRaisesRegex(SystemExit, "Permission denied reading") as failure):
                read_request(path)
            self.assertNotIn(OWNER_NSEC, str(failure.exception))
            for raw, message in [
                ("x" * 4097, "exceeds"), (OWNER_NSEC, "valid JSON"), ("[]", "request object"),
                ('{"operation":"owner","ok":true,"schema_version":1,"data":null}', "fields"),
                (json.dumps({**request, "identity": None}), "identity"),
                (json.dumps({**request, "owner": OWNER_NSEC}), "owner"),
                (json.dumps({**request, "conditions": []}), "scope"),
                (json.dumps({**request, "conditions": "kind=0&created_at<1"}), "expired"),
                (json.dumps({**request, "digest": OWNER_NSEC}), "digest"),
            ]:
                path.write_text(raw)
                with self.assertRaisesRegex(SystemExit, message) as failure:
                    read_request(path)
                self.assertNotIn(OWNER_NSEC, str(failure.exception))

    def test_secret_and_signature_errors_are_separate(self):
        request, expires = checked_request(json.dumps(signing_request(public(AGENT), public(OWNER), 4294967295)))
        with self.assertRaisesRegex(SystemExit, "checksum"):
            owner_secret(OWNER_NSEC[:-1] + "q")
        with self.assertRaisesRegex(SystemExit, "npub is public"):
            owner_secret("npub1" + "q" * 58)
        for exception, message in [(getpass.GetPassWarning(), "Cannot hide"), (EOFError(), "Could not read")]:
            with (patch("getpass.getpass", side_effect=exception), self.assertRaisesRegex(SystemExit, message)):
                sign(request, expires)
        with patch("getpass.getpass", return_value=OWNER_NSEC):
            with (patch("scripts.sign_owner.public", side_effect=Error("identity_unavailable", OWNER_NSEC)),
                  self.assertRaisesRegex(SystemExit, "OpenSSL") as failure):
                sign(request, expires)
            self.assertNotIn(OWNER_NSEC, str(failure.exception))
            with patch("time.time", return_value=expires), self.assertRaisesRegex(SystemExit, "expired during"):
                sign(request, expires)
            with (patch("scripts.sign_owner.verify_owner_tag", side_effect=Error("invalid_attestation", OWNER_NSEC)),
                  self.assertRaisesRegex(SystemExit, "failed verification") as failure):
                sign(request, expires)
            self.assertNotIn(OWNER_NSEC, str(failure.exception))

    def test_signer_reports_root_and_redirected_terminal_before_requesting_any_secret(self):
        with (patch("sys.argv", ["sign_owner.py", "request", "grant"]),
              patch("getpass.getpass") as secret, patch("sys.stdin.isatty", return_value=False)):
            with patch("os.getuid", return_value=0), self.assertRaisesRegex(SystemExit, "unprivileged"):
                main()
            with patch("os.getuid", return_value=1000), self.assertRaisesRegex(SystemExit, "interactive"):
                main()
            secret.assert_not_called()

    def test_output_preflight_reports_directory_errors_before_secret_prompt(self):
        with tempfile.TemporaryDirectory() as temp:
            parent = Path(temp) / "parent"
            dest = parent / "grant"
            with self.assertRaisesRegex(SystemExit, "directory does not exist"):
                check_output(dest)
            parent.write_bytes(b"file")
            with self.assertRaisesRegex(SystemExit, "not a directory"):
                check_output(dest)
            with (patch("sys.argv", ["sign_owner.py", "request", str(dest)]),
                  patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True),
                  patch("sys.stderr.isatty", return_value=True), patch("scripts.sign_owner.read_request", return_value=({}, 1)),
                  patch.object(Path, "stat", side_effect=PermissionError(OWNER_NSEC)),
                  patch("getpass.getpass") as secret, self.assertRaisesRegex(SystemExit, "Permission denied accessing") as failure):
                main()
            secret.assert_not_called()
            self.assertNotIn(OWNER_NSEC, str(failure.exception))

    def test_grant_output_errors_do_not_overwrite_or_disclose_data(self):
        with tempfile.TemporaryDirectory() as temp:
            dest = Path(temp) / "grant"
            dest.write_bytes(b"original")
            with self.assertRaisesRegex(SystemExit, "already exists"):
                save_grant(dest, [])
            self.assertEqual(dest.read_bytes(), b"original")
            for exception, message in [(PermissionError(), "Permission denied creating"),
                                       (FileNotFoundError(), "directory does not exist"),
                                       (OSError(errno.ENOSPC, OWNER_NSEC), "No space")]:
                with (patch("os.open", side_effect=exception), self.assertRaisesRegex(SystemExit, message) as failure):
                    save_grant(dest, [])
                self.assertNotIn(OWNER_NSEC, str(failure.exception))
            with (patch("json.dump", side_effect=OSError(OWNER_NSEC)),
                  self.assertRaisesRegex(SystemExit, "partial file") as failure):
                save_grant(Path(temp) / "partial", [])
            self.assertNotIn(OWNER_NSEC, str(failure.exception))

    def test_full_ownership_is_bound_to_both_keys_and_empty_conditions(self):
        from buzz_server.enrollment import summary
        agent, owner = public(AGENT), public(OWNER)
        tag = ["auth", owner, "", schnorr_sign(OWNER, owner_digest(agent, "")).hex()]
        self.assertIsNone(verify_owner_tag(tag, agent, owner, 100))
        doc = {"identity": agent, "config": {"owner": owner}, "owner_auth": tag}
        self.assertEqual(summary(doc)["owner_grant"], {"state": "permanent", "scope": "full"})
        for key, principal, conditions in [(public("03" * 32), owner, ""), (agent, public("03" * 32), ""),
                                           (agent, owner, "kind=0")]:
            with self.assertRaises(Error):
                verify_owner_tag(["auth", principal, conditions, tag[3]], key, principal, 100)
        # A remote request cannot turn the offline signer into a full signer.
        request = signing_request(agent, owner, None)
        request.update(conditions="", digest=owner_digest(agent, "").hex())
        with self.assertRaisesRegex(ValueError, "scope"):
            checked_request(json.dumps(request))

    def test_permanent_grant_requires_its_own_signature(self):
        from buzz_server.enrollment import summary
        agent, owner = public(AGENT), public(OWNER)
        conditions = "kind=0"
        tag = ["auth", owner, conditions, schnorr_sign(OWNER, owner_digest(agent, conditions)).hex()]
        self.assertIsNone(verify_owner_tag(tag, agent, owner, 4294967296))
        doc = {"owner_auth": tag, "identity": agent, "config": {"owner": owner}}
        self.assertEqual(summary(doc)["owner_grant"], {"state": "permanent", "scope": "profile"})
        with self.assertRaises(Error):
            verify_owner_tag(tag, public("03" * 32), owner, 100)
        tag[2] = "kind=0&created_at<101"
        self.assertEqual(summary(doc)["owner_grant"]["state"], "invalid")
        tag[3] = schnorr_sign(OWNER, owner_digest(agent, tag[2])).hex()
        self.assertEqual(summary(doc)["owner_grant"], {"state": "expired", "expires": 101, "scope": "profile"})
        tag[2] = conditions
        with self.assertRaises(Error):
            verify_owner_tag(tag, agent, owner, 100)

    def test_event_time_after_wait_must_be_inside_grant(self):
        agent, owner = public(AGENT), public(OWNER)
        conditions = "kind=0&created_at<101"
        tag = ["auth", owner, conditions, schnorr_sign(OWNER, owner_digest(agent, conditions)).hex()]
        current = {"kind": 0, "pubkey": agent, "created_at": 100}
        profile = {"name": "Fixture", "about": "", "avatar": ""}
        with (patch("buzz_server.profile.post", side_effect=[[current], {"accepted": True}]) as post,
              patch("buzz_server.profile.time.time", side_effect=[100, 100, 101]),
              patch("buzz_server.profile.time.sleep")):
            publish_profile("wss://relay.example.test", profile, AGENT, agent, owner_tag=tag, principal=owner)
        event = post.call_args.args[2]
        self.assertEqual(event["created_at"], 101)
        self.assertEqual(event["tags"], [])
