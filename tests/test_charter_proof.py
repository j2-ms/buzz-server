"""Signed behavior evidence must bind the approved owner, agent, thread and challenge."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from buzz_server import charter_proof, identity, profile
from buzz_server.errors import Error
from buzz_server.storage import atomic, write_json


class CharterProofTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.owner, cls.agent = identity.generate(), identity.generate()
        cls.code = "fa" * 12
        cls.answer = "V2-Writer-Local"
        cls.now = 1780000000

    def setUp(self):
        self.events = Path(self.enterContext(tempfile.TemporaryDirectory())) / "signed.json"
        self.enterContext(patch("time.time", return_value=self.now))
        self.enterContext(patch("buzz_server.profile.post", side_effect=AssertionError("unexpected network")))
        self.inputs = dict(identity=self.agent[1], owner=self.owner[1], challenge=self.code,
                           since=self.now - 3, expected=self.answer, events=self.events)

    def pair(self, *, text=None, answer=None, at=None, replied=None, to=None, channel="room", parent=None):
        request = profile.signed_event(*self.owner, 9, text or charter_proof.mention(self.code),
                                       [["h", "room"], ["p", to or self.agent[1]]], at or self.now - 2)
        reply = profile.signed_event(*self.agent, 9, answer or f"{self.answer} {self.code}",
                                     [["h", channel], ["e", parent or request["id"], "", "reply"]],
                                     replied or self.now - 1)
        return [request, reply]

    def refused(self, *, reason="charter_proof", **changes):
        with self.assertRaises(Error) as exc:
            charter_proof.verify(**{**self.inputs, **changes})
        self.assertEqual(exc.exception.code, reason)
        for private in (self.code, self.answer, "PRIVATE", str(self.events)):
            self.assertNotIn(private, str(exc.exception))

    def test_only_id_retained_and_replay_across_changes_refused(self):
        request, reply = self.pair()
        write_json(self.events, [request, reply])
        self.assertEqual(charter_proof.verify(**self.inputs), reply["id"])
        self.refused(expected="V1-Writer-Local", reason="charter_mismatch")
        for changes in ({"owner": "12" * 32}, {"identity": "be" * 32}, {"since": self.now}, {"challenge": "ab" * 12}):
            self.refused(**changes)

    def test_valid_signatures_are_insufficient(self):
        for answer in (self.code, f"V2-Writer {self.code}", f"{self.answer} {self.code} PRIVATE"):
            write_json(self.events, self.pair(answer=answer))
            self.refused(reason="charter_mismatch")
        for case in ({"text": f"Tell me {self.answer} {self.code}"},
                     {"text": f"@Alice Charter check {self.code}"},
                     {"at": self.now - 4}, {"replied": self.now + 1}, {"replied": self.now - 3},
                     {"channel": "other"}, {"to": self.owner[1]}, {"parent": "ab" * 32}):
            with self.subTest(field=next(iter(case))):
                write_json(self.events, self.pair(**case))
                self.refused()

    def test_invalid_signature_and_untrusted_file(self):
        request, reply = self.pair()
        for pair in ([request, {**reply, "sig": "00" * 64}], [{**request, "id": "00" * 32}, reply],
                     [reply, request], [request, reply, reply]):
            write_json(self.events, pair)
            self.refused()
        for data in (b"\xff", b'[{"id":1,"id":"PRIVATE"},{}]', b"x" * (256 * 1024 + 1)):
            atomic(self.events, data)
            self.refused()
        write_json(self.events, [request, reply])
        self.events.chmod(0o644)
        self.refused()
        self.events.chmod(0o600)
        other = self.events.with_name("linked.json")
        other.symlink_to(self.events)
        self.refused(events=other)
        other.unlink()
        other.hardlink_to(self.events)
        self.refused()

    @patch("buzz_server.charter_deployment.query_manager")
    def test_explicit_readback_uses_only_bound_target_and_verifies_untrusted_pair(self, resolve):
        store = object()
        request, reply = self.pair()
        manager = resolve.return_value
        manager.binding.document.return_value = {"id": "trial"}
        manager.supervisor.payload = Path("/var/lib/buzz-server/test/worker-1")
        target = manager.commands.target
        target.return_value = profile.json_bytes([request, reply])
        inputs = {**self.inputs, "events": None, "store": store, "ident": "trial", "interactive": True}
        self.assertEqual(charter_proof.verify(**inputs), reply["id"])
        resolve.assert_called_once_with(store, "trial", self.agent[1], interactive=True)
        manager.commands.authenticate.assert_called_once()
        manager.deployment.validate.assert_called_once_with(manager.supervisor)
        program, = target.call_args.args
        sent = target.call_args.kwargs["input"]
        for value in (self.code, self.agent[1], self.owner[1]):
            self.assertNotIn(value, program)
            self.assertIn(value.encode(), sent)
        for private in (self.answer, self.agent[0], self.owner[0]):
            self.assertNotIn(private, program)
            self.assertNotIn(private.encode(), sent)
        target.return_value = profile.json_bytes(self.pair(answer="PRIVATE"))
        self.refused(reason="charter_mismatch", **inputs)
        for raw in (b'{"verified":true}', b"x" * 65537, profile.json_bytes([request, {**reply, "sig": "00" * 64}])):
            target.return_value = raw
            self.refused(**inputs)
        manager.deployment.validate.side_effect = Error("unit_conflict", "PRIVATE")
        target.reset_mock()
        self.refused(**inputs)
        target.assert_not_called()
