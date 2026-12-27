"""Color and spacing are additional cues. Copy lines stay machine-readable."""
import contextlib
import io
import os
import re
import unittest
from unittest.mock import patch

from buzz_server import cli, terminal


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

    def test_distinct_progress_success_warning_error_and_question_with_ascii_fallback(self):
        terminal.progress("Found your signed mention.", kind="success")
        terminal.progress("No reply yet.")
        self.assertIn("\x1b[1;32m✓ Found your signed mention.", self.err.getvalue())
        self.assertIn("\x1b[1;36m… No reply yet.", self.err.getvalue())
        self.assertEqual(self.out.getvalue(), "")
        terminal.say("No settings changed.", kind="warning")
        self.assertIn("\x1b[1;33m! No settings changed.", self.out.getvalue())
        self.assertIn("\x1b[1;31m× Error", terminal.cue("Error", "error"))
        with patch("builtins.input", return_value="") as answer:
            self.assertFalse(terminal.confirm("Continue?"))
        answer.assert_called_once_with("")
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
