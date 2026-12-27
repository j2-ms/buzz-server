"""Test the worker's restricted reply surface without a network or a shell."""
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from buzz_server import identity, profile, reply_tool
from buzz_server.storage import Store, atomic


class ThreadReplyTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(root / "state")
        self.binary = root / "payload/buzz"
        self.agent = identity.generate()
        self.owner = identity.generate()
        self.channel = str(uuid4())
        self.key = self.store.directory("bot") / "identity.key"
        atomic(self.key, self.agent[0].encode())
        self.config = {"owner": self.owner[1], "relay_url": "wss://relay.example.test",
                       "harness": {"kind": "codex", "command": "/usr/local/bin/codex-acp"},
                       "provider": {"kind": "codex-managed"}, "prompt_file": "/private/prompt",
                       "profile": {"name": "Fixture", "about": "", "avatar": ""}}
        self.doc = {"version": 1, "revision": 1, "id": "bot", "identity": self.agent[1],
                    "config": self.config, "desired": "running"}
        self.store.save(self.doc)
        self.event = self.message(self.owner)
        self.post = self.enterContext(patch.object(profile, "post", return_value=[self.event]))
        self.run_cli = self.enterContext(patch.object(reply_tool, "run"))

    def message(self, author, extra=None):
        return profile.signed_event(*author, 9, "Synthetic message", [["h", self.channel], *(extra or [])], 1742000000)

    def send(self, **changes):
        reply_tool.send(self.store, "bot", self.binary, {"parent": self.event["id"], "content": "Synthetic", **changes})

    def test_only_full_grants_reach_the_reply_cli(self):
        for scope in ("", "kind=0"):
            sig = identity.schnorr_sign(self.owner[0], profile.owner_digest(self.agent[1], scope)).hex()
            tag = ["auth", self.owner[1], scope, sig]
            self.store.save({**self.doc, "owner_auth": tag})
            self.send()
            args, options = self.run_cli.call_args
            self.assertNotIn(sig, str(args))
            if scope == "":
                self.assertEqual(json.loads(options["env"]["BUZZ_AUTH_TAG"]), tag)
            else:
                self.assertNotIn("BUZZ_AUTH_TAG", options["env"])

    def test_fixed_command_and_private_input(self):
        data = "--relay wss://other.example.test\n$(echo test)"
        self.send(content=data)
        self.run_cli.assert_called_once()
        args, options = self.run_cli.call_args
        self.assertEqual(args[0], [str(self.binary), "--relay", self.config["relay_url"], "messages", "send",
                                    "--channel", self.channel, "--reply-to", self.event["id"], "--content", "-"])
        self.assertEqual(options["input"], data.encode())
        self.assertNotIn(self.agent[0], str(args))
        self.assertNotIn("shell", options)

    def test_invalid_input_stopped_state_and_identity_mismatch_have_no_side_effects(self):
        for bad in ({"channel": self.channel}, {"parent": "not an id"}, {"content": " "},
                    {"content": "a" * 16385}, {"relay": "wss://other.example.test"}):
            with self.assertRaises(ValueError):
                self.send(**bad)
        self.store.save({**self.doc, "desired": "stopped"})
        with self.assertRaises(ValueError):
            self.send()
        self.store.save(self.doc)
        atomic(self.key, self.owner[0].encode())
        with self.assertRaises(ValueError):
            self.send()
        self.post.assert_not_called()
        self.run_cli.assert_not_called()

    def test_parent_must_be_signed_unique_and_from_an_admitted_author(self):
        other = identity.generate()
        for event in ({**self.event, "sig": "00" * 64}, {**self.event, "content": "changed"},
                      self.message(self.owner, [["h", str(uuid4())]]), self.message(self.agent), self.message(other)):
            self.post.return_value = [event]
            with self.assertRaises(ValueError):
                self.send(parent=event["id"])
        self.run_cli.assert_not_called()
        self.config["sender_policy"] = {"mode": "allowlist", "allowlist": [other[1]]}
        self.store.save(self.doc)
        channel = profile.signed_event(*self.owner, 39000, "", [["d", self.channel], ["t", "stream"]], 1742000000)
        self.post.side_effect = [self.post.return_value, [channel]]
        self.send(parent=self.post.return_value[0]["id"])
        self.run_cli.assert_called_once()

    def test_direct_or_unresolved_channels_never_expand_sender_access(self):
        other = identity.generate()
        message = self.message(other)
        for mode in ("anyone", "allowlist", "selected"):
            self.config["sender_policy"] = {"mode": mode, "allowlist": [] if mode == "anyone" else [other[1]]}
            self.store.save(self.doc)
            for extra in (None, [["hidden"]], [["t", "dm"], ["t", "stream"]], [["t", "unknown"]]):
                tags = [["d", self.channel], *(extra or [])]
                channel = [profile.signed_event(*self.owner, 39000, "", tags, 1742000000)] if extra else []
                self.post.side_effect = [[message], channel, []]
                with self.assertRaises(ValueError):
                    self.send(parent=message["id"])
        self.run_cli.assert_not_called()

    def test_selected_reply_parent_excludes_unlisted_verified_peer(self):
        peer = identity.generate()
        event = self.message(peer)
        signature = identity.schnorr_sign(self.owner[0], profile.owner_digest(peer[1], "")).hex()
        tag = ["auth", self.owner[1], "", signature]
        metadata = profile.signed_event(*peer, 0, '{"is_agent":true}', [tag], 1742000001)
        for channel_type in ("stream", "dm"):
            tags = [["d", self.channel], ["t", channel_type]]
            channel = profile.signed_event(*self.owner, 39000, "", tags, 1742000000)
            for keys in ([], ["ef" * 32], [peer[1]]):
                self.config["sender_policy"] = {"mode": "selected", "allowlist": keys}
                self.store.save(self.doc)
                self.post.side_effect = [[event], [channel], [metadata]]
                self.post.reset_mock()
                if peer[1] in keys:
                    self.send(parent=event["id"])
                    self.run_cli.assert_called_once()
                    self.run_cli.reset_mock()
                else:
                    with self.assertRaises(ValueError):
                        self.send(parent=event["id"])
                    self.post.assert_called_once()
                    self.run_cli.assert_not_called()

    def test_full_grant_peer_requires_the_configured_owner(self):
        from buzz_server.errors import Error
        peer = identity.generate()
        event = self.message(peer)
        for signer in (identity.generate(), self.owner):
            with self.subTest(same_owner=signer == self.owner):
                signature = identity.schnorr_sign(signer[0], profile.owner_digest(peer[1], "")).hex()
                tag = ["auth", signer[1], "", signature]
                metadata = profile.signed_event(*peer, 0, '{"is_agent":true}', [tag], 1742000001)
                self.post.side_effect = [[event], [metadata]]
                if signer == self.owner:
                    self.send(parent=event["id"])
                    self.run_cli.assert_called_once()
                else:
                    with self.assertRaises(Error) as failure:
                        self.send(parent=event["id"])
                    self.assertEqual(failure.exception.code, "invalid_attestation")
                    self.run_cli.assert_not_called()

    def test_same_owner_grant_must_still_be_current(self):
        from buzz_server.errors import Error
        other = identity.generate()
        event = self.message(other)
        for conditions in ("kind=0", "kind=0&created_at<1742000002"):
            signature = identity.schnorr_sign(self.owner[0], profile.owner_digest(other[1], conditions)).hex()
            tag = ["auth", self.owner[1], conditions, signature]
            metadata = profile.signed_event(*other, 0, '{"is_agent":true}', [tag], 1742000001)
            self.post.side_effect = [[event], [metadata]]
            if conditions == "kind=0":
                self.send(parent=event["id"])
                self.run_cli.assert_called_once()
                self.run_cli.reset_mock()
            else:
                with self.assertRaises(Error):
                    self.send(parent=event["id"])
                self.run_cli.assert_not_called()

    def test_signed_same_owner_agent_and_revoked_state(self):
        other = identity.generate()
        event = self.message(other)
        conditions = "kind=0&created_at<4294967295"
        signature = identity.schnorr_sign(self.owner[0], profile.owner_digest(other[1], conditions)).hex()
        tag = ["auth", self.owner[1], conditions, signature]
        metadata = profile.signed_event(*other, 0, '{"is_agent":true}', [tag], 1742000001)
        self.config["sender_policy"] = {"mode": "anyone", "allowlist": []}
        self.store.save(self.doc)
        self.post.side_effect = [[event], [], [metadata]]
        self.send(parent=event["id"])
        self.run_cli.assert_called_once()
        self.run_cli.reset_mock()

        def stop_during_query(*args):
            self.store.save({**self.doc, "desired": "stopped"})
            return [self.event]

        self.post.side_effect = stop_during_query
        with self.assertRaises(ValueError):
            self.send()
        self.run_cli.assert_not_called()

    def test_protocol_never_exposes_credentials_or_provides_other_actions(self):
        messages = [("initialize", {}), ("tools/list", {}), ("tools/call", {"name": "shell"}),
                    ("tools/call", {"name": "reply", "arguments": {"content": "SYNTHETIC-PRIVATE"}})]
        data = "".join(json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params}) + "\n"
                       for i, (method, params) in enumerate(messages))
        with (patch("sys.stdin", io.TextIOWrapper(io.BytesIO(data.encode()))),
              patch("sys.stdout", io.StringIO()) as out):
            self.assertEqual(reply_tool.serve(self.store, "bot", self.binary), 0)
        replies = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual(replies[1]["result"]["tools"], [reply_tool.TOOL])
        self.assertIn("error", replies[2])
        self.assertTrue(replies[3]["result"]["isError"])
        self.assertNotIn("SYNTHETIC-PRIVATE", out.getvalue())
        self.assertNotIn(self.agent[0], out.getvalue())
        self.run_cli.assert_not_called()
