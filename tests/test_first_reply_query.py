"""Signed, synthetic Buzz events and a local stand-in for target-UID execution."""
from hashlib import sha256
import http.client
import io
import json
import os
from pathlib import Path
import pwd
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4
from zipfile import ZipFile

from buzz_server import first_reply, identity, profile
from buzz_server.accounts import binding_for
from buzz_server.errors import Error
from buzz_server.storage import Store, atomic


class SignedReplyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.agent, cls.owner, cls.other = identity.generate(), identity.generate(), identity.generate()
        cls.channel = str(uuid4())
        cls.now = 1800000000
        cls.code = "honey-0123456789abcdef"

    def setUp(self):
        self.wait = Mock()
        self.enterContext(patch.object(first_reply, "time", SimpleNamespace(time=lambda: self.now, sleep=self.wait)))
        self.post = Mock()
        self.enterContext(patch.object(http.client, "HTTPSConnection", side_effect=AssertionError("no network")))
        self.enterContext(patch.object(http.client, "HTTPConnection", side_effect=AssertionError("no network")))
        self.progress = Mock()
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.user = SimpleNamespace(pw_name="fixture", pw_uid=os.getuid(), pw_gid=os.getgid(), pw_dir=str(self.home))
        self.manager = Mock()
        self.manager.binding = binding_for(self.home / "operator", "luna", self.user)
        self.manager.supervisor.payload = self.home / "worker"
        self.manager.supervisor.inspect.return_value = {
            "ActiveState": "active", "MainPID": "25", "InvocationID": "56" * 16}
        self.manager.commands.target.side_effect = self.target
        directory = self.home
        for part in Path(self.manager.binding.data).relative_to(self.home).parts:
            directory /= part
            directory.mkdir(mode=0o700)
        self.store = Store(Path(self.manager.binding.data) / "state")
        self.doc = {"version": 1, "id": "luna", "identity": self.agent[1], "desired": "running", "revision": 3,
                    "config": {"relay_url": "wss://relay.example.test/private", "owner": self.owner[1],
                               "profile": {"name": "Luna", "about": "", "avatar": ""}, "prompt_file": "/PRIVATE",
                               "harness": {"kind": "pi", "command": "/usr/local/bin/pi-acp"},
                               "provider": {"kind": "pi-managed"}}}
        self.store.save(self.doc)
        self.key = self.store.directory("luna") / "identity.key"
        atomic(self.key, self.agent[0].encode())
        self.check = {"identity": self.agent[1], "revision": 3, "owner": self.owner[1],
                      "relay_sha256": sha256(self.doc["config"]["relay_url"].encode()).hexdigest(),
                      "code": self.code, "since": self.now - 3, "invocation": "56" * 16}

    def target(self, program, *, input):
        for private in (self.agent[0], self.owner[0], self.agent[1], self.owner[1], self.code,
                        self.doc["config"]["relay_url"], "PRIVATE", str(self.home)):
            self.assertNotIn(private, program)
        for private in (self.agent[0], self.owner[0], self.doc["config"]["relay_url"], "PRIVATE"):
            self.assertNotIn(private.encode(), input)
        self.assertNotIn(b"worker.pyz", input)
        self.assertNotIn("worker.pyz", program)
        self.assertLess(len(program.encode()), 128 * 1024)
        self.assertTrue(program.endswith(first_reply.QUERY))
        support = program.removesuffix(first_reply.QUERY)
        scope = {"__name__": "__main__"}
        exec(support, scope)
        # Replace only the transport after loading the fixed helper. No
        # network or installed worker is needed for either verification.
        self.assertIn("complete", scope["post_signed"].__kwdefaults__)
        scope["post_signed"] = self.post
        output = io.BytesIO()
        stream = io.TextIOWrapper(output, encoding="utf-8", write_through=True)
        with (patch.object(pwd, "getpwnam", return_value=self.user),
              patch.object(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(input))),
              patch.object(sys, "stdout", stream), patch.object(sys, "path", sys.path.copy())):
            try:
                exec(first_reply.QUERY, scope)
            except SystemExit as done:
                self.assertEqual(done.code, 0)
            except AssertionError:
                raise
            except Exception:
                # The real command boundary never forwards the target traceback.
                raise Error("account_command_failed", "PRIVATE") from None
        raw = output.getvalue()
        for private in (self.agent[0], self.owner[0], self.doc["config"]["relay_url"], "UNRELATED"):
            self.assertNotIn(private.encode(), raw)
        return raw

    def pair(self, *, owner=None, agent=None, sent=None, answered=None, content=None, reply=None,
             mention_tags=(), reply_tags=(), channel=None, parent=None, target=None, other_channel=None):
        tags = [["h", channel or self.channel], ["p", target or self.agent[1]], *mention_tags]
        mention = profile.signed_event(*(owner or self.owner), 9,
                                       content or "@Luna " + first_reply.request(self.code),
                                       tags, sent or self.now - 2)
        signed = profile.signed_event(*(agent or self.agent), 9, reply or self.code,
                                      [["h", other_channel or channel or self.channel],
                                       ["e", parent or mention["id"], "", "reply"], *reply_tags],
                                      answered or self.now - 1)
        return mention, signed

    def verify(self, *responses, full=False, **changes):
        self.post.reset_mock()
        self.post.side_effect = [page if isinstance(page, (bytes, Exception)) else profile.json_bytes(page)
                                 for page in responses]
        return first_reply.verify(self.manager, {**self.check, **changes}, full_owner=full, progress=self.progress)

    def test_match_a_desktop_mention_and_one_reply_under_the_exact_key(self):
        mention, reply = self.pair(reply_tags=[["p", self.owner[1]]])
        self.assertEqual(self.verify([{"content": "UNRELATED"}, mention], [], [reply]),
                         ("signed_reply", self.now - 1))
        self.wait.assert_called_once_with(5)
        self.progress.assert_any_call("Found the owner's signed mention.", kind="success")
        self.assertEqual([call.args[0] for call in self.progress.call_args_list if call.kwargs.get("kind") == "success"],
                         ["Found the owner's signed mention."])
        self.assertIn("5 seconds", str(self.progress.call_args_list))
        self.manager.deployment.validate.assert_called_with(self.manager.supervisor)
        self.assertEqual(self.post.call_count, 3)
        nonces = set()
        for index, call in enumerate(self.post.call_args_list):
            request, proof = call.args
            secure, host, port, path, body, tags = request
            self.assertEqual((secure, host, port, path), (True, "relay.example.test", 443, "/private/query"))
            self.assertEqual(call.kwargs, {"complete": True})
            self.assertEqual((proof["kind"], proof["pubkey"], proof["tags"]), (27235, self.agent[1], tags))
            self.assertEqual(proof["content"], "")
            nonces.add(dict(tags)["nonce"])
            self.assertEqual(json.loads(body), [{"kinds": [9], "authors": [self.agent[1]],
                                                 "#e": [mention["id"]], "limit": 2}] if index else
                             [{"kinds": [9], "authors": [self.owner[1]], "#p": [self.agent[1]],
                               "since": self.now - 3, "limit": 32}])
        self.assertEqual(len(nonces), 3)
        self.manager.target.assert_not_called()

    def test_original_archive_without_signed_queries_uses_the_operators_fixed_helper(self):
        self.manager.supervisor.payload = None
        stream = io.BytesIO()
        with ZipFile(stream, "w") as archive:
            archive.writestr("buzz_server/__init__.py", b"")
            archive.writestr("buzz_server/profile.py", b"def post(*args): raise AssertionError()")
        atomic(self.store.root.parent / "worker.pyz", stream.getvalue())
        mention, reply = self.pair(content=first_reply.request(self.code))
        self.assertEqual(self.verify([mention], [reply]), ("signed_reply", self.now - 1))
        self.manager.target.assert_not_called()

    def test_a_service_cannot_choose_the_owner_that_signs_its_challenge(self):
        self.manager.target.return_value = {"owner": self.other[1]}
        mention, reply = self.pair(owner=self.other)
        for missing in (None, self.agent[1], "bad"):
            self.assertEqual(self.verify([mention], [reply], owner=missing), ("unverified", None))
        self.manager.target.assert_not_called()
        self.manager.commands.target.assert_not_called()
        self.post.assert_not_called()
        self.store.save({**self.doc, "config": {**self.doc["config"], "owner": self.other[1]}})
        self.assertEqual(self.verify([mention], [reply]), ("owner_mismatch", None))
        self.post.assert_not_called()

    def test_rejects_wrong_owner_recipient_stale_spoofed_or_nested_mention_before_second_query(self):
        for options in ({"owner": self.other}, {"target": self.other[1]}, {"sent": self.now - 4},
                        {"sent": self.now + 1}, {"channel": "wrong"}, {"channel": "00000000-0000-0000-0000-000000000000"},
                        {"content": "old-" + self.code}, {"content": self.code + "-tampered"},
                        {"mention_tags": [["h", str(uuid4())]]}, {"mention_tags": [["p", self.other[1]]]},
                        {"mention_tags": [["e", "cd" * 32, "", "reply"]]}, {"mention_tags": [["auth", "PRIVATE"]]}):
            with self.subTest(reason=next(iter(options))):
                mention, _ = self.pair(**options)
                self.assertEqual(self.verify([mention]), ("unverified", None))
                self.assertEqual(self.post.call_count, 1)
        mention, _ = self.pair()
        self.assertEqual(self.verify([{**mention, "sig": "00" * 64}]), ("unverified", None))
        self.assertEqual(self.post.call_count, 1)

    def test_rejects_cross_thread_and_incorrectly_signed_or_addressed_replies(self):
        for options in ({"agent": self.other}, {"answered": self.now + 1}, {"answered": self.now - 3},
                        {"other_channel": str(uuid4())}, {"parent": "de" * 32},
                        {"reply_tags": [["e", "12" * 32, "", "root"]]},
                        {"reply_tags": [["p", self.other[1]]]}, {"reply_tags": [["delegation", "PRIVATE"]]}):
            with self.subTest(reason=next(iter(options))):
                mention, reply = self.pair(**options)
                self.assertEqual(self.verify([mention], [reply]), ("unverified", None))
        mention, reply = self.pair()
        self.assertEqual(self.verify([mention], [{**reply, "sig": "00" * 64}]), ("unverified", None))
        mention, reply = self.pair(reply="PRIVATE authorization failed")
        self.assertEqual(self.verify([mention], [reply]), ("different_reply", None))
        self.assertNotIn("PRIVATE", str(self.progress.call_args_list))

    def test_full_grant_requires_a_valid_signature_for_the_same_keys(self):
        tag = ["auth", self.owner[1], "",
               identity.schnorr_sign(self.owner[0], profile.owner_digest(self.agent[1], "")).hex()]
        mention, reply = self.pair(reply_tags=[tag])
        self.assertEqual(self.verify([mention], [reply], full=True), ("signed_reply", self.now - 1))
        self.assertEqual(self.verify([mention], [reply]), ("unverified", None))
        for tags in ([], [tag, tag], [[*tag[:3], "00" * 64]], [["delegation", "PRIVATE"]]):
            mention, reply = self.pair(reply_tags=tags)
            self.assertEqual(self.verify([mention], [reply], full=True), ("unverified", None))

    def test_absent_and_ambiguous_pages_do_not_pass(self):
        mention, reply = self.pair()
        self.assertEqual(self.verify([]), ("no_mention", None))
        self.assertEqual(self.verify([mention], [], [], []), ("no_reply", None))
        self.assertEqual(self.post.call_count, 4)
        self.assertEqual(self.verify([mention] * 2), ("ambiguous", None))
        self.assertEqual(self.verify([mention] + [{"content": "UNRELATED"}] * 31), ("ambiguous", None))
        self.assertEqual(self.verify([mention], [reply, reply]), ("ambiguous", None))
        for page in (b"[", b"PRIVATE", b'[{"content":"first","content":"second"}]', OSError("PRIVATE")):
            self.assertEqual(self.verify(page), ("unavailable", None))

    def test_stop_while_waiting_refuses_further_relay_reads(self):
        mention, reply = self.pair()
        self.wait.side_effect = lambda _: self.manager.supervisor.inspect.return_value.update(ActiveState="inactive")
        self.assertEqual(self.verify([mention], [], [reply]), ("unverified", None))
        self.assertEqual(self.post.call_count, 2)

    def test_invalid_target_cannot_authorize_a_network_read_or_confirm_a_reply(self):
        for changes in ({"revision": 4}, {"identity": self.other[1]}, {"relay_sha256": "00" * 32}):
            self.assertEqual(self.verify(**changes), ("unverified", None))
            self.post.assert_not_called()
        self.key.chmod(0o644)
        self.assertEqual(self.verify(), ("unverified", None))
        self.post.assert_not_called()
        self.key.chmod(0o600)
        self.store.save({**self.doc, "desired": "stopped"})
        self.assertEqual(self.verify(), ("unverified", None))
        self.post.assert_not_called()
        for raw in (b"PRIVATE", b"x" * 65537, b'{"verified":true}', b'{"content":"a","content":"b"}',
                    b'"signed_reply"', Error("target", "PRIVATE")):
            self.manager.commands.target.side_effect = [raw]
            self.assertEqual(self.verify(), ("unverified", None))
        self.assertNotIn("PRIVATE", str(self.progress.call_args_list))
