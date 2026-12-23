"""Live adoption evidence with synthetic NSS, sudo and relay transport."""
from base64 import b64decode
from contextlib import redirect_stdout
from hashlib import sha256
from http.client import HTTPResponse
import io
import json
import os
from pathlib import Path
import pwd
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from buzz_server import adoption_reply as proof, identity, profile
from buzz_server.accounts import binding_for
from buzz_server.errors import Error
from buzz_server.storage import Store, atomic


class AdoptionReplyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.agent, cls.owner, cls.other = identity.generate(), identity.generate(), identity.generate()
        cls.now = 1800000000
        cls.channel, cls.challenge = str(uuid4()), "ed" * 12
        cls.profile = {"display_name": "Synthetic ☕", "about": "", "picture": "", "is_agent": True}
        cls.grant = cls.authorization()
        cls.fingerprint = sha256(profile.json_bytes(cls.grant)).hexdigest()

    @classmethod
    def authorization(cls, scope="", owner=None, agent=None):
        key, principal = owner or cls.owner
        signature = identity.schnorr_sign(key, profile.owner_digest(agent or cls.agent[1], scope))
        return ["auth", principal, scope, signature.hex()]

    def setUp(self):
        self.enterContext(patch("time.time", return_value=self.now))
        self.enterContext(patch.object(profile, "relay_tls_context"))
        self.connect = self.enterContext(patch.object(profile, "HTTPSConnection"))
        self.enterContext(patch.object(profile, "HTTPConnection", side_effect=AssertionError("unexpected transport")))
        self.runner = self.enterContext(patch.object(proof, "run", side_effect=self.launch))
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.entry = SimpleNamespace(pw_name="fixture", pw_uid=os.getuid(), pw_gid=os.getgid(), pw_dir=str(self.home))
        self.manager = Mock()
        self.manager.binding = binding_for(self.home / "operator", "trial", self.entry)
        self.manager.supervisor.payload = self.home / "worker"
        self.manager.commands.target.side_effect = self.sign
        self.config = {"relay_url": "wss://relay.example.test/nested", "owner": self.owner[1],
                       "profile": {"name": self.profile["display_name"], "avatar": "", "about": ""},
                       "prompt_file": "/PRIVATE/prompt", "provider": {"kind": "pi-managed"},
                       "harness": {"kind": "pi", "command": "/usr/local/bin/pi-acp"}}
        self.store = Store(Path(self.manager.binding.data) / "state")
        self.doc = {"id": "trial", "identity": self.agent[1], "version": 1, "revision": 1,
                    "config": self.config, "desired": "stopped"}
        self.store.save(self.doc)
        atomic(self.store.directory("trial") / "identity.key", self.agent[0].encode())

    def sign(self, program, *, input):
        # Run the fixed signing program in process with a disposable home.
        output = io.StringIO()
        with (patch.object(pwd, "getpwnam", return_value=self.entry),
              patch.object(sys, "stdin", io.StringIO(input.decode())), patch.object(sys, "path", sys.path.copy()),
              redirect_stdout(output)):
            exec(program, {"__name__": "__main__"})
        for private in (self.agent[0], self.owner[0], self.grant[3], "PRIVATE", self.challenge):
            self.assertFalse(any(private in value for value in (program, input.decode(), output.getvalue())))
        self.assertNotIn(str(self.home), program)
        self.assertNotIn(self.config["relay_url"], program)
        self.assertRegex(output.getvalue(), "^[0-9a-f]{128}$")
        return output.getvalue().encode("ascii")

    def launch(self, argv, *, input, **kwargs):
        self.assertEqual(argv, ["/usr/bin/python3", "-IB", "-c", proof.FETCH])
        self.assertEqual(kwargs, dict(cwd="/", env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}, umask=0o077,
                                      timeout=15, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL))
        for private in (self.agent[0], self.owner[0], self.grant[3], self.challenge, "PRIVATE"):
            self.assertFalse(private.encode() in input)
        self.assertEqual(json.loads(input)[0], str(Path(proof.__file__).absolute().parent.parent))
        output = io.BytesIO()
        with (patch.object(sys, "stdin", io.StringIO(input.decode())), patch.object(sys, "path", sys.path.copy()),
              patch.object(sys, "stdout", SimpleNamespace(buffer=output))):
            exec(argv[-1], {"__name__": "__main__"})
        return SimpleNamespace(returncode=0, stdout=output.getvalue())

    def pair(self, *, author=None, signer=None, channel=None, target=None, parent=None, thread=False,
             text=None, answer=None, sent=None, replied=None):
        tags = [["h", channel or self.channel], ["p", target or self.agent[1]]]
        if thread:
            tags.append(["e", "ca" * 32, "", "reply"])
        request = profile.signed_event(*(author or self.owner), 9, text or proof.mention(self.challenge),
                                       tags, sent or self.now - 2)
        reply = profile.signed_event(*(signer or self.agent), 9, answer or self.challenge,
                                     [tags[0], ["e", parent or request["id"], "", "reply"]], replied or self.now - 1)
        return request, reply

    def metadata(self, *, author=None, content=None, tags=None, created=None):
        return profile.signed_event(*(author or self.agent), 0, content or json.dumps(self.profile),
                                    tags or [], created or self.now - 1)

    @staticmethod
    def page(body, *, status=200, headers=None):
        data = body if isinstance(body, bytes) else profile.json_bytes(body)
        if headers is None:
            headers = f"Content-Length: {len(data)}".encode()
        stream = io.BytesIO(f"HTTP/1.1 {status} Fixture\r\n".encode() + headers + b"\r\n\r\n" + data)
        response = HTTPResponse(SimpleNamespace(makefile=lambda mode: stream))
        response.begin()
        return response

    def serve(self, *responses):
        self.connect.return_value.getresponse.side_effect = [
            item if isinstance(item, HTTPResponse) else self.page(item) for item in responses]

    def verify(self, **changes):
        args = dict(manager=self.manager, config=self.config, identity=self.agent[1], channel=self.channel,
                    challenge=self.challenge, since=self.now - 3)
        return proof.verify(**{**args, **changes})

    def refused(self, *responses, metadata=False, **changes):
        self.serve(*responses)
        with self.assertRaises(Error) as caught:
            if metadata:
                proof.check_profile(self.manager, self.config, self.agent[1], **changes)
            else:
                self.verify(**changes)
        self.assertEqual(caught.exception.code, "adoption_profile" if metadata else "adoption_reply")
        for private in (self.challenge, self.agent[0], self.grant[3], self.config["relay_url"], "PRIVATE", str(self.home)):
            self.assertFalse(private in str(caught.exception))

    def test_original_full_grant_required_on_both_profile_and_reply(self):
        self.store.save({**self.doc, "owner_auth": self.grant})
        current = self.metadata(tags=[self.grant])
        request, bare = self.pair()

        def signed(tags):
            return profile.signed_event(*self.agent, 9, self.challenge, bare["tags"] + tags, bare["created_at"])

        reply = signed([self.grant])
        self.serve([self.metadata(created=self.now - 3), current], [request], [reply])
        self.assertEqual(proof.check_profile(self.manager, self.config, self.agent[1], self.fingerprint), current["id"])
        self.assertEqual(self.verify(grant_sha256=self.fingerprint), reply["id"])
        # Even a second valid unrestricted signature for the same keys is a replacement.
        for tags in ([], [self.authorization()], [self.grant, self.grant], [self.grant, ["delegation"]],
                     [self.authorization("kind=0")], [self.authorization(owner=self.other)],
                     [self.authorization(agent=self.other[1])], [[*self.grant[:3], "00" * 64]]):
            self.refused([self.metadata(tags=tags)], metadata=True, grant_sha256=self.fingerprint)
            self.refused([request], [signed(tags)], grant_sha256=self.fingerprint)
        self.refused([request], [reply, bare], grant_sha256=self.fingerprint)
        self.refused([request], [{**reply, "sig": bare["sig"]}], grant_sha256=self.fingerprint)
        self.refused([current, self.metadata(created=self.now - 2, tags=[self.authorization()])],
                     metadata=True, grant_sha256=self.fingerprint)

    def test_readback_checks_signature_and_scope_even_with_matching_hash(self):
        request, bare = self.pair()
        for tag in (self.authorization("kind=0"), self.authorization(owner=self.other),
                    self.authorization(agent=self.other[1]), [*self.grant[:3], "00" * 64]):
            fingerprint = sha256(profile.json_bytes(tag)).hexdigest()
            self.store.save({**self.doc, "owner_auth": tag})
            self.refused(grant_sha256=fingerprint)
            # Independently verify relay evidence even if the signing helper is compromised.
            reply = profile.signed_event(*self.agent, 9, self.challenge, bare["tags"] + [tag], bare["created_at"])
            with patch.object(proof, "_read", side_effect=[[self.metadata(tags=[tag])], [request], [reply]]):
                self.refused(metadata=True, grant_sha256=fingerprint)
                self.refused(grant_sha256=fingerprint)
        self.store.save(self.doc)
        self.refused(grant_sha256=self.fingerprint)
        self.store.save({**self.doc, "owner_auth": self.grant})
        self.refused(grant_sha256="00" * 32)
        self.refused()
        self.connect.assert_not_called()

    def test_query_is_authenticated_and_limited_to_the_selected_relay_and_thread(self):
        request, reply = self.pair()
        self.serve([request], [reply])
        self.assertEqual(self.verify(), reply["id"])
        self.manager.deployment.validate.assert_called_with(self.manager.supervisor)
        calls = self.connect.return_value.request.call_args_list
        self.assertEqual(len(calls), 2)
        nonces = set()
        for call, rule in zip(calls, ({"kinds": [9], "authors": [self.owner[1]], "#p": [self.agent[1]],
                                       "since": self.now - 3, "limit": 32},
                                      {"kinds": [9], "authors": [self.agent[1]], "#e": [request["id"]], "limit": 2})):
            method, path, body, headers = call.args
            self.assertEqual((method, path, json.loads(body)), ("POST", "/nested/query", [rule]))
            auth = json.loads(b64decode(headers["Authorization"].removeprefix("Nostr ")))
            tags = dict(auth["tags"])
            nonces.add(tags.pop("nonce"))
            self.assertEqual(tags, {"u": "https://relay.example.test/nested/query", "method": "POST",
                                    "payload": sha256(body).hexdigest()})
            self.assertEqual((auth["pubkey"], auth["kind"], auth["content"]), (self.agent[1], 27235, ""))
        self.assertEqual(len(nonces), 2)
        # A return can happen within the same second. It needs its own code.
        self.refused([request], [reply], challenge="aa" * 12)

    def test_no_selection_from_multiple_replies_or_truncated_mentions(self):
        request, reply = self.pair()
        _, failure = self.pair(answer="PRIVATE: authorization rejected")
        for replies in ([], [failure], [failure, reply], [reply, failure], [reply, reply]):
            self.refused([request], replies)
        unrelated, _ = self.pair(text="Another message")
        for requests in ([], [request, request], [request] + [unrelated] * 31):
            self.refused(requests, [reply])
        self.serve([unrelated, request], [reply])
        self.assertEqual(self.verify(), reply["id"])

    def test_wrong_or_forged_event_and_misleading_signed_content(self):
        for changes in ({"author": self.other}, {"signer": self.other}, {"channel": str(uuid4())},
                        {"target": self.other[1]}, {"parent": "44" * 32}, {"thread": True},
                        {"text": self.challenge}, {"answer": "PRIVATE " + self.challenge},
                        {"sent": self.now - 4}, {"replied": self.now + 1}, {"replied": self.now - 3}):
            with self.subTest(field=next(iter(changes))):
                request, reply = self.pair(**changes)
                self.refused([request], [reply])
        request, reply = self.pair()
        self.refused([{**request, "sig": "00" * 64}], [reply])
        self.refused([request], [{**reply, "id": "00" * 32}])
        self.refused([request], profile.json_bytes([reply]).replace(b'{"id":', b'{"id":"PRIVATE","id":'))

    def test_authorize_only_a_verified_parent_and_reject_grants_or_extra_recipients(self):
        request, reply = self.pair()
        self.refused([{**request, "sig": "00" * 64}])
        self.assertEqual(self.manager.commands.target.call_count, 1)
        for tag in (["auth", "PRIVATE"], ["delegation", "unsupported"], ["p", self.other[1]]):
            ambiguous = profile.signed_event(*self.owner, 9, request["content"], request["tags"] + [tag],
                                             request["created_at"])
            self.refused([ambiguous])
            redirected = profile.signed_event(*self.agent, 9, reply["content"], reply["tags"] + [tag],
                                              reply["created_at"])
            self.refused([request], [redirected])
        addressed = profile.signed_event(*self.agent, 9, self.challenge, reply["tags"] + [["p", self.owner[1]]],
                                         reply["created_at"])
        self.serve([request], [addressed])
        self.assertEqual(self.verify(), addressed["id"])

    def test_no_network_for_wrong_authority_or_invalid_signature(self):
        for changes in ({"channel": "wrong"}, {"channel": "00000000-0000-0000-0000-000000000000"},
                        {"challenge": "!"}, {"since": True},
                        {"config": {**self.config, "relay_url": "ws://relay.example.test"}}):
            self.refused(**changes)
        self.manager.commands.target.assert_not_called()
        for changes in ({"owner": self.other[1]}, {"relay_url": "wss://other.example.test"}):
            self.refused(config={**self.config, **changes})
        self.store.save({**self.doc, "owner_auth": ["auth", "PRIVATE"]})
        self.refused()
        for invalid in (b"PRIVATE", b"00" * 64, b"\xff" * 128, Error("target", "PRIVATE")):
            self.manager.commands.target.side_effect = [invalid]
            self.refused()
        self.manager.deployment.validate.side_effect = Error("deployment", "PRIVATE")
        self.manager.commands.target.reset_mock()
        self.refused()
        self.manager.commands.target.assert_not_called()
        self.connect.assert_not_called()

    def test_require_the_signed_latest_profile_including_optional_nip05(self):
        current = self.metadata(content=json.dumps({**self.profile, "nip05": "agent@example.test"}))
        old = self.metadata(created=self.now - 10, content=json.dumps({**self.profile, "about": "Older"}))
        for page in ([old, current], [current, old], [current]):
            self.serve(page)
            self.assertEqual(proof.check_profile(self.manager, self.config, self.agent[1]), current["id"])
        for page in ([], [current, current], [current, self.metadata()],
                     [self.metadata(author=self.other)], [self.metadata(created=self.now + 1)],
                     [self.metadata(tags=[["auth", "PRIVATE"]])], [self.metadata(tags=[["unknown"]])],
                     [{**current, "sig": "00" * 64}], [{**current, "kind": False}], [old]):
            self.refused(page, metadata=True)
        for change in ({"display_name": "PRIVATE"}, {"picture": "other"}, {"is_agent": 1}, {"nip05": []},
                       {"unsupported": "PRIVATE"}):
            self.refused([self.metadata(content=json.dumps({**self.profile, **change}))], metadata=True)
        duplicate = '{"about":"PRIVATE",' + json.dumps(self.profile)[1:]
        self.refused([self.metadata(content=duplicate)], metadata=True)

    def test_failed_or_malformed_relay_readback_stays_private(self):
        for raw in (b"\xff", b'{"verified":true}', b"PRIVATE" * 20000):
            self.refused(raw)
        self.refused(self.page([], status=302))
        self.connect.side_effect = OSError("PRIVATE")
        self.refused(metadata=True)

    def test_partial_or_ambiguous_http_cannot_establish_uniqueness(self):
        request, reply = self.pair()
        data = profile.json_bytes([reply])
        size = len(data)
        length = f"Content-Length: {size}".encode()
        chunked = b"Transfer-Encoding: chunked"
        for headers in (b"Connection: close", length + b"\r\nContent-Range: bytes 0-9/20",
                        length + b"\r\n" + length, length + b"\r\n" + chunked,
                        f"Content-Length: {size + 1}".encode(), b"Content-Length: 200000"):
            self.refused([request], self.page(data, headers=headers))
        self.refused([request], self.page(data, status=206))
        chunk = f"{size:x}\r\n".encode() + data + b"\r\n"
        self.refused([request], self.page(chunk, headers=chunked))
        self.serve([request], self.page(chunk + b"0\r\n\r\n", headers=chunked))
        self.assertEqual(self.verify(), reply["id"])

    def test_fetch_deadline_or_child_failure_never_accepts_partial_output(self):
        raw = profile.json_bytes([self.metadata()])
        self.runner.side_effect = [subprocess.TimeoutExpired("PRIVATE", 15, output=raw),
                                   SimpleNamespace(returncode=1, stdout=raw)]
        self.refused(metadata=True)
        self.refused(metadata=True)
        self.connect.assert_not_called()

    def test_fetch_cannot_reuse_authorization_for_a_different_query(self):
        self.serve([self.metadata()])
        proof.check_profile(self.manager, self.config, self.agent[1])
        _, relay, rule, signed = json.loads(self.runner.call_args.kwargs["input"])
        self.connect.reset_mock()
        with self.assertRaises(ValueError):
            proof._fetch(relay, {**rule, "limit": 1}, signed)
        self.connect.assert_not_called()
