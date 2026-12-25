#!/usr/bin/env python3
"""Checkpoint a Claude Code session before the 5-hour usage limit, then resume it after the reset.

Commands:
  status   Show the current usage and whether this session has a guard.
  watch    Block until 5-hour usage reaches --at, then print checkpoint instructions.
  wait     Block until --reset plus --resume-after minutes, then print resume instructions.
           Checks usage meanwhile, so an early reset brings the resume forward.
  disarm   Stop this session's guard.

Run `watch` and `wait` as background tasks: their exit is what wakes the session.
State lives in <claude config dir>/usage-guard/.
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

CONFIG_DIR = os.environ.get("CLAUDE_CONFIG_DIR")
CLAUDE_DIR = Path(CONFIG_DIR or Path.home() / ".claude")
CLAUDE_JSON = Path(CONFIG_DIR or Path.home()) / ".claude.json"
STATE_DIR = CLAUDE_DIR / "usage-guard"
SESSION = os.environ.get("CLAUDE_CODE_SESSION_ID") or "no-session"

DEFAULT_AT = 95
DEFAULT_RESUME_AFTER = 10
MIN_POLL = 60          # Claude Code reuses a reading for about a minute
MAX_POLL = 600
SEC_PER_POINT = 30     # allows for usage climbing 2 points a minute
STALE_AFTER = 600
MAX_MISSES = 10
ACTIVE_WITHIN = 300
PROC = Path("/proc")


class Usage(NamedTuple):
    used: float
    reset: float | None
    weekly: float | None
    at: float


# ---------- readings ----------

def parse_time(value: str | None) -> float | None:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() if value else None


def read_usage() -> Usage | None:
    """Refresh and return plan usage, or None when there is no fresh reading.

    `claude -p /usage` makes no model call. It refreshes the reading kept in
    .claude.json. When it cannot reach the server it shows the old reading
    without saying so, so freshness is judged by fetchedAtMs.
    """
    exe = shutil.which("claude") or os.environ.get("CLAUDE_CODE_EXECPATH")
    if not exe:
        return None
    try:
        subprocess.run([exe, "--safe-mode", "--no-session-persistence", "-p", "/usage"],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=60)
        cached = json.loads(CLAUDE_JSON.read_text())["cachedUsageUtilization"]
        fetched = cached["fetchedAtMs"] / 1000
        five = cached["utilization"]["five_hour"]
        week = cached["utilization"].get("seven_day") or {}
        used = five.get("utilization_precise")
        usage = Usage(float(five["utilization"] if used is None else used),
                      parse_time(five.get("resets_at")), week.get("utilization"), fetched)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.TimeoutExpired):
        return None
    return usage if time.time() - fetched < STALE_AFTER else None


# ---------- session ----------

def session_alive() -> bool:
    """False once Claude Code has exited, so no guard outlives its session."""
    pid = os.environ.get("CLAUDE_PID", "")
    if not pid.isdigit():
        return True
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def session_active() -> bool:
    """True while the session or its subagents are writing transcripts.

    Usage is shared by every session on the account. Waking an idle one to
    checkpoint nothing would re-read its whole context just before the limit.
    """
    files = [path for transcript in (CLAUDE_DIR / "projects").glob(f"*/{SESSION}.jsonl")
             for path in (transcript, *transcript.with_suffix("").glob("subagents/**/*.jsonl"))]
    if not files:
        return True
    return time.time() - max(path.stat().st_mtime for path in files) < ACTIVE_WITHIN


def state_path() -> Path:
    return STATE_DIR / f"{SESSION}.json"


def process_command(pid: int) -> str:
    """The command line of a process, or an empty string when it is not running."""
    if PROC.is_dir():  # Linux; minimal containers have no ps
        try:
            return (PROC / str(pid) / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
        except OSError:
            return ""
    return subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True).stdout


def load_state() -> dict | None:
    """This session's guard, or None when it is not running."""
    try:
        state = json.loads(state_path().read_text())
        running = process_command(state["pid"])
    except (OSError, ValueError, KeyError):
        return None
    return state if Path(__file__).name in running else None


