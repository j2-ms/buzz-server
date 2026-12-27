"""One worker, synthetic accounts and systemd, private cgroup-v2 snapshots."""
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from buzz_server import account_lifecycle, maintenance_plan, monitor_signals, release, resource_limits as resources, supervisor
from buzz_server.account_commands import Commands
from buzz_server.errors import Error
from buzz_server.storage import read_json, write_json
import test_account_cli
import test_adoption
import test_maintenance_worker
import test_recovery


OPTIONS = ("--memory", "512M", "--swap", "0", "--cpu", "75", "--tasks", "64")
VALUES = {"memory_bytes": 536870912, "swap_bytes": 0, "cpu_percent": 75, "tasks": 64}


class LimitsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="buzz-limits-")))
        self.enterContext(patch.object(supervisor, "CGROUP_ROOT", self.root))
        self.controllers = self.root / "cgroup.controllers"
        self.controllers.write_text("cpu memory pids\n")
        self.parent = self.root / "system.slice"
        self.parent.mkdir()
        for name in resources.FILES.values():
            (self.parent / name).write_text("max 100000" if name == "cpu.max" else "max")

    def dedicated(self):
        self.host = host = test_account_cli.DedicatedCliTests()
        self.addCleanup(host.doCleanups)
        host.setUp()
        self.created = host.create()
        self.model = host.model
        self.original = self.model.loaded_definition
        self.manifest = account_lifecycle.manifest_path(host.bindings, "assistant")
        self.run_cli = host.call
        self.model.effects.clear()
        host.requests.clear()

    def group(self, host):
        folder = self.parent / host.model.binding.service
        folder.mkdir(exist_ok=True)
        for name, value in (("memory.max", "536870912"), ("memory.swap.max", "0"),
                            ("cpu.max", "75000 100000"), ("pids.max", "64"), ("cgroup.procs", "23")):
            (folder / name).write_text(value + "\n")
        return folder

    def update(self, *flags, **options):
        return self.run_cli("limits", "set", "assistant", *flags, **options)

    def report(self):
        return self.run_cli("limits", "show", "assistant")["resource_limits"]

    def test_stopped_changes_keep_identity_approval_and_host_defaults(self):
        self.dedicated()
        self.assertNotIn("resource_limits", self.created)
        self.assertNotIn(b"ExecStartPre=", self.original)
        self.assertEqual(self.report()["requested"], {})
        saved = self.update(*OPTIONS)
        self.assertTrue(saved["changed"])
        self.assertEqual(self.model.effects, ["stage", "replace", "reload"])
        self.assertFalse(self.model.active or self.model.enabled)
        self.assertEqual(self.report()["requested"], VALUES)
        self.assertEqual(self.report()["effective"], {})
        self.assertEqual(self.report()["enforcement"], "inactive")
        for item in ("MemoryMax=536870912", "MemorySwapMax=0", "CPUQuota=75%", "CPUQuotaPeriodSec=100ms",
                     "TasksMax=64", "ExecStartPre=:/usr/bin/python3 -ISc"):
            self.assertIn(item.encode(), self.model.loaded_definition)
        self.assertNotIn(b"SYNTHETIC-PRIVATE", self.model.loaded_definition)
        self.assertFalse(self.update("--memory", "512MiB")["changed"])
        self.assertEqual(self.model.effects, ["stage", "replace", "reload"])
        self.update("--memory", "1GiB", "--cpu", "150%", "--swap", "default")
        self.assertEqual(self.report()["requested"], {"memory_bytes": 1073741824, "cpu_percent": 150, "tasks": 64})
        self.update("--memory", "default", "--cpu", "default", "--tasks", "default")
        self.assertEqual(self.model.loaded_definition, self.original)
        self.assertNotIn("limits", read_json(self.manifest))
        self.assertEqual(self.run_cli("status", "assistant")["identity"], self.created["identity"])
        self.assertFalse(self.host.requests)

    def test_immutable_systemd_command_and_closed_input_vocabulary(self):
        self.dedicated()
        before = self.manifest.read_bytes()
        for flags in ((), ("--memory", "0"), ("--memory", "999999999999G"),
                      ("--memory", "1G\nUser=0"), ("--swap", "-1"), ("--cpu", "0"),
                      ("--cpu", "50\nExecStart=/untrusted"), ("--cpu", "10001"),
                      ("--tasks", "1.5"), ("--tasks", "4194305"), ("--tasks", "∞"),
                      ("--tasks", "64", "--tasks", "default"), ("--resume",)):
            with self.subTest(flags=flags):
                self.assertEqual(self.update(*flags, success=False)["code"], "usage")
        self.assertEqual(self.manifest.read_bytes(), before)
        original = read_json(self.manifest)
        for values in ({"tasks": True}, {"swap_bytes": -1}, {"memory_bytes": 1},
                       {"cpu_percent": "50%"}, {"AllowPrivilegeEscalation": 1}, []):
            write_json(self.manifest, {**original, "limits": values})
            self.assertEqual(self.run_cli("start", "assistant", success=False)["code"], "unsafe_state")
            with self.assertRaises(Error):
                resources.directives(values)
        self.assertFalse(self.model.effects or self.host.requests)

    def test_guard_runs_as_nonroot_and_rejects_ignored_or_missing_directives(self):
        files = {"/proc/self/cgroup": "0::/system.slice/example.service\n",
                 "memory.max": "536870912\n", "memory.swap.max": "0\n",
                 "cpu.max": "75000 100000\n", "pids.max": "64\n"}

        def opening(path):
            if path in files:
                return io.StringIO(files[path])
            self.assertTrue(path.startswith("/sys/fs/cgroup/system.slice/example.service/"))
            if Path(path).name in files:
                return io.StringIO(files[Path(path).name])
            raise FileNotFoundError()

        self.enterContext(patch("os.access", side_effect=lambda path, mode: Path(path).name in files))
        argv = resources.check_argv(VALUES)
        with patch("sys.argv", ["-c", *argv[3:]]), patch("builtins.open", side_effect=opening):
            for value, exit_code in (("75000 100000", 0), ("max 100000", 78), ("7500 10000", 78)):
                files["cpu.max"] = value
                with self.assertRaises(SystemExit) as result:
                    exec(argv[2], {})
                self.assertEqual(result.exception.code, exit_code)
            del files["memory.swap.max"]
            with self.assertRaises(SystemExit) as missing:
                exec(argv[2], {})
            self.assertEqual(missing.exception.code, resources.MISSING_EXIT["swap_bytes"])

    def test_live_readback_is_read_only_and_detects_stricter_parent_mismatch_or_restart(self):
        self.dedicated()
        group = self.group(self.host)
        self.update(*OPTIONS)
        (self.parent / "memory.max").write_text("268435456")
        (self.parent / "cpu.max").write_text("5000 10000")
        status = self.run_cli("start", "assistant")["resource_limits"]
        self.assertEqual(status["unit"], VALUES)
        self.assertEqual(status["effective"], {**VALUES, "memory_bytes": 268435456, "cpu_percent": 50})
        self.assertEqual(status["enforcement"], "verified")
        self.model.effects.clear()
        self.host.requests.clear()
        before = self.manifest.read_bytes()
        with patch.object(release, "before_command") as offers, patch.object(Commands, "authenticate") as auth:
            self.assertEqual(self.report(), status)
            text = self.run_cli("limits", "show", "assistant", structured=False)
            for value in ("Requested", "Effective", "512 MiB", "256 MiB", "75%", "50%"):
                self.assertIn(value, text)
            offers.assert_not_called()
            auth.assert_not_called()
        (group / "cpu.max").write_text("7500 10000")
        self.assertEqual(self.report()["enforcement"], "unverified")
        (group / "cpu.max").write_text("75000 100000")
        (group / "pids.max").write_text("max")
        self.assertEqual(self.report()["enforcement"], "mismatch")
        self.assertIn("limits show assistant", self.run_cli("status", "assistant", structured=False))
        row = self.run_cli("fleet", "assistant")["agents"][0]
        self.assertEqual(row["priority"], "now")
        self.assertEqual(maintenance_plan.issue(row, []), "resource_limits")
        self.assertEqual(monitor_signals._worker(row), ("critical", "resource_limits"))
        self.assertIn("limits show assistant", self.run_cli("fleet", "assistant", structured=False))
        (group / "pids.max").write_text("malformed")
        self.assertEqual(self.report()["enforcement"], "unverified")
        (group / "pids.max").unlink()
        self.assertEqual(self.report()["enforcement"], "unavailable")
        self.model.overrides["ControlGroup"] = "/system.slice/unrelated.service"
        self.assertEqual(self.report()["enforcement"], "unverified")
        self.model.overrides.clear()
        original = resources.readback

        def restart(group, **options):
            self.model.overrides["InvocationID"] = "fe" * 16
            return original(group, **options)

        with patch.object(resources, "readback", side_effect=restart):
            self.assertEqual(self.report()["effective"], {})
        (group / "cgroup.procs").write_text("99\n")
        self.assertEqual(self.report()["enforcement"], "unverified")
        self.assertEqual(self.manifest.read_bytes(), before)
        self.assertFalse(self.model.effects or self.host.requests)

    def test_stopped_unavailable_controller_blocks_start_but_not_a_safe_edit(self):
        self.dedicated()
        self.controllers.write_text("cpu pids")
        self.update(*OPTIONS)
        self.model.effects.clear()
        self.assertEqual(self.report()["unavailable"], ["memory_bytes", "swap_bytes"])
        guidance = self.run_cli("status", "assistant", structured=False)
        self.assertIn("buzz-server limits show assistant", guidance)
        self.assertNotIn("buzz-server start", guidance)
        row = self.run_cli("fleet", "assistant")["agents"][0]
        self.assertEqual(row["priority"], "check")
        self.assertEqual(monitor_signals._worker(row), ("warning", "resource_limits"))
        self.assertEqual(self.run_cli("start", "assistant", success=False)["code"], "limits_unavailable")
        self.assertEqual(self.run_cli("status", "assistant")["desired"], "stopped")
        self.assertFalse(self.model.effects or self.host.requests)
        self.controllers.write_text("cpu memory pids")
        (self.parent / "memory.swap.max").unlink()
        self.assertEqual(self.report()["unavailable"], ["swap_bytes"])
        self.update("--swap", "default")
        self.assertNotIn("swap_bytes", self.report()["requested"])

    def test_new_launch_requires_one_verified_live_sample_or_stops_and_disables(self):
        self.dedicated()
        self.update(*OPTIONS)
        tasks = self.group(self.host) / "pids.max"
        for value, reason in (("max", "differ"), ("bad", "couldn't confirm"), (None, "missing")):
            with self.subTest(value=value):
                if value is None:
                    tasks.unlink()
                else:
                    tasks.write_text(value)
                self.model.effects.clear()
                error = self.run_cli("start", "assistant", success=False)
                self.assertEqual(error["code"], "limits_unverified")
                self.assertIn(reason, error["message"])
                if value != "bad":
                    self.assertIn("tasks", error["message"])
                self.assertIn("Systemd confirmed the stop. Automatic starts are off.", error["message"])
                self.assertIn("buzz-server limits show assistant", error["message"])
                self.assertEqual(self.model.effects, ["enable", "start", "disable", "stop"])
                self.assertFalse(self.model.active or self.model.enabled)
                self.assertEqual(self.host.target_doc["desired"], "stopped")
                self.assertEqual(read_json(self.manifest)["desired"], "stopped")
                self.assertEqual(self.report()["requested"], VALUES)
        tasks.write_text("64")
        with patch.object(resources, "readback", wraps=resources.readback) as sample:
            result = self.run_cli("start", "assistant")
        sample.assert_called_once()
        self.assertEqual(result["resource_limits"]["enforcement"], "verified")
        self.assertEqual(result["identity"], self.created["identity"])

    def test_changed_invocation_during_restart_disarms_the_bound_service_once(self):
        self.dedicated()
        self.update(*OPTIONS)
        self.group(self.host)
        self.run_cli("start", "assistant")
        self.model.effects.clear()
        readback = resources.readback

        def change(*args, **kwargs):
            self.model.overrides["InvocationID"] = "fe" * 16
            return readback(*args, **kwargs)

        with patch.object(resources, "readback", side_effect=change):
            error = self.run_cli("restart", "assistant", success=False)
        self.assertEqual(error["code"], "limits_unverified")
        self.assertEqual(error["message"].count("Automatic starts are off"), 1)
        self.assertNotIn("buzz-server stop assistant", error["message"])
        self.assertNotIn("Automatic starts are on", error["message"])
        self.assertEqual(self.model.effects, ["disable", "stop", "enable", "start", "disable", "stop"])
        self.assertFalse(self.model.active or self.model.enabled)
        self.assertEqual(self.host.target_doc["desired"], "stopped")

    def test_existing_worker_and_changed_unit_are_never_automatic_stop_targets(self):
        self.dedicated()
        self.update(*OPTIONS)
        tasks = self.group(self.host) / "pids.max"
        self.run_cli("start", "assistant")
        self.model.effects.clear()
        tasks.write_text("max")
        error = self.run_cli("start", "assistant", success=False)
        self.assertEqual(error["code"], "limits_unverified")
        self.assertIn("buzz-server stop assistant", error["message"])
        self.assertTrue(self.model.active and self.model.enabled)
        self.assertEqual(self.model.effects, [])
        self.run_cli("stop", "assistant")
        self.model.effects.clear()
        report = resources.report

        def changed(*args):
            result = report(*args)
            self.model.overrides["DropInPaths"] = "/unmanaged"
            return result

        with patch.object(resources, "report", side_effect=changed):
            error = self.run_cli("start", "assistant", success=False)
        self.assertEqual(error["code"], "limits_unverified")
        self.assertIn("may still run", error["message"])
        self.assertNotIn("confirmed the stop", error["message"])
        self.assertEqual(self.model.effects, ["enable", "start"])

    def test_cleanup_proves_service_and_saved_state_separately(self):
        self.dedicated()
        self.update(*OPTIONS)
        (self.group(self.host) / "pids.max").write_text("max")
        control = self.model.control
        for failure in ("disable", "stop", "ack", "reactivated"):
            with self.subTest(failure=failure):
                self.model.active = self.model.enabled = False
                self.model.effects.clear()

                def refuse(action):
                    if action == failure:
                        self.model.effects.append(action)
                        raise Error("account_command_failed", "Synthetic denial.")
                    control(action)

                target = account_lifecycle.Lifecycle.target

                def acknowledge(manager, operation, request, **kw):
                    if failure == "ack" and request.get("desired") == "stopped":
                        raise Error("target_report", "Missing acknowledgement.")
                    if failure == "reactivated" and request.get("desired") == "stopped":
                        self.model.active = True
                    return target(manager, operation, request, **kw)

                with patch.object(self.model, "control", side_effect=refuse), \
                     patch.object(account_lifecycle.Lifecycle, "target", acknowledge):
                    error = self.run_cli("start", "assistant", success=False)
                self.assertEqual(error["code"], "limits_unverified")
                self.assertIn("buzz-server stop assistant", error["message"])
                self.assertEqual(self.model.effects, ["enable", "start", "disable", "stop"])
                self.assertEqual(self.model.active, failure in ("stop", "reactivated"))
                self.assertEqual(self.model.enabled, failure == "disable")
                if failure == "ack":
                    self.assertIn("confirmed the stop", error["message"])
                    self.assertIn("saved stopped state", error["message"])
                    self.assertEqual(read_json(self.manifest)["desired"], "stopped")
                else:
                    self.assertIn("may still run", error["message"])
                    self.assertNotIn("confirmed the stop", error["message"])

    def test_boot_change_during_sampling_and_lost_stop_ack_are_checked_without_replay(self):
        self.dedicated()
        self.update(*OPTIONS)
        self.group(self.host)
        control = self.model.control
        readback = resources.readback

        def lose_ack(action):
            control(action)
            if action == "stop":
                raise Error("account_command_failed", "Lost response.")

        def change_boot(*args, **kwargs):
            self.model.enabled = False
            return readback(*args, **kwargs)

        self.model.effects.clear()
        with (patch.object(self.model, "control", side_effect=lose_ack),
              patch.object(resources, "readback", side_effect=change_boot)):
            error = self.run_cli("start", "assistant", success=False)
        self.assertEqual(error["code"], "limits_unverified")
        self.assertIn("Systemd confirmed the stop", error["message"])
        self.assertEqual(self.model.effects, ["enable", "start", "disable", "stop"])
        self.assertEqual(read_json(self.manifest)["desired"], "stopped")
        self.assertEqual(self.host.target_doc["desired"], "stopped")

    def test_lost_systemd_readback_requires_fresh_authority_before_cleanup(self):
        self.dedicated()
        self.update(*OPTIONS)
        self.group(self.host)
        show = self.model.show
        readback = resources.readback
        failed = False

        def sample(*args, **kwargs):
            nonlocal failed
            failed = True
            return readback(*args, **kwargs)

        def lose_once(properties):
            nonlocal failed
            if failed:
                failed = False
                raise Error("account_command_failed", "Timed out.")
            return show(properties)

        self.model.effects.clear()
        with (patch.object(self.model, "show", side_effect=lose_once),
              patch.object(resources, "readback", side_effect=sample)):
            error = self.run_cli("start", "assistant", success=False)
        self.assertEqual(error["code"], "limits_unverified")
        self.assertIn("Systemd confirmed the stop", error["message"])
        self.assertEqual(self.model.effects, ["enable", "start", "disable", "stop"])
        self.assertFalse(self.model.active or self.model.enabled)

    def test_refuses_live_enabled_nonempty_changed_or_held_unit_and_denied_sudo(self):
        self.dedicated()
        for bypass in ({"ActiveState": "active", "MainPID": "42"}, {"UnitFileState": "enabled"},
                       {"ControlGroup": "/system.slice/synthetic.service"},
                       {"DropInPaths": "/etc/systemd/system/unrelated.service.d/override.conf"}):
            self.model.overrides = bypass
            self.update(*OPTIONS, success=False)
        self.model.overrides.clear()
        with patch.object(Commands, "authenticate", side_effect=Error("account_command_failed", "Denied")):
            self.assertEqual(self.update(*OPTIONS, success=False)["code"], "account_command_failed")
        self.assertNotIn("limits_pending", read_json(self.manifest))
        self.assertFalse(self.model.effects)
        self.update(*OPTIONS)
        self.model.effects.clear()
        for pre in (None, "", "/untrusted", resources.CHECK):
            self.model.overrides = {"ExecStartPre": pre}
            self.assertEqual(self.run_cli("start", "assistant", success=False)["code"], "unit_conflict")
        for key, value in (("ExecStartPreEx", None), ("ExecStartEx", "privileged"), ("Delegate", "yes"),
                           ("MemoryMax", "infinity"), ("MemorySwapMax", "1234"), ("CPUQuotaPeriodUSec", "10ms"),
                           ("CPUQuotaPerSecUSec", "1s"), ("TasksMax", "99999"), ("Slice", "user.slice")):
            self.model.overrides = {key: value}
            self.assertEqual(self.run_cli("start", "assistant", success=False)["code"], "unit_conflict")
        self.assertFalse(self.model.effects)
        self.model.overrides.clear()
        self.run_cli("hold", "assistant")
        self.assertEqual(self.update("--cpu", "50", success=False)["code"], "agent_held")
        self.assertEqual(self.report()["requested"], VALUES)
        self.run_cli("release", "assistant")
        self.assertEqual(self.report()["requested"], VALUES)
        self.assertFalse(self.model.active or self.model.enabled)

    def test_interrupted_switch_requires_matching_retry_and_cannot_start(self):
        self.dedicated()
        for i, failure in enumerate(("stage", "replace", "reload")):
            with self.subTest(step=failure):
                self.model.fail = failure
                self.update("--tasks", str(60 + i), success=False)
                self.model.fail = None
                pending = self.run_cli("limits", "show", "assistant")
                self.assertEqual(pending["pending"], {"tasks": 60 + i})
                self.assertEqual(self.update("--cpu", "default", success=False)["code"], "limits_incomplete")
                for operation in ("start", "restart", "hold", "delete"):
                    self.assertEqual(self.run_cli(operation, "assistant", success=False)["code"], "limits_incomplete")
                self.assertIn("limits set assistant --resume", self.run_cli("fleet", "assistant", structured=False))
                self.assertTrue(self.run_cli("stop", "assistant")["worker_stopped"])
                self.update("--resume")
                self.assertEqual(self.report()["requested"], pending["pending"])
                self.assertFalse(self.model.active or self.model.enabled)
        self.assertNotIn("start", self.model.effects)
        self.assertNotIn("enable", self.model.effects)

    def test_unknown_stage_cannot_be_discarded_even_with_a_journal(self):
        self.dedicated()
        stage = self.model.stage_path
        self.model.files[stage] = b"foreign"
        self.assertEqual(self.update(*OPTIONS, success=False)["code"], "unit_conflict")
        self.assertFalse(self.model.effects)
        self.assertNotIn("limits_pending", read_json(self.manifest))
        self.model.files.pop(stage)
        self.model.fail = "replace"
        self.update(*OPTIONS, success=False)
        self.model.fail = None
        approved = self.model.files[stage]
        self.model.effects.clear()
        for content in (b"foreign", approved[:-1], approved + b"User=0\n"):
            self.model.files[stage] = content
            self.assertEqual(self.update("--resume", success=False)["code"], "unit_conflict")
            self.assertEqual(self.model.files[stage], content)
            self.assertFalse(self.model.effects)
        self.model.files[stage] = approved
        self.update("--resume")
        self.assertEqual(self.model.effects, ["replace", "reload"])

    def test_stop_does_not_touch_a_foreign_stage_after_lost_reload_acknowledgement(self):
        self.dedicated()
        self.model.fail = "reload"
        self.update(*OPTIONS, success=False)
        self.model.fail = None
        self.model.reload()
        self.model.active = self.model.enabled = True
        self.model.files[self.model.stage_path] = b"foreign"
        self.model.effects.clear()
        self.assertTrue(self.run_cli("stop", "assistant")["worker_stopped"])
        self.assertEqual(self.update("--resume", success=False)["code"], "unit_conflict")
        self.assertEqual(self.model.files.pop(self.model.stage_path), b"foreign")
        self.assertEqual(self.model.effects, ["disable", "stop"])
        self.update("--resume")
        self.assertEqual(self.report()["requested"], VALUES)

    def test_manager_cpu_quota_uses_the_documented_timespan(self):
        for percent, reported in ((1, "10ms"), (75, "750ms"), (100, "1s"), (150, "1.500000s"),
                                  (6000, "1min"), (6010, "1min 100ms"), (10000, "1min 40s")):
            state = {"Slice": "system.slice", "Delegate": "no", "CPUQuotaPerSecUSec": reported,
                     "CPUQuotaPeriodUSec": "100ms"}
            self.assertTrue(resources.manager_matches({"cpu_percent": percent}, state))
            self.assertFalse(resources.manager_matches({"cpu_percent": percent + 1}, state))

    def test_resource_exits_are_named_without_guessing_at_a_signal(self):
        self.dedicated()
        self.update(*OPTIONS)
        self.model.overrides.update(ActiveState="failed", ExecMainCode="2", ExecMainStatus="9", Result="signal")
        self.assertIsNone(self.report()["last_exit"])
        self.model.overrides["Result"] = "oom-kill"
        self.assertEqual(self.report()["last_exit"], "oom-kill")
        self.assertIn("out-of-memory kill", self.run_cli("status", "assistant", structured=False))
        self.model.overrides["Result"] = "resources"
        self.assertEqual(self.run_cli("status", "assistant")["startup"]["failure_stage"], "resources")

        preflight = self.model.show(["ExecStartPre"]).decode().split("ExecStartPre=", 1)[1].splitlines()[0]
        self.model.overrides.update(Result="exit-code",
            ExecStartPre=preflight.rsplit(" ; code=", 1)[0] + " ; code=exited ; status=78 }")
        self.assertEqual(self.report()["last_exit"], "preflight")
        self.assertEqual(self.run_cli("status", "assistant")["startup"]["failure_stage"], "limits_preflight")
        self.model.overrides["ExecStartPre"] = preflight.rsplit(" ; code=", 1)[0] + " ; code=exited ; status=81 }"
        self.assertEqual(self.report()["unavailable"], ["swap_bytes"])

    def test_upgrade_rollback_and_restart_keep_caps_while_active(self):
        self.dedicated()
        self.group(self.host)
        self.update(*OPTIONS)
        self.run_cli("start", "assistant")
        self.assertEqual(self.update("--tasks", "12", success=False)["code"], "stop_required")
        for stage in self.host.upgrade_fixture():
            self.enterContext(stage)
        for command in (("worker", "upgrade"), ("worker", "rollback"), ("restart",)):
            result = self.run_cli(*command, "assistant")
            self.assertEqual(result["identity"], self.created["identity"])
            self.assertEqual(result["resource_limits"]["enforcement"], "verified")
            self.assertEqual(self.report()["requested"], VALUES)
            self.assertIn(b"MemoryMax=536870912", self.model.loaded_definition)

    def test_rollback_availability_tracks_limits_for_a_retained_exec_worker(self):
        self.dedicated()
        for stage in self.host.upgrade_fixture():
            self.enterContext(stage)
        self.run_cli("worker", "upgrade", "assistant")
        # Model an upgrade from the earliest service type. The installed
        # worker is unchanged and the retained service has unbounded retries.
        path = self.host.bindings.root / "assistant.deployment.json"
        record = read_json(path)
        record["previous"]["worker"] = {"legacy": "exec"}
        write_json(path, record)

        def available():
            return self.run_cli("status", "assistant")["deployment"]["worker_rollback_available"]

        self.assertTrue(available())
        self.update("--tasks", "64")
        self.model.effects.clear()
        self.host.requests.clear()
        self.assertFalse(available())
        error = self.run_cli("worker", "rollback", "assistant", success=False)
        self.assertEqual(error["code"], "limits_required")
        self.assertFalse(self.model.effects or self.host.requests)
        self.assertEqual(read_json(path), record)
        self.update("--tasks", "default")
        self.assertTrue(available())

    def test_can_set_after_adoption_stage_but_not_during_trial(self):
        adopt = test_adoption.AdoptionTests()
        self.addCleanup(adopt.doCleanups)
        adopt.setUp()
        adopt.stage()
        self.group(adopt.host)
        self.run_cli = adopt.host.call
        self.update(*OPTIONS)
        self.assertFalse(adopt.host.model.enabled or adopt.host.model.active)
        self.assertEqual(adopt.call("start", *test_adoption.START)["step"], "trial")
        self.assertEqual(self.report()["enforcement"], "verified")
        self.assertEqual(self.update("--tasks", "12", success=False)["code"], "adoption_active")
        self.assertEqual(adopt.call("finish")["step"], "complete")
        self.assertEqual(self.report()["requested"], VALUES)

    def test_failed_adoption_limit_check_keeps_the_source_excluded_and_trial_retryable(self):
        adopt = test_adoption.AdoptionTests()
        self.addCleanup(adopt.doCleanups)
        adopt.setUp()
        adopt.stage()
        self.run_cli = adopt.host.call
        self.update(*OPTIONS)
        tasks = self.group(adopt.host) / "pids.max"
        tasks.write_text("max")
        adopt.host.model.effects.clear()
        error = adopt.call("start", *test_adoption.START, success=False)
        self.assertEqual(error["code"], "limits_unverified")
        self.assertIn("Keep the source offline", error["message"])
        self.assertIn("buzz-server adopt status assistant", error["message"])
        self.assertIn("Automatic starts are off", error["message"])
        self.assertEqual(adopt.host.model.effects, ["start", "disable", "stop"])
        self.assertEqual(adopt.call("status")["step"], "starting")
        tasks.write_text("64")
        self.assertEqual(adopt.call("start", *test_adoption.START)["step"], "trial")
        self.assertFalse(adopt.host.model.enabled)

    def test_lost_maintenance_start_ack_requires_live_limits_before_commit(self):
        rollout = test_maintenance_worker.WorkerMaintenanceTests()
        self.addCleanup(rollout.doCleanups)
        rollout.setUp()
        self.run_cli = rollout.host.call
        original = rollout.host.create

        def create():
            result = original()
            self.group(rollout.host)
            self.update(*OPTIONS)
            return result

        with patch.object(rollout.host, "create", side_effect=create):
            rollout.prepare()
        control = rollout.model.control

        def lose_ack(action):
            control(action)
            if action == "start":
                raise KeyboardInterrupt

        with patch.object(rollout.model, "control", side_effect=lose_ack), self.assertRaises(KeyboardInterrupt):
            rollout.switch()
        tasks = self.parent / rollout.model.binding.service / "pids.max"
        tasks.write_text("max")
        with self.assertRaises(Error):
            rollout.switch()
        self.assertEqual(rollout.starts, 2)
        tasks.write_text("64")
        rollout.switch()
        self.assertEqual(rollout.starts, 2)
        self.assertEqual(self.report()["enforcement"], "verified")

    def test_pi_recovery_binds_limits_to_approval_restore_and_iron(self):
        recovery = test_recovery.RecoveryFlowTests()
        self.addCleanup(recovery.doCleanups)
        recovery.setUp()
        self.run_cli = recovery.host.call
        original = recovery.host.create

        def create():
            result = original()
            self.group(recovery.host)
            self.update(*OPTIONS)
            return result

        with patch.object(recovery.host, "create", side_effect=create):
            saved = recovery.backup(protected=True)
        self.assertEqual(saved["requested_limits"], VALUES)
        self.controllers.write_text("memory pids")
        refusal = recovery.call("rehearse", *recovery.dest, "--check", saved["check"], success=False)
        self.assertEqual(refusal["code"], "limits_unavailable")
        self.controllers.write_text("cpu memory pids")
        preview = recovery.call("rehearse", *recovery.dest, "--check", saved["check"])
        restore = (*recovery.dest, "--approve", preview["approval"], *test_recovery.CONNECT[3:], "--iron-authorized")
        backup = Path(saved["operator_backup"])
        approved = read_json(backup)
        write_json(backup, {k: v for k, v in approved.items() if k != "limits"})
        self.assertEqual(recovery.call("restore", *restore, success=False)["code"], "recovery_refused")
        write_json(backup, approved)
        self.assertEqual(recovery.call("restore", *restore)["step"], "restored")
        self.assertEqual(self.report()["requested"], VALUES)
        tasks = self.group(recovery.host) / "pids.max"
        tasks.write_text("max")
        recovery.host.model.effects.clear()
        error = recovery.begin(success=False)
        self.assertEqual(error["code"], "limits_unverified")
        self.assertIn("Keep all other copies offline", error["message"])
        self.assertIn("buzz-server recover status assistant", error["message"])
        self.assertIn("Automatic starts are off", error["message"])
        self.assertEqual(recovery.host.model.effects, ["start", "disable", "stop"])
        self.assertIn("recover start assistant --source-excluded", recovery.call("status")["next"])
        tasks.write_text("64")
        self.assertEqual(recovery.begin()["step"], "trial")
        self.assertEqual(self.report()["enforcement"], "verified")

    def test_pending_limits_block_exclusion_after_completed_recovery(self):
        recovery = test_recovery.RecoveryFlowTests()
        self.addCleanup(recovery.doCleanups)
        recovery.setUp()
        recovery.restored()
        recovery.signed(recovery.begin())
        recovery.finish()
        self.run_cli = recovery.host.call
        self.run_cli("stop", "assistant")
        recovery.host.model.fail = "replace"
        self.update(*OPTIONS, success=False)
        recovery.host.model.fail = None
        self.assertEqual(recovery.call("exclude", success=False)["code"], "limits_incomplete")
        self.assertEqual(recovery.call("status")["step"], "complete")
        self.update("--resume")
        self.assertEqual(self.report()["requested"], VALUES)
