"""The operator's journey, including the gaps between durable writes."""
import contextlib
import fcntl
import io
import json
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from buzz_server import __version__, accounts, account_lifecycle, cli, dependencies, release, terminal
from buzz_server.pi_provider import connect as connect_model
from buzz_server.storage import read_json, write_json
import test_account_cli
import test_iron


ID = "scout"
OWNER = "ab" * 32
KEY = "cd" * 32
STAMP = "12" * 32
RELAY = "wss://relay.example.test"
PROMPT = "SYNTHETIC-PRIVATE-INSTRUCTIONS"
CREATE = ["setup", ID, "--account", "fixture"]
APPROVAL = ["Scout", OWNER, RELAY, PROMPT, "yes"]
ANSWERS = [*APPROVAL, ""]  # Enter chooses a direct connection.
READY = {"ready": True, "found": {"node": "24.24.0", "pi": "1.10.0", "pi_acp": "0.0.36"},
         "missing": [], "blocked": [], "available": []}


class HostFixture(unittest.TestCase):
    """Existing dedicated logins, worker pins and manager, all synthetic."""
    def setUp(self):
        self.host = host = test_account_cli.DedicatedCliTests()
        host.setUp()
        self.addCleanup(host.doCleanups)
        self.store = host.store
        self.path = accounts.setup_path(host.store, ID)
        self.argv = ["--state-dir", str(host.store.root), "--unit-dir", str(host.units)]
        packages, staging = host.upgrade_fixture()
        self.enterContext(packages)
        self.stage = self.enterContext(staging)
        self.enterContext(patch("buzz_server.runtime.node_version", return_value=(24, 24, 0)))
        self.enterContext(patch("buzz_server.runtime.check_system_tool"))
        self.enterContext(patch("buzz_server.pi.preflight", return_value=READY["found"]))
        self.tools = self.enterContext(patch("buzz_server.pi_tools.inspect", return_value=READY))
        self.install = self.enterContext(patch("buzz_server.pi_tools.prepare", return_value=True))
        self.enterContext(patch("buzz_server.dependencies.supported"))
        self.missing = self.enterContext(patch.object(terminal, "_missing_tools", return_value=[]))
        self.manager = self.enterContext(patch("buzz_server.account_process.run",
                                                return_value=SimpleNamespace(returncode=0, stdout=b"255")))
        self.enterContext(patch.object(release, "before_command", side_effect=AssertionError("unexpected update")))


