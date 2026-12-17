"""Restricted SSH requests for two editors of a single synthetic binding."""
import io
import json
import os
import unittest
from unittest.mock import patch

import test_account_cli


class DesktopTests(unittest.TestCase):
    def setUp(self):
        self.cli = test_account_cli.DedicatedCliTests()
        self.addCleanup(self.cli.doCleanups)
        self.cli.setUp()
        self.enterContext(patch.dict(os.environ, SSH_ORIGINAL_COMMAND="buzz-server-desktop-v1"))
        self.agent = self.cli.create()
        self.ref = {key: self.agent[key] for key in ("id", "revision", "identity")}

    def request(self, action, *, expected=None, **fields):
        payload = json.dumps({"action": action, "protocol": 1, **self.ref, **fields}).encode()
        with patch("sys.stdin", io.TextIOWrapper(io.BytesIO(payload))):
            result = self.cli.call("desktop", "--grant", "assistant=fixture", success=expected is None)
        if expected is not None:
            self.assertEqual(result["code"], expected)
        return result

    def test_full_ownership_checks_consent_scope_and_revision(self):
        from buzz_server.identity import public, schnorr_sign
        from buzz_server.profile import owner_digest
        from buzz_server.storage import read_json, write_json
        key = "02" * 32
        write_json(self.cli.config, {**read_json(self.cli.config), "owner": public(key)})
        request = self.request("owner-request", full=True)
        self.assertEqual(request, {"identity": self.ref["identity"], "owner": public(key), "conditions": ""})
        for bad in [False, 1, None, "true"]:
            self.request("owner-request", full=bad, expected="desktop_request")
        self.request("owner-request", full=True, expires=4294967295, expected="desktop_request")
        self.request("owner-clear", full=True, expected="desktop_request")
        tag = ["auth", public(key), "", schnorr_sign(key, owner_digest(self.ref["identity"], "")).hex()]
        self.request("owner-enroll", tag=tag, expected="owner_scope")
        self.request("owner-enroll", tag=tag[:3] + ["00" * 64], full=True, expected="invalid_attestation")
        installed = self.request("owner-enroll", full=True, tag=tag)
        self.request("owner-enroll", full=True, tag=tag, expected="desktop_stale")
        self.ref["revision"] = installed["revision"]
        self.assertEqual(self.request("start")["configuration"]["owner_grant"]["scope"], "full")
        self.request("owner-request", full=True, expected="stop_required")
        self.request("stop")
        self.request("owner-clear")
        self.assertNotIn("owner_grant", self.cli.call("status", "assistant")["configuration"])

    def test_owner_request_lifetime(self):
        self.assertEqual(self.request("owner-request")["conditions"], "kind=0")
        self.assertEqual(self.request("owner-request", expires=4294967295)["conditions"],
                         "kind=0&created_at<4294967295")
        for bad in [True, None, "4294967295", 12.5]:
            self.request("owner-request", expires=bad, expected="desktop_request")
        for bad in [1, 4294967296]:
            self.request("owner-request", expires=bad, expected="invalid_attestation")
        self.request("owner-clear", expires=4294967295, expected="desktop_request")

    def test_profile_only_edit_preserves_policy_and_rejects_stale_and_private_fields(self):
        configured = self.request("profile-show")
        self.assertEqual(set(configured), {"profile", *self.ref})
        profile = configured["profile"]
        self.assertEqual(set(profile), {"name", "about", "avatar"})
        self.cli.run.reset_mock()
        self.request("profile-set", profile=profile, prompt_file="/untrusted", expected="desktop_request")
        self.request("profile-set", profile={**profile, "prompt": "rejected"}, expected="invalid_config")
        self.cli.run.assert_not_called()
        changed = self.request("profile-set", profile={**profile, "name": "New display name"})
        self.assertEqual(changed["identity"], self.agent["identity"])
        self.assertEqual(changed["desired"], "stopped")
        self.assertEqual(changed["configuration"]["sender_policy"], self.agent["configuration"]["sender_policy"])
        self.cli.run.reset_mock()
        self.request("profile-set", profile=profile, expected="desktop_stale")
        self.cli.run.assert_not_called()
        self.assertEqual(self.cli.call("profile", "show", "assistant")["profile"]["name"], "New display name")

    def test_interrupted_deployment_is_reported_as_unavailable(self):
        from buzz_server.errors import Error
        with patch("buzz_server.account_lifecycle.Lifecycle.view",
                   side_effect=Error("deployment_incomplete", "retry")):
            self.ref = {}
            self.assertEqual(self.request("list"),
                             {"agents": [], "unavailable": {"assistant": "deployment_incomplete"}})

    def test_prompt_rollback_is_bound_to_both_snapshot_revisions(self):
        def revisions(report):
            return {key: report["deployment"][key] for key in ("prompt_revision", "previous_prompt_revision")}

        first_view = revisions(self.agent)
        prompt = "SYNTHETIC-PRIVATE-PROMPT"
        self.request("prompt-activate", **first_view, prompt="\ud800", expected="desktop_request")
        self.request("prompt-activate", **first_view, prompt=prompt, file="/untrusted", expected="desktop_request")
        self.request("prompt-activate", **first_view, prompt=prompt, expected="worker_upgrade_required")
        packages, staging = self.cli.upgrade_fixture()
        with packages, staging:
            self.request("worker-upgrade")
        a = self.request("prompt-activate", **first_view, prompt=prompt)
        b = self.request("prompt-activate", **revisions(a), prompt=prompt + "-NEXT")
        self.assertIn(prompt.encode(), self.cli.deployment_files.values())
        self.cli.run.reset_mock()
        self.request("prompt-clear", **first_view, expected="desktop_stale")
        self.request("prompt-rollback", **{**revisions(b), "previous_prompt_revision": None},
                     expected="desktop_stale")
        self.cli.run.assert_not_called()
        restored = self.request("prompt-rollback", **revisions(b))
        self.assertEqual(revisions(restored)["prompt_revision"], revisions(a)["prompt_revision"])
        self.request("prompt-activate", **revisions(a), prompt=prompt, expected="desktop_stale")
        cleared = self.request("prompt-clear", **revisions(restored))
        self.assertIsNone(revisions(cleared)["prompt_revision"])
        self.assertEqual(cleared["desired"], "stopped")
        self.assertEqual(cleared["identity"], self.agent["identity"])
