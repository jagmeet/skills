import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "plugins/cache-keepalive/skills/cache-keepalive/scripts/keepalive.py"
SESSION = "test-session"


def stamp(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")


def line(obj):
    return json.dumps(obj, separators=(",", ":"))


class KeepAliveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_PID", "CLAUDE_CODE_SESSION_ID")}
        self.env["CLAUDE_CONFIG_DIR"] = str(self.dir)
        self.env["CLAUDE_KEEPALIVE_DIR"] = str(self.dir / "keepalive")
        self.transcript = self.dir / "transcript.jsonl"

    def tearDown(self):
        self.tmp.cleanup()

    def write_transcript(self, refreshed_ago, ttl="1h", separators=(",", ":")):
        ts = stamp(time.time() - refreshed_ago)
        self.transcript.write_text("\n".join([
            line({"type": "user", "timestamp": ts}),
            json.dumps({"type": "api-request", "querySource": "repl_main_thread", "timestamp": ts,
                        "system": [{"cache_control": {"type": "ephemeral", "ttl": ttl}}]}, separators=separators),
        ]) + "\n")

    def run_cmd(self, *args, hook_input=None):
        return subprocess.run([sys.executable, str(SCRIPT), *args], env=self.env, capture_output=True,
                              text=True, input=json.dumps(hook_input) if hook_input is not None else "",
                              timeout=20)

    def stop(self):
        return self.run_cmd("hook-stop", hook_input={"session_id": SESSION,
                                                     "transcript_path": str(self.transcript)})

    def state_file(self):
        return self.dir / "keepalive" / f"{SESSION}.json"

    def state(self):
        return json.loads(self.state_file().read_text())

    def set_state(self, **changes):
        st = self.state()
        st.update(changes)
        self.state_file().write_text(json.dumps(st))

    def arm(self, *args):
        out = self.run_cmd("arm", "--session", SESSION, *args)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout

    def test_unarmed_session_is_left_alone(self):
        self.write_transcript(refreshed_ago=3500)
        out = self.stop()
        self.assertEqual(out.returncode, 0)
        self.assertEqual(out.stderr, "")
        self.assertFalse(self.state_file().exists())

    def test_arm_reports_the_detected_cache_lifetime(self):
        out = self.arm()
        self.assertIn("session      test-session", out)
        self.assertIn("The waiter starts when this turn ends.", out)

    def test_pings_an_idle_session_just_before_the_cache_expires(self):
        self.arm()
        self.write_transcript(refreshed_ago=3400)
        out = self.stop()
        self.assertEqual(out.returncode, 2)
        self.assertIn("Cache keep-alive ping", out.stderr)
        self.assertEqual(self.state()["idle_pings"], 1)

    def test_five_minute_cache_is_detected(self):
        self.arm()
        self.write_transcript(refreshed_ago=250, ttl="5m")
        out = self.stop()
        self.assertEqual(out.returncode, 2)

    def test_one_hour_cache_with_json_whitespace_is_detected(self):
        self.arm()
        self.write_transcript(refreshed_ago=3400, separators=(", ", ": "))
        out = self.stop()
        self.assertEqual(out.returncode, 2, out.stderr)

    def test_cache_control_without_explicit_ttl_uses_short_duration(self):
        self.arm()
        ts = stamp(time.time() - 250)
        event = {"type": "api-request", "querySource": "repl_main_thread", "timestamp": ts,
                 "system": [{"cache_control": {"type": "ephemeral"}}]}
        self.transcript.write_text(line(event) + "\n")
        out = self.stop()
        self.assertEqual(out.returncode, 2, out.stderr)

    def test_expired_cache_gets_no_ping(self):
        self.arm()
        self.write_transcript(refreshed_ago=4000)
        out = self.stop()
        self.assertEqual(out.returncode, 0)
        self.assertEqual(out.stderr, "")

    def test_user_prompt_preserves_deadline_and_expired_waiter_stops_before_due(self):
        past = time.time() - 10
        self.arm("--until", stamp(past).replace("Z", "+00:00"))
        self.set_state(idle_pings=2)
        self.run_cmd("hook-prompt", hook_input={"session_id": SESSION, "prompt": "continue"})
        self.assertAlmostEqual(self.state()["until"], past, places=4)
        self.assertEqual(self.state()["idle_pings"], 0)
        self.write_transcript(refreshed_ago=10)
        result = self.stop()
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, "")
        self.assertFalse(self.state_file().exists())

    def test_ping_cap_disarms_the_session(self):
        self.arm("--max-pings", "2")
        self.set_state(idle_pings=2)
        self.write_transcript(refreshed_ago=3400)
        out = self.stop()
        self.assertEqual(out.returncode, 0)
        self.assertFalse(self.state_file().exists())

    def test_a_real_prompt_resets_the_idle_count(self):
        self.arm()
        self.set_state(idle_pings=3)
        self.run_cmd("hook-prompt", hook_input={"session_id": SESSION, "prompt": "continue"})
        self.assertEqual(self.state()["idle_pings"], 0)

    def test_answering_a_ping_does_not_reset_the_idle_count(self):
        self.arm()
        self.set_state(idle_pings=3, last_ping_at=time.time())
        self.run_cmd("hook-prompt", hook_input={"session_id": SESSION, "prompt": "Cache keep-alive ping"})
        self.assertEqual(self.state()["idle_pings"], 3)

    def test_disarm_removes_the_session(self):
        self.arm()
        out = self.run_cmd("disarm", "--session", SESSION)
        self.assertEqual(out.returncode, 0)
        self.assertFalse(self.state_file().exists())


if __name__ == "__main__":
    unittest.main()