class SetupTests(HostFixture):
    def setUp(self):
        super().setUp()
        self.connect = self.enterContext(patch("buzz_server.pi_provider.connect", side_effect=self.answer))
        self.inspect = self.enterContext(patch("buzz_server.pi_provider.request", return_value=("saved", STAMP)))
        self.reply = self.enterContext(patch("buzz_server.first_reply.guide", return_value={
            "id": ID, "outcome": "later", "buzz_response_verified": False}))

    def answer(self, store, ident, *, expected, admission, verbose=False):
        self.assertEqual(store.root, self.store.root)
        self.assertEqual(ident, expected[1]["id"])
        self.assertFalse(self.host.model.active)
        self.assertFalse(self.host.model.enabled)
        self.assert_unlocked()
        with store.lock():
            admission.update(accounts.note_setup(store, expected[1], "admit", token=STAMP))
        return {"provider_answered": True}

    def assert_unlocked(self):
        lock = self.store.root / ".lock"
        if lock.exists():
            with lock.open() as stream:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def run_cli(self, *args, answers=(), success=True, tty=True):
        out, err = io.StringIO(), io.StringIO()
        out.isatty = err.isatty = lambda: tty
        pending = list(answers)

        def respond(label):
            self.assert_unlocked()
            self.assertTrue(pending, f"Unexpected prompt {label}")
            value = pending.pop(0)
            if isinstance(value, BaseException):
                raise value
            return value() if callable(value) else value

        with (contextlib.redirect_stdout(out), contextlib.redirect_stderr(err),
              patch("sys.stdin.isatty", return_value=tty),
              patch("builtins.input", side_effect=respond),
              patch.object(terminal, "_decision_line", side_effect=lambda: (respond("") + "\n").encode()),
              patch.object(terminal, "_private_line", side_effect=respond)):
            result = cli.main([*self.argv, *args])
        text = out.getvalue() + err.getvalue()
        self.output = out.getvalue()
        self.assertNotIn("SYNTHETIC-PRIVATE", text)
        self.assertEqual(result, 0 if success else 1, text)
        self.assertFalse(pending, text)
        return out.getvalue() if success else err.getvalue()

    def test_new_agent_approved_instructions_and_no_automatic_start(self):
        home = self.run_cli()
        self.assertIn("first agent", home)
        self.assertIn("buzz-server setup", home)
        self.assertFalse((self.store.root / ".lock").exists())
        text = self.run_cli(*CREATE, answers=[*ANSWERS, ""])
        self.assertIn("Scout in Buzz", text)
        self.assertIn(KEY, text)
        self.assertIn("buzz-server setup scout", text)
        self.assertNotIn("worker upgrade", text)
        self.assertEqual(self.stage.call_count, 1)
        self.assertFalse(self.host.installs)
        self.assertFalse(self.host.model.active)
        self.assertFalse(self.host.model.enabled)
        self.assertEqual(self.host.requests[0][1]["prompt"], PROMPT)
        snapshot = [value for path, value in self.host.deployment_files.items() if path.name == "prompt"]
        self.assertEqual(snapshot, [PROMPT.encode()])
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn("instructions", read_json(self.path))
        self.assertEqual(read_json(self.path)["phase"], "admit")
        data = self.host.call("status", ID)
        self.assertIsNotNone(data["deployment"]["selected_worker"])
        self.assertIsNotNone(data["deployment"]["prompt_revision"])
        self.assertIn(data["deployment"]["prompt_revision"], text)
        ordinary = self.run_cli("status", ID)
        self.assertIn("instructions you typed during setup", ordinary)
        self.assertIn("Private text hidden", ordinary)
        self.assertIn(data["deployment"]["prompt_revision"], ordinary)
        self.assertEqual(data["configuration"]["sender_policy"]["mode"], "owner-only")
        self.assertNotIn("setup_pending", data)
        self.assertIn("buzz-server setup scout", self.run_cli("status", ID))
        self.reply.assert_not_called()
        self.install.assert_not_called()

    def test_iron_shows_the_next_steps_without_connecting_or_starting(self):
        with patch.dict(os.environ, COLUMNS="44", TERM="dumb"):
            text = self.run_cli(*CREATE, answers=[*APPROVAL, "4", "2"])
        lines = text.splitlines()
        visible = " ".join(text.split())
        self.assertIn("How should scout access its model?", visible)
        self.assertIn("Choose 1 for direct", visible)
        self.assertIn("Iron Proxy is not configured yet", visible)
        self.assertIn("Skip direct sign-in", visible)
        self.assertIn("placeholder", visible)
        self.assertIn("--egress-restricted", visible)
        for line in ("https://github.com/j2-ms/buzz-server/blob/main/docs/iron.md",
                     "buzz-server account-plan --account fixture --id scout",
                     "buzz-server iron connect scout --help", "buzz-server status scout",
                     "buzz-server iron verify scout"):
            self.assertIn("  " + line, lines)
        self.assertNotIn("buzz-server start scout", text)
        self.assertNotIn("Ready to publish", text)
        self.assertNotIn(RELAY, text)
        self.assertEqual([op for op, _ in self.host.requests], ["apply"])
        self.assertEqual(read_json(self.path)["phase"], "connect")
        self.assertNotIn("iron", self.host.call("status", ID))
        self.assertFalse(self.host.model.active or self.host.model.enabled)
        self.inspect.assert_not_called()
        self.connect.assert_not_called()
        self.reply.assert_not_called()

    def test_decide_later_and_interrupted_menu_keep_the_same_approved_agent(self):
        text = self.run_cli(*CREATE, answers=[*APPROVAL, "3"])
        self.assertIn("  buzz-server setup scout", text.splitlines())
        saved = self.path.read_bytes()
        before = self.host.deployment_files.copy()
        for action in (KeyboardInterrupt, EOFError):
            error = self.run_cli("setup", ID, answers=[action()], success=False)
            self.assertIn("  buzz-server setup scout", error.splitlines())
            self.assertNotIn("discarded", error)
        self.assertIn("buzz-server setup scout", self.run_cli())
        self.assertIn("buzz-server iron verify scout", self.run_cli("setup", ID, answers=["Iron Proxy"]))
        self.assertEqual(self.path.read_bytes(), saved)
        self.assertEqual(self.host.deployment_files, before)
        self.assertFalse(self.host.model.active or self.host.model.enabled)
        self.inspect.assert_not_called()
        self.connect.assert_not_called()
        self.reply.assert_not_called()
        self.run_cli("setup", answers=["yes", "direct", "no"])
        self.assertEqual(read_json(self.path)["phase"], "admit")
        self.assertEqual(self.host.call("status", ID)["identity"], KEY)
        self.assertEqual(self.stage.call_count, 1)
        self.connect.assert_called_once()
        self.assertFalse(self.host.model.active or self.host.model.enabled)

    def test_model_choice_rechecks_stopped_service_before_giving_instructions(self):
        def start_elsewhere():
            self.host.model.active = True
            return "iron"

        error = self.run_cli(*CREATE, answers=[*APPROVAL, start_elsewhere], success=False)
        self.assertIn("stop_unverified", error)
        self.assertIn("buzz-server status scout", error)
        self.assertNotIn("buzz-server iron connect", self.output)
        self.connect.assert_not_called()

    def test_pending_and_connected_iron_never_offer_direct_access(self):
        self.run_cli(*CREATE, answers=[*APPROVAL, "iron"])
        self.host.model.fail = "reload"
        with (patch("buzz_server.pi.package_version"),
              patch("buzz_server.iron_route.trust", return_value=(None, test_iron.ROUTE["sha256"]))):
            self.host.call("iron", "connect", ID, *test_iron.CONNECT[3:], success=False)
        self.host.model.fail = None
        pending = self.run_cli("setup", ID, success=False)
        self.assertIn("  buzz-server iron connect scout --resume", pending.splitlines())
        self.assertNotIn("Your choice", self.output)
        self.assertTrue(self.host.call("iron", "connect", ID, "--resume")["iron"]["configured"])
        protected = self.run_cli("setup", ID, success=False)
        self.assertIn("iron_required", protected)
        self.assertIn("  buzz-server status scout", protected.splitlines())
        self.assertIn("#start-and-verify-traffic", protected)
        self.assertNotIn("Your choice", self.output)
        self.assertFalse(self.host.model.active or self.host.model.enabled)
        self.connect.assert_not_called()
        self.inspect.assert_not_called()

    def test_change_senders_on_a_running_setup_then_remove_the_coordinator(self):
        self.run_cli(*CREATE, answers=[*ANSWERS, "yes"])
        self.host.config.unlink()  # No operator-maintained configuration.
        before = self.host.call("status", ID)
        assets = self.host.deployment_files.copy()
        peer = "ef" * 32
        for keys in ([peer], []):
            self.host.requests.clear()
            self.host.model.effects.clear()
            result = self.run_cli("senders", ID, answers=["selected", *keys, "", "yes"])
            self.assertIn("verified same-owner agents", " ".join(result.split()))
            self.assertIn("start it again", " ".join(result.split()))
            normalized = " ".join(result.split())
            self.assertLess(normalized.index("start it again"), normalized.index("Apply this"))
            self.assertEqual(self.host.model.effects, ["disable", "stop", "enable", "start"])
            self.assertEqual([op for op, _ in self.host.requests],
                             ["senders-check", "desired", "senders-set", "desired"])
            policy = {"mode": "selected", "allowlist": keys}
            self.assertEqual(self.host.target_doc["sender_policy"], policy)
            self.assertEqual(self.host.requests[-1][1]["sender_policy"], policy)
            self.assertEqual(self.host.requests[-1][1]["owner"], OWNER)
            self.assertEqual(self.host.deployment_files, assets)
            with patch.object(release, "before_command"):
                after = self.host.call("restart", ID)
            self.assertEqual(self.host.requests[-1][1]["sender_policy"], policy)
            self.assertTrue(after["runtime_started"])
            self.assertEqual(after["identity"], before["identity"])
            self.assertEqual(after["deployment"], before["deployment"])
            self.assertEqual(after["configuration"], {**before["configuration"], "sender_policy": {
                "mode": "selected", "allowlist_count": len(keys)}})
            self.assertEqual(read_json(self.path)["revision"], after["revision"])
            human = self.run_cli("status", ID, "--verbose")
            self.assertIn("instructions you typed during setup", " ".join(human.split()))
            self.assertNotIn(peer, result + human + str(after))
            self.assertNotIn(OWNER, result + human)
        self.assertIn("just the configured owner", " ".join(human.split()))
        self.assertEqual(self.connect.call_count, 1)

    def test_sender_review_cancel_invalid_and_unchanged_never_authorize_service_changes(self):
        self.run_cli(*CREATE, answers=[*ANSWERS, "yes"])
        self.host.requests.clear()
        self.host.model.effects.clear()
        path = account_lifecycle.manifest_path(self.host.bindings, ID)
        saved = path.read_bytes()
        peer = "ef" * 32
        with patch("buzz_server.account_commands.Commands.authenticate", side_effect=AssertionError("asked for sudo")):
            for answers in ([""], ["owner-only"], ["selected", peer, "", ""], ["anyone", "no"]):
                result = self.run_cli("senders", ID, answers=answers)
                self.assertIn("No settings changed", result)
                self.assertNotIn(peer, result)
            for answers in (["selected", OWNER], ["selected", peer, peer], ["selected", "nsec1SYNTHETIC-PRIVATE"],
                            ["allowlist", ""], ["selected", "invalid"], ["selected", KeyboardInterrupt()]):
                error = self.run_cli("senders", ID, answers=answers, success=False)
                self.assertNotIn(peer, error)
                self.assertNotIn(OWNER, error)
            self.assertIn("interactive_required", self.run_cli("senders", ID, tty=False, success=False))
            error = json.loads(self.run_cli("--json", "senders", ID, success=False))
            self.assertEqual((error["schema_version"], error["error"]["code"]), (1, "interactive_required"))
            self.assertEqual(self.output, "")
        self.assertEqual(self.host.requests, [])
        self.assertEqual(self.host.model.effects, [])
        self.assertEqual(path.read_bytes(), saved)

    def test_sender_review_rechecks_worker_and_service_before_disruption(self):
        self.run_cli(*CREATE, answers=[*ANSWERS, "yes"])
        self.host.model.effects.clear()
        path = self.host.bindings.root / (ID + ".deployment.json")
        deployment = read_json(path)
        del deployment["active"]["worker"]["selected_senders_supported"]
        write_json(path, deployment)
        edit = ["selected", "", "yes"]
        self.assertIn("worker_upgrade_required", self.run_cli("senders", ID, answers=edit, success=False))
        deployment["active"]["worker"]["selected_senders_supported"] = True
        write_json(path, deployment)
        self.host.selection_supported = False
        error = self.run_cli("senders", ID, answers=edit, success=False)
        self.assertIn("unsupported_runtime", error)
        self.assertNotIn("buzz-server senders scout", error)
        self.host.selection_supported = True

        def changed():
            self.host.model.overrides["InvocationID"] = "15" * 16
            return "yes"

        self.assertIn("configuration_changed", self.run_cli("senders", ID, answers=["anyone", changed], success=False))
        self.assertEqual(self.host.model.effects, [])
        self.assertTrue(self.host.model.active)
        self.assertEqual(self.host.call("status", ID)["revision"], 1)

    def test_interrupted_sender_edit_resumes_only_the_exact_selection_and_stays_stopped(self):
        self.run_cli(*CREATE, answers=[*ANSWERS, "yes"])
        self.enterContext(patch.object(release, "before_command"))
        peer = "ef" * 32
        original = account_lifecycle.Lifecycle.target
        for saved, keys in ((False, [peer]), (True, [])):
            def interrupted(manager, op, *args, **kwargs):
                if op != "senders-set":
                    return original(manager, op, *args, **kwargs)
                if saved:
                    original(manager, op, *args, **kwargs)
                raise KeyboardInterrupt

            with patch.object(account_lifecycle.Lifecycle, "target", interrupted):
                error = self.run_cli("senders", ID, answers=["selected", *keys, "", "yes"], success=False)
            self.assertIn("buzz-server senders scout", error)
            pending = self.host.call("status", ID)
            self.assertIsNone(pending["configuration"]["sender_policy"])
            self.assertNotIn(peer, str(pending) + error)
            for status in (self.run_cli("status", ID), self.run_cli("status", ID, "--verbose")):
                self.assertIn("buzz-server senders scout", status)
                self.assertNotIn("buzz-server configure", status)
                self.assertNotIn("buzz-server start", status)
                self.assertNotIn("buzz-server prompt", status)
            for message in (self.run_cli(), self.run_cli("list", "--verbose"), self.run_cli("fleet", ID)):
                self.assertIn("buzz-server senders scout", message)
                self.assertNotIn(peer, message)
            self.assertNotIn("senders_pending", str(self.host.call("fleet", ID)))
            self.host.model.effects.clear()
            for command in (["start", ID], ["restart", ID], ["configure", ID, "--config", str(self.host.config)],
                            ["worker", "upgrade", ID], ["owner", "clear", ID]):
                self.assertIn("configuration_incomplete", self.run_cli(*command, success=False))
            self.assertIn("still pending", self.run_cli("senders", ID, answers=["no"]))
            resumed = self.run_cli("senders", ID, answers=["yes"])
            self.assertNotIn(peer, resumed)
            self.assertIn("was set to run before the interruption", " ".join(resumed.split()))
            self.assertLess(resumed.index("Apply this sender policy"), resumed.index("buzz-server status scout"))
            self.assertLess(resumed.index("buzz-server status scout"), resumed.index("buzz-server start scout"))
            self.assertTrue(all("previous_desired" not in request for _, request in self.host.requests))
            self.assertEqual(self.host.model.effects, [])
            self.assertFalse(self.host.model.active or self.host.model.enabled)
            self.assertEqual(self.host.target_doc["revision"], pending["revision"])
            self.assertEqual(self.host.target_doc["sender_policy"], {"mode": "selected", "allowlist": keys})
            self.host.call("start", ID)
            self.assertEqual(self.host.requests[-1][1]["sender_policy"]["allowlist"], keys)

    def test_sender_retry_guidance_tracks_the_durable_edit_and_does_not_invite_a_stopped_agent_to_start(self):
        self.run_cli(*CREATE, answers=[*ANSWERS, ""])
        self.host.model.effects.clear()
        path = account_lifecycle.manifest_path(self.host.bindings, ID)
        original = account_lifecycle.Lifecycle.save
        edit = ["selected", "", "yes"]
        with patch.object(account_lifecycle.Lifecycle, "save", side_effect=OSError):
            error = self.run_cli("senders", ID, answers=edit, success=False)
        self.assertNotIn("buzz-server senders scout", error)
        self.assertNotIn("sender_policy_pending", read_json(path))

        def fail_commit(manager, doc):
            if "sender_policy_pending" not in doc:
                raise OSError
            original(manager, doc)

        with patch.object(account_lifecycle.Lifecycle, "save", fail_commit):
            error = self.run_cli("senders", ID, answers=edit, success=False)
        self.assertIn("buzz-server senders scout", error)
        doc = read_json(path)
        self.assertEqual(doc["sender_policy_pending"]["previous_desired"], "stopped")
        doc["sender_policy_pending"]["previous_desired"] = True
        self.assertFalse(account_lifecycle.valid_sender_edit(doc))
        resumed = self.run_cli("senders", ID, answers=["yes"])
        self.assertIn("stays stopped", resumed)
        self.assertNotIn("buzz-server start scout", resumed)
        self.assertNotIn("sender_policy_pending", read_json(path))
        self.assertFalse(self.host.model.active or self.host.model.enabled or self.host.model.effects)

    def test_sender_change_waits_for_a_proven_stop_and_never_restarts_on_retry(self):
        self.run_cli(*CREATE, answers=[*ANSWERS, "yes"])
        model = self.host.model
        model.effects.clear()
        self.host.requests.clear()
        model.fail = "stop"
        error = self.run_cli("senders", ID, answers=["selected", "", "yes"], success=False)
        self.assertIn("buzz-server status scout", error)
        self.assertEqual([op for op, _ in self.host.requests], ["senders-check"])
        self.assertEqual(model.effects, ["disable", "stop"])
        self.assertTrue(model.active)
        self.assertEqual(self.host.target_doc["sender_policy"]["mode"], "owner-only")
        self.assertIn("buzz-server stop scout", self.run_cli("status", ID))
        self.assertIn("stop_unverified", self.run_cli("senders", ID, success=False))
        model.fail = None
        self.assertIn("buzz-server senders scout", self.run_cli("stop", ID))
        model.effects.clear()
        self.assertIn("stays stopped", self.run_cli("senders", ID, answers=["yes"]))
        self.assertFalse(model.active or model.enabled or model.effects)
        self.assertEqual(self.host.target_doc["sender_policy"], {"mode": "selected", "allowlist": []})

    def test_sender_change_rejects_mismatched_and_malformed_preflight_reports_before_stop(self):
        self.run_cli(*CREATE, answers=[*ANSWERS, "yes"])
        self.host.model.effects.clear()
        path = account_lifecycle.manifest_path(self.host.bindings, ID)
        original = path.read_bytes()
        for reply in ({"owner": "01" * 32, "configuration": "ef" * 32},
                      {"owner": OWNER, "configuration": "SYNTHETIC-PRIVATE"},
                      {"owner": OWNER, "configuration": "ef" * 32, "applied": True}):
            with patch.object(account_lifecycle.Lifecycle, "target", return_value=reply):
                error = self.run_cli("senders", ID, answers=["selected", "", "yes"], success=False)
                self.assertIn("target_report", error)
                self.assertNotIn("buzz-server senders scout", error)
                self.assertNotIn(OWNER, error)
                self.assertEqual(path.read_bytes(), original)
                self.assertEqual(self.host.model.effects, [])
        with patch.object(account_lifecycle.Lifecycle, "target", return_value={"owner_listed": True}):
            error = self.run_cli("senders", ID, answers=["selected", "", "yes"], success=False)
        self.assertIn("No settings changed", error)
        self.assertNotIn("buzz-server senders scout", error)
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(self.host.model.effects, [])

    def test_before_approval_control_c_and_lost_input_discard_only_answers(self):
        for action in (KeyboardInterrupt, EOFError):
            for arguments, answers, retry in (
                (["setup"], [], "buzz-server setup"),
                (["setup", ID], [], "buzz-server setup scout"),
                (CREATE, APPROVAL[:3], "buzz-server setup scout"),
                (CREATE, APPROVAL[:-1], "buzz-server setup scout"),
            ):
                with self.subTest(action=action, step=len(answers)):
                    failed = self.run_cli(*arguments, answers=[*answers, action()], success=False)
                    self.assertIn("Setup saves your answers", self.output)
                    self.assertIn("Setup answers discarded", failed)
                    self.assertIn("installed host tools stay in place", " ".join(failed.split()))
                    self.assertNotIn("last saved step", failed)
                    self.assertIn("  " + retry, failed.splitlines())
                    self.assertNotIn(OWNER, failed)
                    self.assertFalse(self.path.exists() or self.host.bindings.path(ID).exists())
                    if arguments == ["setup", ID]:
                        self.assertIn("buzz-scout is an example", self.output)
        self.assertIn("Setup answers discarded", self.run_cli(*CREATE, answers=[*APPROVAL[:-1], ""]))
        self.assertFalse(self.path.exists() or self.host.bindings.path(ID).exists())
        self.stage.assert_not_called()
        self.connect.assert_not_called()
        self.host.run.assert_not_called()

    def test_purged_id_blocks_setup_before_questions_and_before_saving_approval(self):
        marker = self.store.root / "purges" / (ID + ".json")

        def reserve_during_review():
            with self.store.lock():
                write_json(marker, {"id": ID, "step": "complete"})
            return "yes"

        failure = self.run_cli(*CREATE, answers=[*APPROVAL[:-1], reserve_during_review], success=False)
        self.assertIn("already_exists", failure)
        with patch.object(terminal, "_check_host") as host:
            self.assertIn("already_exists", self.run_cli("setup", ID, success=False))
        host.assert_not_called()
        self.assertEqual(read_json(marker), {"id": ID, "step": "complete"})
        self.assertFalse(self.path.exists() or self.host.bindings.path(ID).exists())
        self.assertFalse(self.store.directory(ID).exists())
        self.stage.assert_not_called()
        self.connect.assert_not_called()
        self.host.run.assert_not_called()

    def test_lost_approval_acknowledgement_is_separate_from_discard(self):
        approve = accounts.approve_setup

        def interrupted(*args):
            approve(*args)
            raise KeyboardInterrupt

        with patch.object(accounts, "approve_setup", interrupted):
            result = self.run_cli(*CREATE, answers=APPROVAL, success=False)
        self.assertIn("Approved setup paused", result)
        self.assertNotIn("discarded", result)
        self.assertEqual(read_json(self.path)["phase"], "creating")
        self.assertFalse(self.host.bindings.path(ID).exists())
        for message in (self.run_cli(), self.run_cli("fleet"), self.run_cli("status", ID, success=False)):
            self.assertIn("scout · Approved setup paused", message)
            self.assertNotIn("Interrupted create or delete", message)
            self.assertNotIn("Check this login", message)
            self.assertEqual(message.count("buzz-server setup scout"), 1)
        self.run_cli("setup", ID, answers=["yes", "1", ""])
        self.assertFalse(self.host.model.active or self.host.model.enabled)
        self.assertEqual(self.host.requests[0][1]["prompt"], PROMPT)
        self.assertEqual(self.connect.call_count, 1)

    def test_changed_approval_does_not_offer_an_unconfirmed_identity(self):
        with patch.object(accounts.Bindings, "reserve", side_effect=KeyboardInterrupt):
            self.run_cli(*CREATE, answers=APPROVAL, success=False)
        saved = read_json(self.path)
        saved["binding"]["uid"] += 1
        write_json(self.path, saved)
        for message in (self.run_cli(), self.run_cli("fleet")):
            self.assertIn("Coverage incomplete", message)
            self.assertNotIn("Approved setup paused", message)
            self.assertNotIn("buzz-server setup", message)
        self.assertNotIn("Approved setup paused", self.run_cli("status", ID, success=False))
        self.host.run.assert_not_called()

    def test_admission_pause_shares_only_public_details_and_allows_direct_start(self):
        with patch.dict(os.environ, COLUMNS="44", TERM="dumb"):
            paused = self.run_cli(*CREATE, answers=[*ANSWERS, ""])
            handoff = " ".join(paused[paused.index("Open community?"):].split())
            for phrase in ("Go straight to the start question", "Starting does not grant membership",
                           "ask the community administrator", "Please add Scout to [community name] as a regular member",
                           "Agent public key", KEY, "#admit-the-key-and-start", "Buzz identity",
                           "buzz-server show scout", "Press Enter to exit with scout stopped", "buzz-server setup scout"):
                self.assertIn(phrase, handoff)
            self.assertNotIn(OWNER, handoff)
            self.assertNotIn(RELAY, handoff)
            self.assertNotIn("fixture", handoff)
            self.assertIn(KEY, paused.splitlines())
            self.assertIn(KEY, self.run_cli("show", ID))
            self.assertIn("Shared Pi tools already installed", paused)
            self.assertNotIn("whole host", paused)
            self.assertNotIn("Installing shared Pi tools", paused)
            for action in (KeyboardInterrupt, EOFError):
                interrupted = self.run_cli("setup", ID, answers=[action()], success=False)
                self.assertIn("scout is saved and stopped", " ".join(interrupted.split()))
                self.assertIn("buzz-server setup scout", interrupted)
                self.assertIn("No new test needed", " ".join(self.output.split()))
                for report in (self.run_cli(), self.run_cli("status", ID), self.run_cli("fleet")):
                    self.assertIn("scout is saved and stopped", report)
                    self.assertNotIn("stopped by request", report.lower())
                    self.assertIn("buzz-server setup scout", report)
                self.assertIn("saved and stopped", self.run_cli("list"))
                self.assertNotIn("setup_pending", self.host.call("status", ID))
                self.assertNotIn("setups", self.host.call("fleet"))
                self.assertFalse(self.host.model.active or self.host.model.enabled)
        self.run_cli("setup", ID, answers=["yes"])
        self.assertEqual(self.host.model.effects.count("start"), 1)
        self.assertEqual(self.connect.call_count, 1)
        self.assertEqual(self.host.call("status", ID)["identity"], KEY)

    def test_resume_after_admission_uses_saved_key_and_no_second_billable_test(self):
        self.run_cli(*CREATE, answers=[*ANSWERS, EOFError()], success=False)
        self.assertIn("buzz-server setup scout", self.run_cli())
        text = self.run_cli("setup", answers=["yes", "yes"])
        self.assertIn("buzz-server check scout", text)
        self.assertEqual(self.connect.call_count, 1)
        self.assertEqual(self.stage.call_count, 1)
        self.assertEqual(self.reply.call_args.kwargs["owner"], OWNER)
        self.assertEqual(self.reply.call_args.kwargs["name"], "Scout")
        self.assertEqual(self.host.model.effects.count("start"), 1)
        self.assertTrue(self.host.model.enabled)
        self.assertEqual(self.host.call("status", ID)["identity"], KEY)
        self.run_cli("setup", ID)
        self.assertEqual(self.host.model.effects.count("start"), 1)
        self.assertEqual(self.connect.call_count, 1)
        self.assertEqual(self.reply.call_count, 2)
        self.host.call("stop", ID)
        self.assertNotIn("Finish setup", self.run_cli())

    def test_admission_request_drops_profile_markup_and_private_command_id(self):
        text = self.run_cli(*CREATE, answers=["@everyone [link](example.test)", *ANSWERS[1:], ""])
        request = text[text.index("Please add"):text.index(KEY) + len(KEY)]
        self.assertIn("Please add this agent", request)
        self.assertNotIn("@everyone", request)
        self.assertNotIn("example.test", request)
        self.assertNotIn(ID, request)

    def test_dont_claim_stopped_after_a_competing_start_while_waiting_for_admission(self):
        def change():
            self.host.model.active = True
            return ""

        text = self.run_cli(*CREATE, answers=[*ANSWERS, change], success=False)
        self.assertIn("stop_unverified", text)
        self.assertIn("  buzz-server status scout", text.splitlines())
        self.assertNotIn("saved and stopped", text)
        self.assertNotIn("buzz-server setup", text)
        self.assertEqual(self.host.model.effects.count("start"), 0)

    def test_expired_model_answer_requires_fresh_permission_to_retest(self):
        self.run_cli(*CREATE, answers=[*ANSWERS, ""])
        saved = self.path.read_bytes()
        tested = read_json(self.path)["tested"]
        self.connect.side_effect = connect_model
        with patch("time.time", return_value=tested + 900):
            message = self.run_cli("setup", ID, answers=["1", ""], success=False)
        self.assertIn("inference_cancelled", message)
        self.assertIn("  buzz-server setup scout", message.splitlines())
        self.assertIn("last 15 minutes", " ".join(self.output.split()))
        self.assertNotIn("No new test needed", self.output)
        self.inspect.assert_called_once()
        self.assertEqual(self.inspect.call_args.kwargs, {})  # inspection only, no test token
        self.assertEqual(self.path.read_bytes(), saved)
        self.assertFalse(self.host.model.active or self.host.model.enabled)

    def test_change_just_one_choice_or_cancel_before_any_reservation(self):
        text = self.run_cli(*CREATE, answers=[*APPROVAL[:-1], "back", "name", "Scout Two", "no"])
        self.assertIn("Scout Two", text)
        self.assertFalse(self.path.exists())
        self.assertFalse(self.host.bindings.path(ID).exists())
        self.host.run.assert_not_called()
        self.connect.assert_not_called()
        self.stage.assert_not_called()

    def test_second_agent_reuses_public_choices_and_verified_tools_only(self):
        self.run_cli(*CREATE, answers=[*ANSWERS, "no"])
        self.host.call("stop", ID)
        first = read_json(self.path)
        original = self.host.bindings.load(ID)
        prior = self.host.entry
        other = SimpleNamespace(pw_name="second", pw_uid=prior.pw_uid + 1,
                                pw_gid=prior.pw_gid + 1, pw_dir="/home/second")
        self.host.entry = other
        self.host.initial_identity = "23" * 32
        self.host.model = self.host.target_doc = None

        def lookup(name, **_):
            return {"fixture": prior, "second": other}[name]

        with patch.object(accounts, "account", side_effect=lookup):
            result = self.run_cli("setup", "orbit", "--account", "second",
                                  answers=["Orbit", "yes", "SYNTHETIC-PRIVATE-ORBIT", "yes", "1", "no"])
            second = self.host.bindings.load("orbit")
        self.assertEqual(read_json(self.path), first)
        self.assertIn("orbit is saved and stopped", result)
        self.assertNotEqual(original.uid, second.uid)
        self.assertNotEqual(original.data, second.data)
        self.assertNotIn(KEY, result)
        self.assertEqual(self.connect.call_count, 2)
        self.assertEqual(self.connect.call_args.args[1], "orbit")
        self.assertEqual(self.host.requests[-1][1]["config"]["owner"], OWNER)
        self.assertEqual(self.host.requests[-1][1]["config"]["relay_url"], RELAY)
        self.assertEqual(self.host.requests[-1][1]["prompt"], "SYNTHETIC-PRIVATE-ORBIT")
        sources = self.stage.call_args.kwargs["local"]
        self.assertTrue(any(original.service in path.parts and owner == 0 for path, owner, _ in sources))
        self.assertFalse(any(original.home in str(path) for path, *_ in sources))
        self.install.assert_not_called()

    def test_same_account_cannot_be_reused_to_share_provider_credentials(self):
        self.run_cli(*CREATE, answers=[*ANSWERS, "no"])
        before = self.host.model.effects.copy()
        self.run_cli("setup", "twin", "--account", "fixture", success=False)
        self.assertFalse(self.host.bindings.path("twin").exists())
        self.assertEqual(self.host.model.effects, before)
        self.assertEqual(self.connect.call_count, 1)

    def test_disconnect_after_start_intent_offers_retry_or_cancel(self):
        def interrupt(argv, **kwargs):
            result = self.host.system_run(argv, **kwargs)
            if self.host.requests and self.host.requests[-1][0] == "desired":
                raise KeyboardInterrupt
            return result

        self.host.run.side_effect = interrupt
        with patch.dict(os.environ, COLUMNS="44", TERM="xterm"):
            unknown = self.run_cli(*CREATE, answers=[*ANSWERS, "yes"], success=False)
        self.assertIn("  buzz-server status scout", unknown.splitlines())
        self.assertNotIn("buzz-server setup", unknown)
        self.assertNotIn("buzz-server start", unknown)
        self.assertNotIn("saved and stopped", unknown)
        self.host.run.side_effect = self.host.system_run
        for message in (self.run_cli("setup", ID, success=False), self.run_cli("status", ID)):
            self.assertIn("buzz-server start scout", message)
            self.assertIn("buzz-server stop scout", message)
        self.assertFalse(self.host.model.active)
        self.assertFalse(self.host.model.enabled)
        self.assertEqual(self.host.call("stop", ID)["desired"], "stopped")

    def test_lost_start_acknowledgement_checks_status_before_a_retry(self):
        start = account_lifecycle.Lifecycle.start

        def lose_ack(manager, doc):
            start(manager, doc)
            raise cli.Error("account_command_failed", "Synthetic lost reply.")

        with patch.object(account_lifecycle.Lifecycle, "start", lose_ack):
            error = self.run_cli(*CREATE, answers=[*ANSWERS, "yes"], success=False)
        self.assertIn("account_command_failed", error)
        self.assertIn("  buzz-server status scout", error.splitlines())
        self.assertNotIn("buzz-server setup", error)
        self.assertNotIn("buzz-server start", error)
        self.assertNotIn("saved and stopped", error)
        self.assertTrue(self.host.model.active and self.host.model.enabled)
        self.assertIn("already running", self.run_cli("setup", ID))
        self.assertEqual(self.host.model.effects.count("start"), 1)

    def test_startup_timeout_keeps_the_reason_and_a_way_to_cancel(self):
        start = account_lifecycle.AccountSystemd.start

        def waiting(supervisor, **options):
            launched = start(supervisor, **options)
            self.host.model.overrides.update(ActiveState="activating", SubState="start")
            return launched

        clock = SimpleNamespace(monotonic=iter((0, 11)).__next__)
        with (patch.object(account_lifecycle.AccountSystemd, "start", waiting),
              patch.object(account_lifecycle, "time", clock),
              patch.dict(os.environ, COLUMNS="44", TERM="dumb")):
            error = self.run_cli(*CREATE, answers=[*ANSWERS, "yes"], success=False)
        self.assertIn("Startup was not observed within ten seconds", " ".join(error.split()))
        self.assertIn("  buzz-server status scout", error.splitlines())
        self.assertIn("  buzz-server stop scout", error.splitlines())
        self.assertLess(error.index("buzz-server status"), error.index("buzz-server stop"))
        self.assertNotIn("buzz-server start", error)
        self.assertNotIn("buzz-server setup", error)
        self.assertEqual(self.host.model.effects.count("start"), 1)
        self.reply.assert_not_called()

    def test_other_harness_and_retained_data_each_get_a_safe_next_action(self):
        with (patch.object(release, "before_command"),
              patch.object(dependencies, "PACKAGES", self.host.packages)):
            self.host.create()
        message = self.run_cli("setup", "assistant", success=False)
        self.assertIn("already uses goose", message)
        self.assertIn("buzz-server status assistant", message)
        self.host.call("delete", "assistant")
        message = self.run_cli("setup", "assistant", success=False)
        self.assertIn("private data is still reserved", message)
        self.assertIn("new ID", message)
        self.connect.assert_not_called()

    def test_existing_pi_preserves_approved_instructions_and_sender_policy(self):
        config = read_json(self.host.config)
        config.update(harness={"kind": "pi", "command": "/usr/local/bin/pi-acp"},
                      provider={"kind": "pi-managed"}, sender_policy={"mode": "allowlist", "allowlist": ["ef" * 32]})
        write_json(self.host.config, config)
        with (patch.object(release, "before_command"),
              patch.object(dependencies, "PACKAGES", self.host.packages)):
            self.host.create()
        self.host.call("worker", "upgrade", "assistant")
        self.host.call("prompt", "activate", "assistant", "--file", str(self.host.prompt))
        before = self.host.call("status", "assistant")
        self.host.requests.clear()
        output = self.run_cli("setup", "assistant", answers=["1", "no"])
        self.assertIn("allowlist", output)
        self.assertIn(before["deployment"]["prompt_revision"], output)
        self.assertEqual(before, self.host.call("status", "assistant"))
        self.assertFalse(self.host.requests)
        self.assertEqual(self.stage.call_count, 1)

    def test_never_offer_an_old_principal_or_an_ambiguous_relay_to_the_next_agent(self):
        self.run_cli(*CREATE, answers=[*ANSWERS, "no"])
        note = read_json(self.path)
        with patch.object(terminal, "confirm", side_effect=AssertionError("unexpected reuse")):
            write_json(self.path, {**note, "relay": RELAY + "/private-community"})
            self.assertIsNone(terminal._previous(self.store))
            write_json(self.path, {**note, "revision": note["revision"] + 1})
            self.assertIsNone(terminal._previous(self.store))
            write_json(self.path, note)
            self.host.call("delete", ID)
            self.assertIsNone(terminal._previous(self.store))

    def test_interrupted_publication_reconciles_the_same_creation_without_replaying_apply(self):
        original = self.host.system_run

        def interrupt(argv, **kwargs):
            if "/usr/bin/ln" in argv:
                raise KeyboardInterrupt
            return original(argv, **kwargs)

        self.host.run.side_effect = interrupt
        result = self.run_cli(*CREATE, answers=APPROVAL, success=False)
        self.assertIn("buzz-server setup scout", result)
        self.assertEqual(read_json(self.path)["phase"], "creating")
        self.assertIn("buzz-server setup scout", self.run_cli())
        with patch.object(release, "before_command"):
            problem = self.host.call("create", ID, "--account", "fixture", "--config", str(self.host.config),
                                     success=False)
        self.assertIn("buzz-server setup scout", problem["message"])
        self.host.run.side_effect = original
        marker = self.host.bindings.root / (ID + ".setup-stage")
        staged = read_json(marker)
        write_json(marker, {**staged, "worker": {**staged["worker"], "version": "99.0.0"}})
        error = self.run_cli("setup", ID, answers=["yes"], success=False)
        self.assertIn("staged worker differs", error)
        self.assertIn("buzz-server setup scout", error)
        self.assertFalse(self.host.model.active)
        write_json(marker, staged)
        self.run_cli("setup", ID, answers=["yes", "1", "no"])
        self.assertEqual([name for name, _ in self.host.requests], ["apply"])
        self.assertEqual(self.stage.call_count, 1)
        self.assertFalse(self.host.model.enabled)
        self.assertFalse(self.host.model.active)
        self.assertEqual(self.host.call("status", ID)["identity"], KEY)

    def test_interruption_before_reservation_preserves_the_reviewed_plan(self):
        with patch.object(accounts.Bindings, "reserve", side_effect=KeyboardInterrupt):
            self.run_cli(*CREATE, answers=APPROVAL, success=False)
        self.assertFalse(self.host.bindings.path(ID).exists())
        for message in (self.run_cli(), self.run_cli("fleet"), self.run_cli("list", success=False),
                        self.run_cli("status", ID, success=False)):
            self.assertIn("buzz-server setup scout", message)
            self.assertNotIn("first agent", message)
        self.assertFalse(self.host.call("fleet")["complete"])
        with self.assertRaisesRegex(cli.Error, "buzz-server setup scout"):
            self.host.bindings.reserve(ID, "fixture")
        self.run_cli("setup", answers=["yes", "1", "no"])
        self.assertEqual(self.host.requests[0][1]["prompt"], PROMPT)
        self.assertEqual(self.host.model.effects.count("publish"), 1)
        self.assertFalse(self.host.model.active or self.host.model.enabled)

    def test_approved_worker_is_pinned_before_the_first_host_effect(self):
        with patch("buzz_server.adoption.check_autostart", side_effect=cli.Error("conflict", "Stale link.")):
            self.assertIn("Stale link", self.run_cli(*CREATE, answers=APPROVAL, success=False))
        original = read_json(self.path)
        self.assertEqual(original["worker"]["version"], __version__)
        self.assertFalse((self.host.bindings.root / (ID + ".setup-stage")).exists())
        for changed in (patch("buzz_server.account_deployment.__version__", "99.0.0"),
                        patch("buzz_server.worker_payload.build", return_value=b"different build")):
            with changed, patch.object(terminal, "_check_host") as host:
                message = self.run_cli("setup", ID, success=False)
                self.assertIn("same CLI build", message)
                self.assertIn(__version__, message)
                self.assertIn("buzz-server setup scout", message)
                host.assert_not_called()
        self.assertEqual(read_json(self.path), original)
        self.stage.assert_not_called()
        self.assertFalse(self.host.deployment_files or self.host.requests)
        self.run_cli("setup", ID, answers=["yes", "1", "no"])
        self.assertEqual(self.host.requests[0][1]["creation_id"], original["attempt"])
        with patch("buzz_server.account_deployment.__version__", "99.0.0"):
            self.run_cli("setup", ID, answers=["no"])
        self.assertEqual(self.stage.call_count, 1)

    def test_missing_or_invalid_worker_pin_cannot_authorize_a_retry(self):
        with patch.object(accounts.Bindings, "reserve", side_effect=KeyboardInterrupt):
            self.run_cli(*CREATE, answers=APPROVAL, success=False)
        receipt = read_json(self.path)
        unpinned = {k: v for k, v in receipt.items() if k != "worker"}
        for worker in (None, {"slot": 1}, {"sha256": "invalid"}):
            with self.subTest(worker=worker), patch.object(terminal, "_check_host") as host:
                write_json(self.path, unpinned if worker is None else
                           {**receipt, "worker": {**receipt["worker"], **worker}})
                self.run_cli("setup", ID, success=False)
                host.assert_not_called()
                self.assertFalse(self.host.bindings.path(ID).exists())
        self.stage.assert_not_called()
        self.connect.assert_not_called()

    def test_worker_downloads_and_every_sudo_prompt_leave_the_operator_lock_free(self):
        stage = self.stage.side_effect
        events = []

        def download(directory, **kwargs):
            self.assert_unlocked()
            events.append("download")
            return stage(directory, **kwargs)

        def check(argv, **kwargs):
            if argv == ["/usr/bin/sudo", "--validate"]:
                self.assert_unlocked()
                events.append("sudo")
            return self.host.system_run(argv, **kwargs)

        self.stage.side_effect = download
        self.host.run.side_effect = check
        self.run_cli(*CREATE, answers=[*ANSWERS, "no"])
        self.assertEqual(events, ["download", "sudo"])
        self.assertTrue(self.host.deployment_files)
        self.assertFalse(self.host.model.active or self.host.model.enabled)

    def test_failed_worker_download_keeps_only_the_approved_account_reserved(self):
        stage = self.stage.side_effect
        self.stage.side_effect = cli.Error("dependency_refused", "Check the download.")
        message = self.run_cli(*CREATE, answers=APPROVAL, success=False)
        self.assertIn("buzz-server setup scout", message)
        attempt = read_json(self.path)["attempt"]
        self.assertFalse(self.host.deployment_files or self.host.requests)
        self.assertFalse((self.host.bindings.root / (ID + ".setup-stage")).exists())
        self.assertFalse(list(self.host.bindings.root.glob(".deployment-*")))
        self.run_cli("setup", "twin", "--account", "fixture", success=False)
        other = SimpleNamespace(pw_name="second", pw_uid=self.host.entry.pw_uid + 1,
                                pw_gid=self.host.entry.pw_gid + 1, pw_dir="/home/second")
        with patch.object(accounts, "account", return_value=other):
            self.run_cli("setup", "orbit", "--account", "second", answers=["Orbit", OWNER, RELAY, PROMPT, "no"])
        self.stage.side_effect = stage
        self.run_cli("setup", ID, answers=["yes", "1", "no"])
        self.assertEqual(self.host.requests[0][1]["creation_id"], attempt)

    def test_recheck_approval_after_sudo_before_publishing_any_files(self):
        def change_approval(argv, **kwargs):
            if argv == ["/usr/bin/sudo", "--validate"]:
                self.assert_unlocked()
                with self.store.lock():
                    record = read_json(self.path)
                    write_json(self.path, {**record, "name": "Someone else"})
            return self.host.system_run(argv, **kwargs)

        self.host.run.side_effect = change_approval
        self.assertIn("buzz-server status scout", self.run_cli(*CREATE, answers=APPROVAL, success=False))
        self.assertEqual(read_json(self.path)["name"], "Someone else")
        self.assertFalse(self.host.deployment_files or self.host.requests or self.host.model.effects)
        self.assertFalse(list(self.host.bindings.root.glob(".deployment-*")))
        self.connect.assert_not_called()

    def test_dropped_acknowledgement_before_key_saved_reuses_creation_witness(self):
        original = self.host.system_run

        def interrupt(argv, **kwargs):
            result = original(argv, **kwargs)
            if self.host.requests and self.host.requests[-1][0] == "apply":
                raise KeyboardInterrupt
            return result

        self.host.run.side_effect = interrupt
        self.run_cli(*CREATE, answers=APPROVAL, success=False)
        self.host.run.side_effect = original
        self.run_cli("setup", ID, answers=["yes", "1", "no"])
        first, second = self.host.requests
        self.assertEqual(first, second)
        self.assertIn("creation_id", first[1])
        self.assertEqual(self.host.call("status", ID)["identity"], KEY)
        self.assertEqual(self.host.model.effects.count("publish"), 1)

    def test_changed_binding_or_policy_never_starts_a_different_agent(self):
        def change():
            path = account_lifecycle.manifest_path(self.host.bindings, ID)
            doc = read_json(path)
            doc["sender_policy"] = {"mode": "anyone", "allowlist": []}
            write_json(path, doc)
            return "yes"
        text = self.run_cli(*CREATE, answers=[*ANSWERS, change], success=False)
        self.assertIn("setup_changed", text)
        self.assertFalse(self.host.model.active)
        self.assertFalse(self.host.model.enabled)

    def test_saved_model_settings_are_checked_after_admission_before_start(self):
        self.inspect.return_value = ("saved", "23" * 32)
        error = self.run_cli(*CREATE, answers=[*ANSWERS, "yes"], success=False)
        self.assertIn("provider_changed", error)
        self.assertEqual(self.host.model.effects.count("start"), 0)
        self.assertFalse(self.host.model.enabled)
        self.inspect.assert_called_once()
        self.run_cli("setup", ID, answers=["1", "no"])
        self.assertEqual(self.connect.call_count, 2)

    def test_another_successful_connection_cannot_replace_the_reviewed_one(self):
        def replace():
            with self.store.lock():
                doc = account_lifecycle.load(self.host.bindings, ID)
                accounts.note_setup(self.store, doc, "admit", token="45" * 32)
                self.inspect.return_value = ("saved", "45" * 32)
            return "yes"

        text = self.run_cli(*CREATE, answers=[*ANSWERS, replace], success=False)
        self.assertIn("provider_changed", text)
        self.assertFalse(self.host.model.active or self.host.model.enabled)

    def test_native_setup_invalidates_a_recent_test_even_when_settings_match(self):
        self.run_cli(*CREATE, answers=[*ANSWERS, "no"])
        self.run_cli("inference", "configure", ID)
        self.run_cli("setup", ID, answers=["1", "no"])
        self.assertEqual(self.connect.call_count, 2)

    def test_ready_write_interrupted_only_finishes_its_own_staged_worker(self):
        save = account_lifecycle.Lifecycle.save

        def interrupt(manager, doc):
            if doc["phase"] == "ready":
                raise KeyboardInterrupt
            return save(manager, doc)

        with patch.object(account_lifecycle.Lifecycle, "save", interrupt):
            self.run_cli(*CREATE, answers=APPROVAL, success=False)
        self.assertNotIn("instructions", read_json(self.path))
        self.assertEqual(read_json(self.path)["identity"], KEY)
        for account in ([], ["--account", "fixture"]):
            with patch.object(release, "before_command"):
                result = self.host.call("create", ID, *account, "--config", str(self.host.config), success=False)
            self.assertEqual(result["code"], "account_incomplete")
        self.assertFalse((self.host.bindings.root / (ID + ".setup-stage")).exists())
        path = self.host.bindings.root / (ID + ".deployment.json")
        original = read_json(path)
        receipt = read_json(self.path)
        self.assertEqual(receipt["phase"], "connect")
        write_json(self.path, {k: v for k, v in receipt.items() if k != "worker"})
        for text in (self.run_cli(), self.run_cli("fleet"), self.run_cli("status", ID, success=False)):
            self.assertNotIn("Approved setup paused", text)
            self.assertNotIn("buzz-server setup scout", text)
        self.run_cli("setup", ID, success=False)
        self.assertEqual(account_lifecycle.load(self.host.bindings, ID)["phase"], "creating")
        self.connect.assert_not_called()
        write_json(self.path, receipt)
        for field, key, length in (("worker", "sha256", 64), ("prompt", "revision", 32)):
            changed = read_json(path)
            changed["active"][field][key] = "a" * length
            write_json(path, changed)
            self.run_cli("setup", ID, answers=["yes"], success=False)
            self.assertEqual(account_lifecycle.load(self.host.bindings, ID)["phase"], "creating")
            self.connect.assert_not_called()
            write_json(path, original)
        self.run_cli("setup", ID, answers=["yes", "1", "no"])
        self.assertEqual(self.stage.call_count, 1)
        self.assertEqual([op for op, _ in self.host.requests], ["apply"])
        self.assertEqual(self.host.call("status", ID)["identity"], KEY)

    def test_malformed_advisory_progress_never_blocks_stop(self):
        self.run_cli(*CREATE, answers=[*ANSWERS, "yes"])
        for body in ('{"version":1,"version":2}', '[' * 4096 + ']' * 4096):
            self.path.write_text(body)
            self.assertEqual(self.host.call("stop", ID)["desired"], "stopped")
            self.assertIn("Coverage incomplete", self.run_cli())
            self.assertNotIn("buzz-server start", self.run_cli("status", ID))

    def test_failed_account_command_offers_a_permission_check_and_resume(self):
        with patch.object(accounts, "publish_setup", side_effect=cli.Error("account_command_failed", "Check sudo.")):
            message = self.run_cli(*CREATE, answers=APPROVAL, success=False)
        self.assertIn("buzz-server doctor --account fixture --harness pi --check-access", message)
        self.assertIn("buzz-server setup scout", message)
        self.assertEqual(read_json(self.path)["phase"], "creating")
        self.connect.assert_not_called()

    def test_prerequisite_handoff_is_complete_before_questions_or_effects(self):
        self.host.lookup.side_effect = KeyError
        self.manager.return_value = SimpleNamespace(returncode=1, stdout=b"")
        self.missing.return_value = ["sudo", "openssl", "dpkg-deb"]
        self.tools.return_value = {**READY, "ready": False, "found": {}, "missing": ["Pi", "pi-acp", "Node.js"]}
        message = self.run_cli("setup", ID, "--account", "missing", success=False)
        self.assertIn("Check the spelling", message)
        self.assertNotIn("UID", message)
        normalized = " ".join(message.split())
        self.assertIn("Installing shared Pi tools affects the whole host", normalized)
        self.assertIn("When the account and host are ready", normalized)
        self.assertNotIn("To continue, run", message)
        for word in ("dedicated account", "systemd", "Pi", "pi-acp", "Node.js", "sudo", "openssl", "dpkg-deb",
                     "buzz-server setup scout --account missing"):
            self.assertIn(word, message)
        self.assertFalse(self.path.exists())
        self.install.assert_not_called()
        self.host.run.assert_not_called()
        self.connect.assert_not_called()

    def test_default_account_only_suggests_a_name_when_host_tools_are_ready(self):
        self.host.lookup.side_effect = KeyError
        with patch.dict(os.environ, COLUMNS="44", TERM="dumb"):
            message = self.run_cli("setup", ID, answers=[""], success=False)
        self.assertIn("buzz-scout is an example", self.output)
        for phrase in ("host administrator", "private home", "sudo access", "When the account and host are ready"):
            self.assertIn(phrase, " ".join(message.split()))
        self.assertIn("  buzz-server setup scout --account buzz-scout", message.splitlines())
        self.assertNotIn("whole host", message)
        self.install.assert_not_called()
        self.host.run.assert_not_called()
        self.connect.assert_not_called()

    def test_incomplete_scan_is_never_empty_and_intentional_stop_is_never_an_alert(self):
        self.run_cli(*CREATE, answers=[*ANSWERS, "no"])
        self.host.call("stop", ID)
        home = self.run_cli()
        self.assertIn("stopped by request", home)
        self.assertNotIn("Finish setup", home)
        write_json(self.host.bindings.path(ID), {"version": 1})
        home = self.run_cli()
        self.assertIn("Coverage incomplete", home)
        self.assertNotIn("first agent", home)
        self.assertNotIn("Add another", home)
        self.assertIn("inventory_incomplete", self.run_cli("setup", success=False))

    def test_partial_fleet_succeeds_but_list_requires_complete_coverage(self):
        self.run_cli(*CREATE, answers=[*APPROVAL, "3"])
        write_json(self.store.root / "accounts/SYNTHETIC-PRIVATE.json", {"version": 1})
        for tty in (True, False):
            with self.subTest(tty=tty), patch.dict(os.environ, TERM="xterm", COLUMNS="44"):
                fleet = json.loads(self.run_cli("--json", "fleet", tty=tty))
                self.assertEqual((fleet["schema_version"], fleet["operation"], fleet["ok"]), (1, "fleet", True))
                self.assertFalse(fleet["data"]["complete"])
                self.assertIn("system_inventory", fleet["data"]["warnings"])
                self.assertEqual([row["id"] for row in fleet["data"]["agents"]], [ID])
                self.assertNotIn("setups", fleet["data"])
                listing = json.loads(self.run_cli("--json", "list", tty=tty, success=False))
                self.assertEqual(self.output, "")
                self.assertEqual((listing["schema_version"], listing["operation"], listing["ok"],
                                  listing["error"]["code"]), (1, "list", False, "inventory_incomplete"))

    def test_incomplete_stop_overrides_every_start_hint(self):
        self.run_cli(*CREATE, answers=[*ANSWERS, "no"])
        self.host.model.enabled = True
        self.assertIn("stop unconfirmed", self.run_cli("list"))
        self.assertNotIn("stop_unverified", self.host.call("list")["agents"][0])
        for flags in ([], ["--verbose"]):
            result = self.run_cli("status", ID, *flags)
            self.assertIn("buzz-server stop scout", result)
            self.assertNotIn("buzz-server start scout", result)
            self.assertNotIn("buzz-server setup scout", result)
        self.assertNotIn("stop_unverified", self.host.call("status", ID))

    def test_inspection_does_not_initialize_state_or_trigger_update_offers(self):
        root = self.store.root.parent / "uninitialized"
        self.argv[1] = str(root)
        for command in ([], ["list"], ["fleet"], ["--verbose", "list"]):
            output = self.run_cli(*command)
            self.assertNotIn("first agent", output)
            self.assertIn("missing", output)
        for command in (["status", ID], ["show", ID], ["logs", ID], ["--json", "list"]):
            self.run_cli(*command, success=False)
        self.assertFalse(root.exists())
        self.host.run.assert_not_called()

    def test_approval_does_not_follow_a_second_account_or_changed_file(self):
        self.assertIn("private file", self.run_cli(*CREATE, "--instructions", "", success=False))
        review = self.run_cli(*CREATE, "--instructions", str(self.host.prompt),
                              answers=["Scout", OWNER, RELAY, "yes", "1", "no"])
        self.assertIn("file 'prompt'", review)
        self.assertNotIn(str(self.host.prompt.parent), review)
        self.host.prompt.write_text("SYNTHETIC-PRIVATE-CHANGED")
        self.run_cli(*CREATE, "--instructions", str(self.host.prompt), success=False)
        self.run_cli("setup", ID, "--account", "other", success=False)
        self.assertEqual(self.host.requests[0][1]["prompt"], "SYNTHETIC-PRIVATE-PROMPT")
        self.assertEqual(self.host.model.effects.count("start"), 0)

    def test_status_identifies_the_original_file_only_while_its_snapshot_is_selected(self):
        self.run_cli(*CREATE, "--instructions", str(self.host.prompt),
                     answers=["Scout", OWNER, RELAY, "yes", "1", "no"])
        self.host.call("stop", ID)
        self.assertNotIn(str(self.host.prompt.parent), self.path.read_text())
        self.assertNotIn("setup_origin", self.host.call("status", ID))
        self.host.prompt.write_text("SYNTHETIC-PRIVATE-updated")
        for flags in ([], ["--verbose"]):
            text = self.run_cli("status", ID, *flags)
            self.assertIn("file 'prompt'", text)
            self.assertIn("Later edits to that file don't apply", " ".join(text.split()))
            self.assertIn("Private text hidden", " ".join(text.split()))
            self.assertNotIn(str(self.host.prompt.parent), text)
        self.host.call("prompt", "activate", ID, "--file", str(self.host.prompt))
        self.assertNotIn("file 'prompt'", self.run_cli("status", ID))
        self.host.call("prompt", "rollback", ID)
        self.assertIn("file 'prompt'", self.run_cli("status", ID))

    def test_setup_receipt_cannot_print_a_path_or_terminal_controls_as_a_filename(self):
        self.run_cli(*CREATE, answers=[*ANSWERS, "no"])
        record = read_json(self.path)
        for bad in ("../private.txt", "hidden\x1b[2J", "x" * 200):
            record["origin"].update(file=True, name=bad)
            write_json(self.path, record)
            message = self.run_cli("status", ID)
            self.assertNotIn(bad, message)
            self.assertIn("unreadable", message)

    def test_automation_never_creates_a_binding_or_requests_sudo(self):
        for args, retry in ((["setup"], "setup"), (CREATE, "setup scout"),
                            (["check", ID], "check scout"), (["inference", "connect", ID], "inference connect scout")):
            with self.subTest(args=args):
                error = json.loads(self.run_cli("--verbose", "--json", *args, success=False))
                self.assertEqual(error["error"]["code"], "interactive_required")
                plain = self.run_cli(*args, tty=False, success=False)
                self.assertIn("interactive_required", plain)
                for message in (error["error"]["message"], plain):
                    self.assertIn(f"  buzz-server {retry}", message.splitlines())
                    self.assertNotIn("fixture", message)
        self.assertFalse(self.path.exists())
        self.host.run.assert_not_called()
        self.connect.assert_not_called()
