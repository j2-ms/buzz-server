"""Color and spacing are additional cues. Copy lines stay machine-readable."""
import argparse
import contextlib
import io
import json
import os
import re
import shlex
import sys
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from buzz_server import cli, first_reply, terminal
from buzz_server.shared_cli import Question, Section


class Screen(io.StringIO):
    encoding = "utf-8"

    def isatty(self):
        return True


class TerminalTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, TERM="xterm-256color"))
        os.environ.pop("NO_COLOR", None)
        self.out = self.enterContext(contextlib.redirect_stdout(Screen()))
        self.err = self.enterContext(contextlib.redirect_stderr(Screen()))
        self.enterContext(patch("sys.stdin.isatty", return_value=True))

    def test_light_and_dark_terminals_leave_copy_lines_alone(self):
        line = "  buzz-server check scout"
        long_command = "  buzz-server doctor --account buzz-scout --harness pi --check-access"
        custom = "  '/home/test/login with spaces/prefix/bin/buzz-server' setup"
        for backdrop in ("0;15", "15;0"):
            for columns in (44, 80):
                with self.subTest(backdrop=backdrop, columns=columns):
                    os.environ.update(COLORFGBG=backdrop, COLUMNS=str(columns))
                    text = (f"Current check unfinished. Return to the same thread in Buzz.\n{line}\n"
                            f"{long_command}\n{custom}")
                    formatted = terminal.cue(text, "progress")
                    self.assertIn("\x1b[1;36m… Current check unfinished.", formatted)
                    self.assertIn("\x1b[0m", formatted)
                    visible = re.sub(r"\x1b\[[0-9;]*m", "", formatted)
                    for row in visible.splitlines()[:-3]:
                        self.assertLessEqual(len(row), columns)
                    self.assertEqual(formatted.splitlines()[-3:], [line, long_command, custom])

    def test_wrapped_thread_warning_has_one_mark_and_resets_before_the_command(self):
        warning = first_reply._advice(None, {"id": "hollis"}, 0, "unverified")
        prose, command = warning.split("\n")
        for width in (44, 80):
            message = terminal.cue(warning, "warning", width=width)
            highlighted, rest = message.split("\x1b[0m")
            self.assertTrue(highlighted.startswith("\x1b[1;33m! "))
            self.assertGreater(len(highlighted.splitlines()), 1)
            self.assertTrue(all(line.startswith("  ") and len(line) <= width for line in highlighted.splitlines()[1:]))
            self.assertEqual(" ".join(highlighted.removeprefix("\x1b[1;33m! ").split()), prose)
            self.assertEqual(rest, "\n" + command)
            self.assertEqual(command, "  buzz-server status hollis")
            with patch.dict(os.environ, NO_COLOR=""):
                self.assertEqual(terminal.cue(warning, "warning", width=width), terminal.wrap(warning, width=width))

    def test_plain_sender_choices_align_continuations_with_the_explanation(self):
        with patch.dict(os.environ, COLUMNS="44", TERM="dumb"):
            terminal.choices({"selected": "Owner plus the keys you enter. Enter none for just the owner.",
                              "owner-only": "Owner and all verified same-owner agents."})
        rows = self.out.getvalue().splitlines()
        self.assertEqual(rows[0].index("Owner"), rows[1].index("Enter none"))
        self.assertTrue(all(len(row) <= 44 for row in rows))

    def test_guides_start_at_the_shell_prompt_and_keep_gaps_between_steps(self):
        for stage, heading in (("new", "Over to Buzz."), ("resumed", "Continue checking")):
            with self.subTest(stage=stage), terminal.session(verbose=False):
                self.out.seek(0)
                self.out.truncate()
                first_reply._handoff("hollis", None, {"code": "honey-" + "d" * 16, "identity": "ab" * 32}, stage, False)
                self.assertTrue(self.out.getvalue().startswith("\x1b[1m" + heading))
                if stage == "new":
                    self.assertIn("\n\n\x1b[1;36mSend one mention", self.out.getvalue())
                    self.assertIn("ab" * 32, self.out.getvalue().splitlines())
                    self.assertIn("Reply with just honey-" + "d" * 16, self.out.getvalue().splitlines())

    def test_verbose_status_sections_current_failures_and_plain_copy_lines(self):
        worker = {"version": "1.0.0", "tools": {"buzz": {"version": "0.5.30"}}}
        unknown = {"observed_at": None, "stale": False, "outcome": "unknown"}
        signals = {"worker": {**unknown, "outcome": "ready", "observed_at": 12},
                   "relay": {**unknown, "outcome": "refused", "observed_at": 13},
                   "harness": {**unknown, "outcome": "authorization_failed", "observed_at": 10, "stale": True},
                   "reply": {**unknown, "outcome": "signed_reply", "observed_at": 11, "stale": True}}
        data = {"id": "hollis", "identity": "ab" * 32, "desired": "running", "service_state": "active",
                "service_account": {"name": "buzz-hollis"}, "runtime_started": True, "check_pending": True,
                "buzz_response_verified": False, "diagnostics": signals,
                "startup": {"profile": "confirmed", "failure_stage": None, "retry": None},
                "deployment": {"selected_worker": worker, "running_worker": worker, "prompt_revision": "cf" * 16},
                "configuration": {"harness": "pi", "sender_policy": {"mode": "selected", "allowlist_count": 1},
                                  "memory_enabled": False, "session_policy": "thread"}}
        for columns in (44, 80):
            with self.subTest(columns=columns), patch.dict(os.environ, COLUMNS=str(columns)):
                for operation in ("status", "show"):
                    text = cli.render(operation, data, verbose=True)
                    for name in ("Service", "Worker observations", "Buzz reply", "Identity and access",
                                 "Worker versions", "Instructions and sessions"):
                        self.assertIn(f"\n\n\x1b[1;36m{name}\x1b[0m\n", text)
                    self.assertIn("\x1b[1;32mWorker: ready", text)
                    self.assertIn("\x1b[1;33m! Relay: refused", text)
                    self.assertNotIn("! Harness:", text)
                    self.assertIn("\x1b[1;33m! Pi can run", text)
                    self.assertNotIn("✓", text)
                    self.assertLess(text.index("Current check unfinished"), text.index("Previous check"))
                    self.assertIn(data["identity"], text.splitlines())
                    for command in ("check", "senders"):
                        self.assertIn(f"  buzz-server {command} hollis", text.splitlines())
                    visible = re.sub(r"\x1b\[[0-9;]*m", "", text)
                    for line in visible.splitlines():
                        if line != data["identity"]:
                            self.assertLessEqual(len(line), columns, line)
                for settings in ({"NO_COLOR": ""}, {"TERM": "dumb"}):
                    with patch.dict(os.environ, settings):
                        plain = cli.render("status", data, verbose=True)
                        self.assertNotIn("\x1b", plain)
                        self.assertIn("\n\nIdentity and access\n", plain)
                        self.assertIn("  buzz-server senders hollis", plain.splitlines())
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertNotIn("\x1b", cli.render("status", data, verbose=True))

    def test_failed_unit_after_a_stop_does_not_suggest_starting_during_a_sender_edit(self):
        unknown = {"observed_at": None, "stale": True, "outcome": "unknown"}
        data = {"id": "hollis", "identity": "ab" * 32, "desired": "stopped", "service_state": "failed",
                "service_account": {"name": "buzz-hollis"}, "runtime_started": False, "senders_pending": True,
                "diagnostics": dict.fromkeys(("worker", "relay", "harness", "reply"), unknown),
                "buzz_response_verified": False, "startup": {"profile": "unconfirmed", "retry": "ended",
                                                            "failure_stage": "profile_refused"},
                "configuration": {"harness": "pi", "sender_policy": None,
                                  "memory_enabled": False, "session_policy": "thread"}}
        for command in ("status", "show"):
            text = cli.render(command, data, verbose=True)
            self.assertIn("Previous startup failure [profile_refused]", text)
            self.assertNotIn("! Startup", text)
            self.assertEqual([s for s in text.splitlines() if s.startswith("  buzz-server ")],
                             ["  buzz-server senders hollis"])
            unconfirmed = cli.render(command, {**data, "stop_unverified": True}, verbose=True)
            self.assertEqual([s for s in unconfirmed.splitlines() if s.startswith("  buzz-server ")],
                             ["  buzz-server stop hollis"])

    def test_private_reviews_keep_keys_checksums_paths_and_commands_on_their_own_lines(self):
        ident = "hollis-" + "a" * 33
        inputs = {"action": "verify", "id": ident, "purpose": "create",
                  "config_path": "/tmp/example with spaces/private/input set/config.json",
                  "profile": {"name": "Hollis", "about": "", "avatar": ""},
                  "owner": "ab" * 32, "relay_host": "relay.example.test",
                  "sender_policy": {"mode": "selected", "allowlist_count": 1},
                  "session_policy": "thread", "memory_enabled": False, "defaults": [],
                  "origin": {"kind": "local", "additions": 0}, "prompt_bytes": 10,
                  "prompt_sha256": "01" * 32, "check": "02" * 32,
                  "next": f"buzz-server create {ident} --account ACCOUNT --config 'path with spaces'"}
        login = "operator-" + "b" * 32 + "  local"
        removal = {"step": "preview", "changed": False, "host": "fixture", "account": login, "uid": 1001,
                   "id": ident, "identity": "cd" * 32, "selected": {"key": 1}, "remaining": {"key": 1},
                   "retained": ["Work files"], "outside_verification": ["Community messages"],
                   "next": f"buzz-server purge remove {ident} --confirm-key " + "cd" * 32}
        for width in (32, 44, 80):
            with self.subTest(width=width), patch.dict(os.environ, COLUMNS=str(width)):
                review = cli.render("inputs", inputs)
                self.assertIn("\x1b[1;36mPrivate instructions\x1b[0m", review)
                for field in ("id", "owner", "prompt_sha256", "check"):
                    self.assertIn(inputs[field], review.splitlines())
                for field in ("config_path", "next"):
                    self.assertIn("  " + inputs[field], review.splitlines())
                preview = cli.render("purge", removal)
                self.assertIn(ident, preview.splitlines())
                self.assertIn(login + " (UID 1001)", preview.splitlines())
                self.assertIn(removal["identity"], preview.splitlines())
                self.assertIn("  " + removal["next"], preview.splitlines())
                warning = preview.split("\x1b[1;33m! ")[-1].split("\x1b[0m")[0]
                self.assertIn("Compare the full public key with a trusted record.", " ".join(warning.split()))
        with contextlib.redirect_stdout(io.StringIO()):
            lines = cli.render("purge", removal).splitlines()
            self.assertIn("Account: " + login + " (UID 1001)", lines)
            self.assertIn("Agent: " + ident, lines)

    def test_terminal_does_not_style_literal_examples_or_profile_data(self):
        for command, data in (("charter", {"action": "example", "manifest": {"text": "a long line " * 10}}),
                              ("profile", {"profile": {"name": "untrusted\ntext"}}),
                              ("account-plan", {"changes_applied": False})):
            message = cli.render(command, data)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(message, cli.render(command, data))

    def test_quoted_recovery_paths_and_json_fallback_are_literal_at_any_width(self):
        directory = "/home/fixture/this operator's private recovery folder/a very long backup path with spaces"
        data = {"id": "hollis", "identity": "ab" * 32, "last_verified": "Stopped",
                "state": {"files": 3, "sessions": 1, "bytes": 4096}, "iron_required": False,
                "approved_snapshot": False, "agent_backup": "~/.buzz-server-recovery/" + "cd" * 16,
                "reply_event": "01" * 32, "next": "Keep the source offline."}
        for width in (44, 80):
            with self.subTest(width=width), patch.dict(os.environ, COLUMNS=str(width)):
                for step, label, name in (("saved", "operator_backup", "operator.json"),
                                          ("excluded", "proof", "excluded.json"),
                                          ("complete", "proof", "complete.json")):
                    path = directory + "/" + name
                    record = {**data, "step": step, label: path}
                    rendered = cli.render("recover", record)
                    self.assertIn(shlex.quote(path), rendered.splitlines())
                    self.assertEqual(cli.render("unformatted", record), json.dumps(record, indent=2))
        self.assertIsNone(cli.render("setup", {"message": None, "private": "SYNTHETIC-PRIVATE"}))

    def test_help_highlights_only_group_headings_and_keeps_examples_plain(self):
        parser = cli.parser()
        for width in (44, 80):
            with self.subTest(width=width), patch.dict(os.environ, COLUMNS=str(width)):
                with contextlib.redirect_stdout(Screen()) as out:
                    parser.print_help()
                formatted = out.getvalue()
                self.assertTrue(formatted.startswith("usage: buzz-server "))
                self.assertIn("\x1b[1;36mChange an agent\x1b[0m", formatted)
                self.assertEqual(re.sub(r"\x1b\[[0-9;]*m", "", formatted), parser.format_help())
                captured = io.StringIO()
                parser.print_help(file=captured)
                self.assertEqual(captured.getvalue(), parser.format_help())

    def test_subcommand_examples_keep_their_own_lines_on_screens_and_pipes(self):
        parser = cli.parser()
        for width in (44, 80):
            for path, commands in (
                (["setup"], ["setup scout --account buzz-scout", "setup scout", "status scout", "iron --help"]),
                (["senders"], ["senders scout", "--json status scout"]),
                (["update"], ["update", "update --auto on"]),
                (["fleet"], ["fleet scout", "--json fleet", "inference remind --help"]),
                (["iron", "connect"], ["iron connect scout --proxy http://10.0.0.7:8080 "
                                       "--destination api.example.org --ca /etc/iron.crt --egress-restricted"]),
                (["limits", "set"], ["limits set scout --memory 1G --swap 0 --cpu 75 --tasks 64"]),
                (["maintain", "renew"], ["maintain renew preview", "maintain renew plan", "maintain renew status"]),
                (["monitor", "setup"], ["monitor setup --host east --agent assistant=helper --kuma --webhook"]),
            ):
                with self.subTest(width=width, path=path), patch.dict(os.environ, COLUMNS=str(width)):
                    for output, settings in ((Screen(), {}), (Screen(), {"TERM": "dumb"}),
                                             (Screen(), {"NO_COLOR": ""}), (io.StringIO(), {})):
                        with (contextlib.redirect_stdout(output), patch.dict(os.environ, settings),
                              self.assertRaises(SystemExit) as completed):
                            parser.parse_args([*path, "--help"])
                        self.assertEqual(completed.exception.code, 0)
                        text = output.getvalue()
                        self.assertEqual("\x1b[1;36m" in text, output.isatty() and not settings)
                        for command in commands:
                            self.assertIn("  buzz-server " + command, text.splitlines())
        self.assertEqual(self.err.getvalue(), "")

    def test_a_typo_offers_help_for_a_known_command_without_replaying_input(self):
        for args, expected in (
            (["setpu"], "setup --help"),
            (["setup", "scout", "--acount", "SYNTHETIC-PRIVATE"], "setup --help"),
            (["inference", "conect"], "inference connect --help"),
            (["setpu\nSYNTHETIC-PRIVATE"], "--help"),
        ):
            for width in (44, 80):
                with (self.subTest(args=args, width=width), patch.dict(os.environ, COLUMNS=str(width)),
                      patch.object(cli, "execute", side_effect=AssertionError("unexpected action"))):
                    for error in (Screen(), io.StringIO()):
                        with contextlib.redirect_stderr(error):
                            self.assertEqual(cli.main(args), 1)
                        text = error.getvalue()
                        self.assertEqual("\x1b" in text, error.isatty())
                        self.assertIn("  buzz-server " + expected, text.splitlines())
                        self.assertNotIn("SYNTHETIC", text)
                    with contextlib.redirect_stderr(Screen()) as error:
                        self.assertEqual(cli.main(["--json", *args]), 1)
                    response = json.loads(error.getvalue())
                    self.assertEqual((response["schema_version"], response["ok"], response["operation"],
                                      response["error"]["code"]), (1, False, "unknown", "usage"))
                    self.assertNotIn("SYNTHETIC", response["error"]["message"])
                    self.assertNotIn("\x1b", response["error"]["message"])
        self.assertEqual(self.out.getvalue(), "")

    def test_every_help_example_parses_without_dispatch(self):
        root = cli.parser()
        parsers = [root]
        while parsers:
            current = parsers.pop()
            for action in current._actions:
                if isinstance(action, argparse._SubParsersAction):
                    parsers.extend(action.choices.values())
            for example in current.examples:
                with self.subTest(command=example.literal):
                    name, *args = shlex.split(example.literal)
                    self.assertEqual(name, "buzz-server")
                    if "--help" in args:
                        with self.assertRaises(SystemExit) as help_exit:
                            root.parse_args(args)
                        self.assertEqual(help_exit.exception.code, 0)
                    else:
                        self.assertTrue(root.parse_args(args).operation)

    def test_explicit_copy_rows_do_not_need_a_known_prefix_or_shape(self):
        command = "inspect --path 'a fictional folder/with  two spaces/and a long tail'"
        value = "a public value with   spaces and a very long suffix"
        with patch.dict(os.environ, COLUMNS="44"):
            report = terminal.Report("Check the public values")
            report.command(command)
            report.field("Literal", value, literal=True)
            report.step("Read the guide", "https://example.test/\u202eunsafe")
            report.command("inspect\nchanged")
            report.line("unsafe\x1b[2J", literal=True)
            lines = str(report).splitlines()
            self.assertIn("  " + command, lines)
            self.assertIn(value, lines)
            self.assertEqual(str(report).count("[unsafe value omitted]"), 3)
            self.assertNotIn("changed", str(report))
            self.assertNotIn("\x1b[2J", str(report))

    def test_permission_recovery_preserves_the_quoted_path_without_decoration(self):
        path = Path("/home/Example operator's directory/with  two spaces/.local/bin")
        error = cli.release.UserBinPermissions(path, SimpleNamespace(st_dev=1, st_ino=2, st_mode=0o775))
        for width in (44, 80):
            with (self.subTest(width=width), patch.dict(os.environ, COLUMNS=str(width)),
                  patch.object(cli, "execute", side_effect=error), contextlib.redirect_stderr(Screen()) as err):
                self.assertEqual(cli.main(["install", "--prefix", "/unused"]), 1)
                self.assertIn("  chmod g-w,o-w -- " + shlex.quote(str(path)), err.getvalue().splitlines())

    def test_an_interrupted_start_review_never_approves(self):
        question = Question(Section(text="Publish the profile for scout."), "Start scout?", "leave scout stopped")
        for fragment in (b"", b"y", b"yes", b"yes\r", b"yes\x00\n", b"yes\nno\n"):
            with (self.subTest(fragment=fragment), patch.object(terminal, "_decision_line", return_value=fragment),
                  self.assertRaises(KeyboardInterrupt)):
                terminal.review(question)
        with patch.object(terminal, "_decision_line", side_effect=[b"SYNTHETIC-PRIVATE\n", b"\n"]):
            self.assertFalse(terminal.review(question))
        self.assertNotIn("SYNTHETIC", self.out.getvalue())
        self.assertIn("Press Enter to leave scout stopped.", self.out.getvalue())
        self.assertIn("Enter y for yes or n for no.", self.out.getvalue())
        with (patch.object(sys.stdin, "isatty", return_value=False),
              patch.object(terminal, "_decision_line", side_effect=AssertionError("unexpected read")),
              self.assertRaises(cli.Error) as declined):
            terminal.review(question)
        self.assertEqual(declined.exception.code, "interactive_required")

    def test_approved_setup_in_a_narrow_terminal_returns_to_the_same_agent(self):
        ident = "scout-" + "a" * 34
        with patch.dict(os.environ, COLUMNS="44"):
            for phase, state in (("creating", "Approved setup paused"), ("connect", "saved and stopped"),
                                 ("admit", "saved and stopped")):
                report = cli.render("setup", {"message": terminal.paused(ident, phase)})
                self.assertIn(state, " ".join(re.sub(r"\x1b\[[0-9;]*m", "", report).split()))
                self.assertEqual(report.splitlines()[-1], "  buzz-server setup " + ident)
                self.assertNotIn("buzz-server start", report)

    def test_doctor_and_limits_emphasize_the_warning_and_preserve_the_next_command(self):
        doctor = {"service_account": {"name": "buzz-hollis"},
                  "pi": {"pi": "1.10.0", "pi_acp": "0.0.36", "node": "24.10.0",
                         "checks": {}, "account_access_checked": False}}
        limits = {"id": "hollis", "service_state": "active",
                  "resource_limits": {"requested": {"tasks": 16}, "unit": {"tasks": 32},
                                      "effective": {"tasks": 32}, "unavailable": [],
                                      "enforcement": "mismatch", "last_exit": None}}
        for width in (44, 80):
            with self.subTest(width=width), patch.dict(os.environ, COLUMNS=str(width)):
                report = cli.render("doctor", doctor, verbose=True)
                self.assertIn("\x1b[1;33m! Pi can run shell commands", report)
                self.assertIn("sandbox.\x1b[0m", report)
                self.assertIn("  buzz-server doctor --account buzz-hollis --harness pi --check-access",
                              report.splitlines())
                table = cli.render("limits", limits)
                self.assertIn("\x1b[1;36m        Requested", table)
                self.assertIn("\x1b[1;33m! Resource limits differ", table)
                self.assertIn("  buzz-server stop hollis", table.splitlines())

    def test_source_review_identifies_unsupported_sender_modes_and_never_wraps_a_key(self):
        data = {"step": "inspect", "id": "hollis", "blocked": ["sender_policy"], "identity": "cd" * 32,
                "source_harness": "pi", "subscription": "mentions", "session_policy": "thread",
                "memory_enabled": False, "sender_policy": {"mode": "nobody", "allowlist_count": 0},
                "evidence": {"sender_policy": "unsupported"}, "extra_rules": [],
                "declarations": {"state": "unknown"}, "signature_verified": False,
                "grant_metadata": "absent", "prepared": False, "source_checked": False,
                "next": "Review the source privately."}
        with patch.dict(os.environ, COLUMNS="44"):
            report = cli.render("adopt", data)
            self.assertIn("\x1b[1;33m! hollis", report)
            self.assertIn(data["identity"], report.splitlines())
            self.assertIn("nobody", report)
            self.assertIn("\x1b[1;36mLaunch evidence\x1b[0m", report)
            self.assertIn("\x1b[1mUnsupported:\x1b[0m sender policy", report)
            value = "a long unit declaration with spaces that would wrap in an ordinary paragraph"
            data["declarations"] = {"state": "observed", "environment": {"EXAMPLE": value}, "unset": ["EXAMPLE"]}
            lines = cli.render("adopt", data).splitlines()
            self.assertIn("  EXAMPLE=" + value, lines)
            self.assertIn("    Also listed in UnsetEnvironment", lines)

    def test_long_sign_in_rows_and_recovery_instructions_keep_actions_together(self):
        from buzz_server import recovery_cli
        ident = "hollis-" + "a" * 33
        agent = {"id": ident, "identity": "ab" * 32, "account": "buzz-" + "a" * 27, "step": "exited",
                 "prior": "running", "service": "stopped", "harness": "goose", "deadline": "2027-01-01T12:00:00Z",
                 "reason": None, "restart_available": True}
        plan = {"action": "renew", "step": "status", "plan": "ab" * 10, "through": "2027-01-02",
                "agents": [agent], "done": 0, "total": 1}
        challenge = "reply-" + "ab" * 16
        action = recovery_cli.next_action({"id": "hollis", "step": "trial", "challenge": challenge,
                                           "iron_required": True, "invocation": "cd" * 16})
        for width in (32, 44, 80):
            with self.subTest(width=width), patch.dict(os.environ, COLUMNS=str(width)):
                text = cli.render("maintain", plan)
                self.assertIn(ident, text.splitlines())
                self.assertIn(agent["account"], text.splitlines())
                self.assertIn("\x1b[1msetup exited\x1b[0m", text.splitlines())
                self.assertIn(agent["identity"], text.splitlines())
                self.assertIn("  buzz-server maintain renew confirm " + plan["plan"] +
                              f" {ident} --verified --next YYYY-MM-DD", text.splitlines())
                for line in action.splitlines():
                    if line.startswith("  "):
                        self.assertIn(line, terminal.wrap(action).splitlines())
                owner_command = f"  buzz messages send --mention {agent['identity']} --content '{challenge}'"
                self.assertEqual(terminal.cue(owner_command, "warning"), owner_command)
                preview = cli.render("monitor", {"action": "enable", "timer": "active"})
                self.assertIn("  buzz-server monitor status", preview.splitlines())
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertIn("Account: " + agent["account"], cli.render("maintain", plan).splitlines())
            agent["account"] = None
            self.assertIn("Account: operator login", cli.render("maintain", plan).splitlines())

    def test_stderr_notices_keep_prompts_and_copy_lines_on_their_stream(self):
        terminal.notice("Apply this change? [y/N]", kind="question")
        self.assertEqual(self.err.getvalue(), "\x1b[1m? Apply this change? [y/N]\x1b[0m ")
        terminal.notice("Retry with\n  buzz-server update", kind="warning")
        self.assertTrue(self.err.getvalue().endswith("\x1b[1;33m! Retry with\x1b[0m\n  buzz-server update\n"))
        self.assertEqual(self.out.getvalue(), "")
        with contextlib.redirect_stderr(io.StringIO()) as capture:
            terminal.notice("Keep this original line." * 5)
            terminal.progress("An interactive progress update.")
        self.assertEqual(capture.getvalue(), "Keep this original line." * 5 + "\n")

    def test_distinct_progress_success_warning_error_and_question_with_ascii_fallback(self):
        terminal.progress("Found your signed mention.", kind="success")
        terminal.progress("No reply yet.")
        self.assertIn("\x1b[1;32m✓ Found your signed mention.", self.err.getvalue())
        self.assertIn("\x1b[1;36m… No reply yet.", self.err.getvalue())
        self.assertEqual(self.out.getvalue(), "")
        terminal.say("No settings changed.", kind="warning")
        self.assertIn("\x1b[1;33m! No settings changed.", self.out.getvalue())
        self.assertIn("\x1b[1;31m× Error", terminal.cue("Error", "error"))
        with patch.object(terminal, "_decision_line", return_value=b"\n") as answer:
            self.assertFalse(terminal.confirm("Continue?"))
        answer.assert_called_once_with()
        self.assertIn("\n\x1b[1m? Continue? [y/N]", self.out.getvalue())
        with patch.dict(os.environ, TERM="linux"):
            self.assertIn("+ Completed", terminal.cue("Completed", "success"))
        self.out.encoding = "ascii"
        self.assertIn("+ Completed", terminal.cue("Completed", "success"))
        self.assertIn("... Waiting", terminal.cue("Waiting", "progress"))

    def test_recent_failures_take_priority_over_progress_or_a_local_start(self):
        offline = {"outcome": "refused", "stale": False}
        unknown = {"outcome": "unknown", "stale": False}
        result = {"service_state": "active", "desired": "running", "runtime_started": True,
                  "diagnostics": {"relay": offline, "harness": unknown}}
        self.assertEqual(cli.result_kind("start", result), "warning")
        self.assertEqual(cli.result_kind("status", {**result, "check_pending": True}), "warning")
        offline["stale"] = True
        self.assertEqual(cli.result_kind("start", result), "success")
        self.assertEqual(cli.result_kind("status", {**result, "check_pending": True}), "progress")

    def test_log_pipe_json_no_color_and_dumb_terminals_are_plain(self):
        self.assertEqual(terminal.cue("Waiting", "progress", stream=io.StringIO()), "Waiting")
        self.assertEqual(cli.main(["--json", "version"]), 0)
        with patch.object(cli, "execute", return_value={"events": [{"time": 1, "event": "worker_starting"}]}):
            self.assertEqual(cli.main(["logs", "scout"]), 0)
        self.assertIn("1 worker_starting", self.out.getvalue().splitlines())
        self.assertNotIn("\x1b", self.out.getvalue() + self.err.getvalue())
        for settings in ({"NO_COLOR": ""}, {"NO_COLOR": "1"}, {"TERM": "dumb"}, {"TERM": ""}):
            with self.subTest(settings=settings), patch.dict(os.environ, settings):
                for kind in terminal.TONES:
                    self.assertEqual(terminal.cue("Plain words", kind), "Plain words")
                terminal.progress("Checking")
                self.assertNotIn("\x1b", self.err.getvalue())