def save_state(**fields) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    state_path().write_text(json.dumps({"pid": os.getpid(), **fields}))


def stop_guard() -> bool:
    state = load_state()
    if not state or state["pid"] == os.getpid():
        return False
    try:
        os.kill(state["pid"], signal.SIGTERM)
    except ProcessLookupError:
        return False
    return True


def on_term(_signum, _frame) -> None:
    print("USAGE GUARD: stopped or replaced by a newer guard. Nothing to do.", flush=True)
    os._exit(0)


# ---------- messages ----------

def clock(ts: float | None) -> str:
    if ts is None:
        return "an unknown time"
    when = datetime.fromtimestamp(ts)
    text = when.strftime("%I:%M %p").lstrip("0")
    return text if when.date() == datetime.now().date() else f"{text} on {when:%b} {when.day}"


def figures(usage: Usage) -> str:
    weekly = "" if usage.weekly is None else f" (weekly {usage.weekly:g}%)"
    return f"{usage.used:g}%{weekly} as of {clock(usage.at)}"


def command(name: str, args, *extra: str) -> str:
    parts = ["python3", str(Path(__file__).resolve()), name, *extra,
             "--at", f"{args.at:g}", "--resume-after", f"{args.resume_after:g}"]
    if args.allow_sleep:
        parts.append("--allow-sleep")
    return shlex.join(parts)


def checkpoint_message(usage: Usage, args) -> str:
    # Without a reported reset time, one full window from now is the latest it can be.
    reset = usage.reset or time.time() + 5 * 3600
    resume = clock(reset + args.resume_after * 60)
    return f"""USAGE GUARD: 5-hour usage is {figures(usage)}. The window resets at {clock(reset)}.

If that reset time has already passed, do not pause: re-arm (last line) and carry on.
If no work is in progress, do not pause: tell the user the figure in one line and stop.

Otherwise checkpoint now, while there is usage left:
1. Start nothing new. Let a subagent finish if it is nearly done; otherwise stop it and note what is left.
2. Leave files in a consistent state. Commit only if you already have permission to commit.
3. Write a resume note that a fresh session could work from: the goal, what is done, the exact next
   step, uncommitted files and background jobs still running. Use the project's own status or handoff
   file if it has one, otherwise {STATE_DIR / (SESSION + ".md")}
4. Move any loop or scheduled task of yours that would fire before {resume}.
5. Run this with Bash run_in_background, description "Usage guard: read the output and follow it":
   {command("wait", args, "--reset", str(int(reset)))}
6. Tell the user what is saved, and that work resumes at {resume} if this session stays open: earlier if
   the limit resets early, later if other sessions use up the new window. End the turn.

Re-arm: {command("watch", args)}"""


def resume_message(usage: Usage | None, args, moved: str = "") -> str:
    now = f"Usage is {figures(usage)}." if usage else "The new usage figure could not be read."
    if moved:
        now += f"\n{moved} Tell the user in one line."
    return f"""USAGE GUARD: the 5-hour window has reset. {now}

1. Re-arm with Bash run_in_background, description "Usage guard: read the output and follow it":
   {command("watch", args)}
2. If work is still paused, read your resume note (the project's file, or {STATE_DIR / (SESSION + ".md")}),
   check it against the actual state of the files and jobs, and continue from the next step under the
   same permissions as before. If work already continued, carry on from where it is."""


NO_READING = """USAGE GUARD: stopped, because usage could not be read {misses} times in a row. The limit is NOT being watched.
Tell the user. Run `status` to see whether readings work again before re-arming."""


# ---------- commands ----------

def cmd_status(_args) -> int:
    state = load_state()
    if not state:
        print("guard  not running in this session")
    elif state["phase"] == "watch":
        print(f"guard  watching, signals at {state['at']:g}%, resumes {state['resume_after']:g} min after the reset")
    else:
        print(f"guard  paused, resumes at {clock(state['due'])}")
    usage = read_usage()
    if not usage:
        print("usage  no fresh 5-hour reading (offline, signed out, or not a subscription plan)")
        return 1
    print(f"usage  {figures(usage)}, resets at {clock(usage.reset)}")
    return 0


