"""Recovery never publishes a transient, unprotected unit."""
import argparse
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from buzz_server import iron_route, recovery_deployment as recovery
from buzz_server.account_commands import Commands
from buzz_server.account_lifecycle import Lifecycle, manifest_path
from buzz_server.errors import Error
from buzz_server.storage import read_json, write_json
import test_account_cli
from test_iron import ROUTE


PROMPT = "Synthetic snapshot • exact bytes\n"


class RecoveryRouteTests(unittest.TestCase):
    def test_only_fresh_destination_route_is_accepted(self):
        parser = argparse.ArgumentParser()
        recovery.add_route_options(parser)
        options = ["--proxy", ROUTE["proxy"], "--destination", ROUTE["destination"],
                   "--ca", ROUTE["ca"], "--egress-restricted", "--iron-authorized"]
        self.assertIsNone(recovery.route(parser.parse_args([]), False))
        for supplied in ([], options[:-1], options[:-2] + options[-1:], options[2:]):
            with self.subTest(supplied=supplied), self.assertRaises(Error):
                recovery.route(parser.parse_args(supplied), True)
        with self.assertRaises(Error):
            recovery.route(parser.parse_args(options), False)
        with (patch.object(iron_route, "require_runtime"), patch.object(iron_route, "trust",
                return_value=(None, ROUTE["sha256"])) as trust):
            self.assertEqual(recovery.route(parser.parse_args(options), True), ROUTE)
            trust.assert_called_once_with(ROUTE["ca"])

    def test_route_completion_requires_same_invocation_and_revision(self):
        doc = {"id": "test", "harness": "pi", "revision": 1, "iron": ROUTE}
        state = {"ActiveState": "active", "MainPID": "31", "Type": "notify", "InvocationID": "ab" * 16}
        recovery.check_route(doc, True)
        with self.assertRaises(Error):
            recovery.check_route(doc, False)
        with self.assertRaises(Error):
            recovery.check_route({}, True)
        with self.assertRaises(Error):
            recovery.check_route(doc, True, state)
        doc["iron_observation"] = {"observed_at": 1, "revision": 1, "invocation": state["InvocationID"]}
        recovery.check_route(doc, True, state)
        for other, manager in ((doc, {**state, "InvocationID": "dd" * 16}), (doc, {**state, "ActiveState": "inactive"}),
                               ({**doc, "revision": 2}, state), ({**doc, "iron_pending": ROUTE}, state)):
            with self.assertRaises(Error):
                recovery.check_route(other, True, manager)


