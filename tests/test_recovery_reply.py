"""Recovery depends on a new signed thread, never a target's success flag."""
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock

from buzz_server import identity, profile, recovery_reply
from buzz_server.errors import Error
from buzz_server.storage import atomic


CODE = "ab23" * 6
CHANNEL = ["h", "fixture"]


class RecoveryReplyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.owner, cls.agent, cls.other = identity.generate(), identity.generate(), identity.generate()
        cls.since = int(time.time()) - 30
        cls.config = {"owner": cls.owner[1], "relay_url": "wss://relay.example.test",
                      "prompt_file": "/private/operator/prompt"}

    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "pair.json"
        self.lifecycle = Mock()
        self.lifecycle.binding.document.return_value = {"id": "trial"}
        self.lifecycle.supervisor.payload = Path("/var/lib/buzz-server/test/worker-0")
        self.mention = self.sign(self.owner, "Synthetic challenge ☕ " + CODE + ".", [CHANNEL, ["p", self.agent[1]]])
        self.reply = self.sign(self.agent, CODE, [CHANNEL, self.parent(self.mention)])
        self.raw = profile.json_bytes([self.mention, self.reply])
        atomic(self.path, self.raw)

    def sign(self, author, content, tags, *, offset=0, kind=9):
        return profile.signed_event(*author, kind, content, tags, self.since + offset)

    def parent(self, mention):
        return ["e", mention["id"], "", "reply"]

    def read(self, *, online=False, challenge=CODE, since=None):
        return recovery_reply.verify(self.lifecycle, self.config, self.agent[1], challenge,
                                     self.since if since is None else since, None if online else self.path)

    def refused(self, **kwargs):
        with self.assertRaises(Error) as caught:
            self.read(**kwargs)
        self.assertEqual(caught.exception.code, "recovery_reply")
        for private in (CODE, self.config["relay_url"], "SYNTHETIC", str(self.path)):
            self.assertNotIn(private, str(caught.exception))

    def test_offline_pair_returns_only_reply_id_without_account_or_relay_access(self):
        self.assertEqual(self.read(), self.reply["id"])
        self.refused(challenge="1" * 24)
        self.refused(since=self.since + 1)
        self.refused(challenge=".*")
        self.refused(since=True)
        self.assertEqual(self.lifecycle.mock_calls, [])

    def test_validate_both_ids_and_signatures(self):
        for index in (0, 1):
            for field, value in (("id", "0" * 64), ("sig", "0" * 128), ("content", "edited " + CODE)):
                with self.subTest(event=index, field=field):
                    pair = [self.mention.copy(), self.reply.copy()]
                    pair[index][field] = value
                    atomic(self.path, profile.json_bytes(pair))
                    self.refused()

    def test_even_valid_signatures_need_exact_owner_mention_and_challenge(self):
        target = ["p", self.agent[1]]
        for name, author, text, tags in (
            ("different owner", self.other, CODE, [CHANNEL, target]),
            ("substring", self.owner, CODE + "f", [CHANNEL, target]),
            ("unmentioned", self.owner, CODE, [CHANNEL]),
            ("other agent", self.owner, CODE, [CHANNEL, ["p", self.other[1]]]),
            ("different tag", self.owner, CODE, [CHANNEL, target + ["extra"]]),
            ("ambiguous", self.owner, CODE, [CHANNEL, CHANNEL, target]),
            ("bad tag", self.owner, CODE, [CHANNEL, target, ["x", 2]]),
        ):
            with self.subTest(case=name):
                mention = self.sign(author, text, tags)
                reply = self.sign(self.agent, CODE, [CHANNEL, self.parent(mention)])
                atomic(self.path, profile.json_bytes([mention, reply]))
                self.refused()

    def test_signed_reply_must_be_fresh_nonempty_and_in_the_original_thread(self):
        mention = self.sign(self.owner, CODE, self.mention["tags"], offset=2)
        parent = self.parent(mention)
        correct = [CHANNEL, parent]
        for name, author, content, tags, offset, kind in (
            ("other signer", self.other, "ok", correct, 2, 9),
            ("other kind", self.agent, "ok", correct, 2, 1),
            ("before mention", self.agent, "ok", correct, 1, 9),
            ("future", self.agent, "ok", correct, 3600, 9),
            ("empty", self.agent, "\n\t", correct, 2, 9),
            ("authorization failure", self.agent, "Sign in to continue.", correct, 2, 9),
            ("channel", self.agent, "ok", [["h", "another"], parent], 2, 9),
            ("two channels", self.agent, "ok", correct + [CHANNEL], 2, 9),
            ("no parent", self.agent, "ok", [CHANNEL], 2, 9),
            ("wrong parent", self.agent, "ok", self.reply["tags"], 2, 9),
            ("two parents", self.agent, "ok", correct + [parent], 2, 9),
            ("root marker", self.agent, "ok", [CHANNEL, parent[:3] + ["root"]], 2, 9),
        ):
            with self.subTest(case=name):
                reply = self.sign(author, CODE if content == "ok" else content, tags, offset=offset, kind=kind)
                atomic(self.path, profile.json_bytes([mention, reply]))
                self.refused()

    def test_only_a_bounded_private_unambiguous_pair_is_read(self):
        self.path.chmod(0o644)
        self.refused()
        saved = self.path.with_suffix(".private")
        self.path.rename(saved)
        saved.chmod(0o600)
        self.path.symlink_to(saved)
        self.refused()
        self.path.unlink()
        self.path.hardlink_to(saved)
        self.refused()
        for damaged in (b"[]", b"[{},null]", b"\xff", self.raw + b" " * (256 * 1024),
                        self.raw.replace(b'{"id":', b'{"id":"other","id":', 1),
                        profile.json_bytes([self.reply, self.mention])):
            atomic(self.path, damaged)
            self.refused()
        self.assertEqual(self.lifecycle.mock_calls, [])

    def test_query_uses_bound_deployment_stdin_and_rechecks_untrusted_response(self):
        lifecycle = self.lifecycle
        target = lifecycle.commands.target
        target.return_value = self.raw
        self.assertEqual(self.read(online=True), self.reply["id"])
        lifecycle.deployment.validate.assert_called_once_with(lifecycle.supervisor)
        program, = target.call_args.args
        request = target.call_args.kwargs["input"]
        for value in (self.config["relay_url"], str(lifecycle.supervisor.payload), CODE, self.agent[1], self.owner[1]):
            self.assertNotIn(value, program)
            self.assertIn(value.encode(), request)
        self.assertNotIn(self.agent[0].encode(), request)
        self.assertNotIn(self.config["prompt_file"].encode(), request)
        target.return_value = self.raw.replace(CODE.encode(), b"edited")
        self.refused(online=True)
        target.return_value = self.raw + b" " * 65536
        self.refused(online=True)
        target.side_effect = Error("account_command_failed", "SYNTHETIC")
        self.refused(online=True)

    def test_no_query_for_bad_transport_or_untrusted_deployment(self):
        self.config = {**self.config, "relay_url": "ws://relay.example.test"}
        self.refused(online=True)
        self.config["relay_url"] = "wss://relay.example.test"
        self.lifecycle.deployment.validate.side_effect = Error("unit_conflict", "SYNTHETIC")
        self.refused(online=True)
        self.lifecycle.commands.target.assert_not_called()