def cmd_watch(args) -> int:
    stop_guard()
    save_state(phase="watch", at=args.at, resume_after=args.resume_after)
    misses = 0
    while session_alive():
        usage = read_usage()
        if usage is None:
            misses += 1
            if misses >= MAX_MISSES:
                print(NO_READING.format(misses=misses))
                return 1
            time.sleep(MIN_POLL)
            continue
        misses = 0
        if usage.used >= args.at and session_active():
            print(checkpoint_message(usage, args))
            return 0
        time.sleep(min(MAX_POLL, max(MIN_POLL, (args.at - usage.used) * SEC_PER_POINT)))
    return 0


def cmd_wait(args) -> int:
    stop_guard()
    if not args.allow_sleep and shutil.which("caffeinate"):
        # A sleeping Mac would miss the resume time. -w ends this with the guard.
        subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())])
    delay = args.resume_after * 60
    planned = due = args.reset + delay
    next_check = time.time() + MAX_POLL
    moved = ""
    misses = 0
    save_state(phase="wait", due=due)
    while session_alive():
        now = time.time()
        if now < due:
            if now >= next_check:
                next_check = now + MAX_POLL
                usage = read_usage()
                # Usage only falls when the window resets, so this one reset early.
                if usage and usage.used < args.at and now + delay < due - 60:
                    due = now + delay
                    moved = f"The limit reset early: the resume was planned for {clock(planned)}."
                    save_state(phase="wait", due=due)
                continue
            time.sleep(min(30, due - now))  # short naps, so a wake from sleep is noticed
            continue
        usage = read_usage()
        if usage and usage.used < args.at:
            if not moved and now - planned > MAX_POLL:
                moved = (f"This is later than the planned {clock(planned)}: the computer was asleep, "
                         "or usage could not be read.")
            print(resume_message(usage, args, moved))
            return 0
        if usage and usage.reset and usage.reset > time.time():
            due = usage.reset + delay
            moved = (f"The resume was planned for {clock(planned)}, but at {clock(now)} other sessions had already "
                     f"used {usage.used:g}% of a newer window, which ran until {clock(usage.reset)}.")
            save_state(phase="wait", due=due)
            continue
        misses += 1
        if misses >= MAX_MISSES:
            print(resume_message(None, args))
            return 0
        time.sleep(MIN_POLL)
    return 0


def cmd_disarm(_args) -> int:
    print("guard stopped" if stop_guard() else "no guard was running in this session")
    state_path().unlink(missing_ok=True)
    return 0


def percent(text: str) -> float:
    value = float(text)
    if not 0 < value <= 100:
        raise argparse.ArgumentTypeError("must be above 0 and at most 100")
    return value


def minutes(text: str) -> float:
    value = float(text)
    if value < 0:
        raise argparse.ArgumentTypeError("must be 0 or more")
    return value


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status").set_defaults(run=cmd_status)
    sub.add_parser("disarm").set_defaults(run=cmd_disarm)
    for name, run in (("watch", cmd_watch), ("wait", cmd_wait)):
        p = sub.add_parser(name)
        p.set_defaults(run=run)
        p.add_argument("--at", type=percent, default=DEFAULT_AT, help="5-hour usage percent that triggers the checkpoint")
        p.add_argument("--resume-after", type=minutes, default=DEFAULT_RESUME_AFTER, metavar="MIN",
                       help="minutes to wait after the window resets")
        p.add_argument("--allow-sleep", action="store_true", help="let the Mac sleep during the pause")
        if name == "wait":
            p.add_argument("--reset", type=float, required=True, help="reset time in epoch seconds, as printed by watch")
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, on_term)
    return args.run(args)


if __name__ == "__main__":
    sys.exit(main())