class DestinationTests(unittest.TestCase):
    def setUp(self):
        self.host = host = test_account_cli.DedicatedCliTests()
        self.addCleanup(host.doCleanups)
        host.setUp()
        packages, staging = host.upgrade_fixture()
        self.enterContext(packages)
        self.fetch = self.enterContext(staging)
        self.binding = host.bindings.reserve("assistant", "fixture")
        self.manifest = manifest_path(host.bindings, "assistant")
        self.doc = {"version": 1, "id": "assistant", "phase": "creating", "desired": "stopped", "revision": 1,
                    "identity": "cd" * 32, "harness": "pi", "recovery": "ef" * 16, "iron": ROUTE}
        self.config = {**read_json(host.config), "harness": {"kind": "pi", "command": "/usr/local/bin/pi-acp"},
                       "provider": {"kind": "pi-managed"}}
        self.prepare_lifecycle()

    def prepare_lifecycle(self):
        self.manager = Lifecycle(self.host.store, self.binding, doc=self.doc)
        self.manager.save(self.doc)
        # Initialize the shared synthetic system manager without any effects.
        self.manager.supervisor.root_file(self.manager.commands.unit_path, exact=False, missing=True)

    def restore(self, prompt=PROMPT, approved=True, approved_prompt=None):
        recovery.install(self.manager, self.doc, self.config, prompt, approved=approved,
                         structured=True, approved_prompt=approved_prompt)

    def retry(self):
        self.host.model.fail = None
        self.doc = read_json(self.manifest)
        self.manager = Lifecycle(self.host.store, self.binding, doc=self.doc)

    def test_first_and_only_unit_has_approved_prompt_and_required_iron(self):
        self.restore()
        model = self.host.model
        self.assertEqual(model.effects.count("publish"), 1)
        self.assertFalse({"start", "enable", "replace"} & set(model.effects))
        self.assertFalse(model.active or model.enabled)
        self.assertIn(b"worker-0/worker.pyz", model.loaded_definition)
        self.assertIn(b"LoadCredential=prompt:", model.loaded_definition)
        self.assertIn(iron_route.encode(ROUTE).encode(), model.loaded_definition)
        self.assertEqual(self.host.deployment_files[self.manager.supervisor.credential], PROMPT.encode())
        self.assertEqual(self.manager.deployment.record["previous"], {"worker": None, "prompt": None})
        self.assertEqual([op for op, _ in self.host.requests], ["apply"])
        self.assertEqual(self.host.requests[0][1]["identity"], self.doc["identity"])
        self.assertEqual(self.host.requests[0][1]["revision"], 1)
        self.assertEqual(read_json(self.manifest)["phase"], "ready")
        self.assertFalse(self.host.installs)
        recovery.check_prompt(self.manager, PROMPT.encode(), True)
        with self.assertRaises(Error) as wrong:
            recovery.check_prompt(self.manager, PROMPT.rstrip(), True)
        self.assertNotIn("Synthetic snapshot", str(wrong.exception))
        with self.assertRaises(Error):
            recovery.check_prompt(self.manager, PROMPT, False)

    def test_local_fallback_and_approved_snapshot_are_distinct(self):
        fallback = "Synthetic fallback\n"
        with self.assertRaises(Error):
            self.restore(fallback, approved=False, approved_prompt=PROMPT)
        self.restore(fallback, approved_prompt=PROMPT.encode())
        self.assertEqual(self.host.requests[0][1]["prompt"], fallback)
        self.assertEqual(self.host.deployment_files[self.manager.supervisor.credential], PROMPT.encode())
        recovery.check_prompt(self.manager, PROMPT, True)

    def test_local_prompt_source_stays_local_without_iron(self):
        del self.doc["iron"]
        self.prepare_lifecycle()
        recovery.check_prompt(self.manager, PROMPT, False)
        self.restore(approved=False)
        unit = self.host.model.loaded_definition
        self.assertIn(b"worker-0/worker.pyz", unit)
        self.assertNotIn(b"LoadCredential=", unit)
        self.assertNotIn(b"iron-", unit)
        recovery.check_prompt(self.manager, PROMPT, False)
        with self.assertRaises(Error):
            recovery.check_prompt(self.manager, PROMPT, True)

    def test_interruption_reconciles_published_service_without_replaying_apply(self):
        self.host.model.fail = "reload"
        with self.assertRaises(Error):
            self.restore()
        self.assertEqual(read_json(self.manifest)["phase"], "creating")
        self.retry()
        with self.assertRaises(Error):
            self.restore(prompt=PROMPT + "changed")
        with self.assertRaises(Error):
            self.restore(approved=False)
        with patch("buzz_server.account_deployment.__version__", "9.1.0"), self.assertRaises(Error):
            self.restore()
        self.restore()
        self.fetch.assert_called_once()
        self.assertEqual([op for op, _ in self.host.requests], ["apply"])
        self.assertEqual(self.host.model.effects.count("publish"), 1)
        self.assertEqual(read_json(self.manifest)["phase"], "ready")

    def test_lost_configuration_ack_checks_actual_definition_before_publication(self):
        original = self.manager.apply

        def lose_ack(*args):
            original(*args)
            raise Error("interrupted", "No acknowledgement")

        with patch.object(self.manager, "apply", side_effect=lose_ack), self.assertRaises(Error):
            self.restore()
        self.assertFalse(self.host.model.loaded)
        self.retry()
        with patch("buzz_server.recovery_data.inspect", return_value=True) as verify:
            self.restore()
        self.assertEqual(verify.call_args.args[1], "reconcile")
        self.assertEqual([op for op, _ in self.host.requests], ["apply"])
        self.assertFalse(self.host.model.active)

    def test_interrupted_prompt_staging_is_repeatable_only_for_same_attempt(self):
        original = self.host.stage_deployment

        def interrupted(slot, files, *, prompt=False):
            if prompt:
                raise Error("interrupted", "Synthetic interruption")
            original(slot, files)

        with patch.object(Commands, "stage_deployment", side_effect=interrupted), self.assertRaises(Error):
            self.restore()
        self.assertFalse(self.host.model.files)
        self.assertFalse(self.host.requests)
        self.retry()
        self.doc["recovery"] = "aa" * 16
        with self.assertRaises(Error):
            self.restore()
        self.fetch.assert_called_once()
        self.retry()
        self.restore()
        self.assertIn(iron_route.encode(ROUTE).encode(), self.host.model.loaded_definition)

    def test_live_unit_is_never_replaced_or_reconfigured_on_retry(self):
        self.host.model.fail = "reload"
        with self.assertRaises(Error):
            self.restore()
        self.retry()
        self.host.model.reload()
        self.host.model.active = True
        effects = self.host.model.effects[:]
        with self.assertRaises(Error):
            self.restore()
        self.fetch.assert_called_once()
        self.assertEqual([op for op, _ in self.host.requests], ["apply"])
        self.assertEqual(self.host.model.effects, effects)

    def test_collision_and_invalid_authority_refuse_before_work(self):
        with tempfile.TemporaryDirectory() as old:
            with patch.object(Commands, "deployment_root", Path(old)), self.assertRaises(Error):
                self.restore()
        self.host.model.files[self.manager.commands.unit_path] = b"foreign"
        with self.assertRaises(Error):
            self.restore()
        self.host.model.files.clear()
        for change in ({"phase": "ready"}, {"revision": 2}, {"identity": None}, {"recovery": None},
                       {"harness": "goose"}, {"iron": None}, {"iron": {**ROUTE, "destination": "other.test"}}):
            with self.subTest(change=change), patch.dict(self.doc, change), self.assertRaises(Error):
                self.restore()
        self.fetch.assert_not_called()
        self.assertFalse(self.host.model.effects)
        self.assertFalse(self.host.requests)
