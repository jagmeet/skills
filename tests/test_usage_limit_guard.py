import contextlib
import importlib.util
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from argparse import Namespace
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "plugins/usage-limit-guard/skills/usage-limit-guard/scripts/usage_guard.py"
SESSION = "test-session"
FAKE_CLAUDE = """#!/bin/sh
[ -f "$FAKE_READING" ] && cp "$FAKE_READING" "$CLAUDE_CONFIG_DIR/.claude.json"
exit 0
"""


def reading(used, reset, fetched=None, weekly=48):
    iso = datetime.fromtimestamp(reset, timezone.utc).isoformat() if reset else None
    return json.dumps({"cachedUsageUtilization": {
        "fetchedAtMs": (time.time() if fetched is None else fetched) * 1000,
        "utilization": {"five_hour": {"utilization": round(used), "utilization_precise": used, "resets_at": iso},
                        "seven_day": {"utilization": weekly, "resets_at": iso}}}})


class GuardCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()
        self.config = self.dir / "config"
        self.config.mkdir()
        (self.dir / "bin").mkdir()
        fake = self.dir / "bin/claude"
        fake.write_text(FAKE_CLAUDE)
        fake.chmod(0o755)
        self.next_reading = self.dir / "reading.json"
        self.env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_PID", "CLAUDE_CODE_EXECPATH")}
        self.env.update(CLAUDE_CONFIG_DIR=str(self.config), CLAUDE_CODE_SESSION_ID=SESSION,
                        FAKE_READING=str(self.next_reading), PATH=f"{self.dir / 'bin'}:/usr/bin:/bin")

    def transcript(self, age, name=f"{SESSION}.jsonl"):
        path = self.config / "projects/some-project" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}\n")
        os.utime(path, (time.time() - age,) * 2)


class CommandTests(GuardCase):
    """The real script in a real process, against a fake `claude`."""

    def run_cmd(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT), *args], env=self.env,
                              capture_output=True, text=True, timeout=20)

    def start(self, *args):
        proc = subprocess.Popen([sys.executable, str(SCRIPT), *args], env=self.env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (proc.poll() is None and proc.kill(), proc.communicate()))
        state = self.config / f"usage-guard/{SESSION}.json"
        deadline = time.time() + 10
        while time.time() < deadline:
            with contextlib.suppress(OSError, ValueError):
                if json.loads(state.read_text())["pid"] == proc.pid:
                    return proc
            time.sleep(0.02)
        self.fail("guard did not start")

    def test_watch_signals_and_its_printed_commands_run(self):
        reset = time.time() + 3600
        self.next_reading.write_text(reading(95.5, reset))
        out = self.run_cmd("watch")
        self.assertEqual((out.returncode, out.stderr), (0, ""))
        self.assertIn("5-hour usage is 95.5% (weekly 48%)", out.stdout)
        self.assertIn(str(self.config / f"usage-guard/{SESSION}.md"), out.stdout)
        wait = next(line for line in out.stdout.splitlines() if " wait --reset " in line)
        argv = shlex.split(wait)
        self.assertEqual(argv[0], "python3")
        self.assertEqual(argv[argv.index("--reset") + 1], str(int(reset)))
        self.assertEqual(argv[-4:], ["--at", "95", "--resume-after", "10"])
        # The same command, once the reset and the delay are in the past, resumes at once.
        self.next_reading.write_text(reading(0, reset + 5 * 3600))
        argv[argv.index("--reset") + 1] = str(int(time.time() - 3600))
        out = self.run_cmd(*argv[2:], "--allow-sleep")
        self.assertIn("the 5-hour window has reset. Usage is 0%", out.stdout)
        self.assertIn("watch --at 95 --resume-after 10", out.stdout)

    def test_status_rejects_an_old_reading(self):
        self.next_reading.write_text(reading(40, time.time() + 60, fetched=time.time() - 3600))
        out = self.run_cmd("status")
        self.assertEqual(out.returncode, 1)
        self.assertIn("no fresh 5-hour reading", out.stdout)

    def test_status_without_plan_usage(self):
        self.next_reading.write_text("{}")
        self.assertEqual(self.run_cmd("status").returncode, 1)

    def test_arming_again_replaces_the_guard_and_disarm_stops_it(self):
        self.next_reading.write_text(reading(10, time.time() + 3600))
        first = self.start("watch")
        second = self.start("watch", "--at", "80")
        self.assertIn("stopped or replaced", first.communicate(timeout=10)[0])
        self.assertIn("signals at 80%", self.run_cmd("status").stdout)
        self.assertIn("guard stopped", self.run_cmd("disarm").stdout)
        self.assertIn("stopped or replaced", second.communicate(timeout=10)[0])
        self.assertIn("not running", self.run_cmd("status").stdout)
        self.assertIn("no guard was running", self.run_cmd("disarm").stdout)

    def test_a_recycled_pid_is_never_killed(self):
        other = subprocess.Popen(["/bin/sleep", "30"])
        self.addCleanup(lambda: (other.kill(), other.wait()))
        (self.config / "usage-guard").mkdir()
        (self.config / f"usage-guard/{SESSION}.json").write_text(json.dumps({"pid": other.pid, "phase": "watch"}))
        self.assertIn("no guard was running", self.run_cmd("disarm").stdout)
        self.assertIsNone(other.poll())

    def test_bad_thresholds_are_refused(self):
        for args in (["--at", "0"], ["--at", "101"], ["--resume-after", "-1"]):
            self.assertEqual(self.run_cmd("watch", *args).returncode, 2, args)


class LoopTests(GuardCase):
    """The waiting logic, on a fake clock."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(os.environ, self.env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        spec = importlib.util.spec_from_file_location("usage_guard", SCRIPT)
        self.guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.guard)
        self.now = self.start = time.time()
        self.naps = []

        def sleep(seconds):
            self.assertGreater(seconds, 0)
            self.naps.append(seconds)
            self.now += seconds
            self.assertLess(len(self.naps), 5000, "the guard never finished")

        self.guard.time = mock.Mock(time=lambda: self.now, sleep=sleep)

    def usage(self, used, reset_in=3600):
        return self.guard.Usage(used, self.now + reset_in, 48, self.now)

    def run_loop(self, name, readings, **args):
        """Feed readings in order (the last repeats); return the exit code and output."""
        feed = iter(readings)
        last = [None]

        def read():
            last[0] = next(feed, last[0])
            return last[0]() if callable(last[0]) else last[0]

        out = io.StringIO()
        with mock.patch.object(self.guard, "read_usage", read), contextlib.redirect_stdout(out):
            code = getattr(self.guard, f"cmd_{name}")(
                Namespace(**{"at": 95, "resume_after": 10, "allow_sleep": True, **args}))
        return code, out.getvalue()

    def test_polls_faster_near_the_threshold(self):
        code, out = self.run_loop("watch", [self.usage(u) for u in (10, 85, 91, 94.5, 95)])
        self.assertEqual(code, 0)
        self.assertEqual(self.naps, [600, 300, 120, 60])
        self.assertIn("5-hour usage is 95%", out)

    def test_a_reset_while_watching_keeps_watching(self):
        _, out = self.run_loop("watch", [self.usage(94), self.usage(0), self.usage(96)])
        self.assertIn("5-hour usage is 96%", out)

    def test_an_idle_session_is_not_woken_until_it_is_active(self):
        self.transcript(age=3600)
        turns = iter([False, False, True])
        real = self.guard.session_active
        self.assertFalse(real())
        with mock.patch.object(self.guard, "session_active", lambda: next(turns)):
            _, out = self.run_loop("watch", [self.usage(97)])
        self.assertEqual(self.naps, [60, 60])
        self.assertIn("USAGE GUARD", out)

    def test_a_working_subagent_counts_as_active(self):
        self.transcript(age=3600)
        self.transcript(age=5, name=f"{SESSION}/subagents/agent-1.jsonl")
        self.assertTrue(self.guard.session_active())

    def test_lost_readings_end_the_watch_loudly(self):
        code, out = self.run_loop("watch", [None])
        self.assertEqual(code, 1)
        self.assertIn("NOT being watched", out)

    def test_a_few_lost_readings_are_ridden_out(self):
        code, out = self.run_loop("watch", [None] * 9 + [self.usage(20)] + [None] * 9 + [self.usage(95)])
        self.assertEqual(code, 0)
        self.assertIn("5-hour usage is 95%", out)

    def test_waits_for_the_reset_plus_the_delay(self):
        reset = self.start + 7200
        _, out = self.run_loop("wait", [lambda: self.usage(96 if self.now < reset else 0)], reset=reset)
        self.assertAlmostEqual(self.now, reset + 600, delta=1)
        self.assertIn("window has reset", out)
        self.assertNotIn("planned", out)

    def test_an_early_reset_brings_the_resume_forward(self):
        early = self.start + 3000
        _, out = self.run_loop("wait", [lambda: self.usage(96 if self.now < early else 2)],
                               reset=self.start + 4 * 3600)
        # Noticed within one 10-minute check, then the usual 10-minute delay.
        self.assertGreaterEqual(self.now, early + 600)
        self.assertLessEqual(self.now, early + 1230)
        self.assertIn("The limit reset early", out)

    def test_an_early_window_used_up_during_the_delay_waits_for_its_reset(self):
        second = self.start + 5 * 3600
        used = iter([2])
        _, out = self.run_loop("wait", [lambda: self.guard.Usage(
            next(used, 99 if self.now < second else 0), second, 48, self.now)], reset=self.start + 4 * 3600)
        self.assertAlmostEqual(self.now, second + 600, delta=1)
        self.assertIn("used 99% of a newer window", out)

    def test_lost_readings_during_the_pause_change_nothing(self):
        reset = self.start + 7200
        self.run_loop("wait", [lambda: None if self.now < reset else self.usage(0)], reset=reset)
        self.assertAlmostEqual(self.now, reset + 600, delta=1)

    def test_a_late_resume_says_why(self):
        _, out = self.run_loop("wait", [self.usage(0)], reset=self.start - 7200)
        self.assertIn("later than the planned", out)

    def test_waits_again_when_the_new_window_is_already_used_up(self):
        reset = self.start + 60
        second = reset + 5 * 3600
        full = self.guard.Usage(99, second, 48, self.now)
        _, out = self.run_loop("wait", [lambda: full if self.now < second else self.usage(3)], reset=reset)
        self.assertAlmostEqual(self.now, second + 600, delta=1)
        self.assertIn("used 99% of a newer window", out)

    def test_finds_a_guard_without_ps(self):
        proc = self.dir / "proc"
        (proc / "42").mkdir(parents=True)
        (proc / "42/cmdline").write_bytes(b"python3\0/x/usage_guard.py\0watch\0")
        with mock.patch.object(self.guard, "PROC", proc):
            self.assertIn("usage_guard.py watch", self.guard.process_command(42))
            self.assertEqual(self.guard.process_command(43), "")

    def test_resumes_even_when_usage_cannot_be_read(self):
        code, out = self.run_loop("wait", [None], reset=self.start - 3600)
        self.assertEqual(code, 0)
        self.assertIn("could not be read", out)

    def test_ends_with_the_session(self):
        with mock.patch.object(self.guard, "session_alive", lambda: False):
            for name in ("watch", "wait"):
                self.assertEqual(self.run_loop(name, [self.usage(99)], reset=self.start), (0, ""))


if __name__ == "__main__":
    unittest.main()
