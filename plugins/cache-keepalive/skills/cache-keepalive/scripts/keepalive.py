#!/usr/bin/env python3
"""Keep a Claude Code session's prompt cache warm while it sits idle.

Commands:
  arm [--max-pings N] [--until HH:MM|ISO] [--first-ping-in MIN]
      [--margin SEC] [--ttl SEC] [--session ID]
                 Arm keep-alive for a session (default: $CLAUDE_CODE_SESSION_ID).
  disarm [--session ID]
  status [--session ID]
  hook-stop      Stop hook (asyncRewake). Reads hook JSON on stdin, waits
                 deterministically, and exits 2 only when a ping is due.
  hook-prompt    UserPromptSubmit hook. Marks the session busy and resets
                 the idle ping count.
  hook-end       SessionEnd hook. Stops the waiter; the arm is kept.

State lives in <claude config dir>/keepalive/<session>.json (override with
CLAUDE_KEEPALIVE_DIR). The config dir is $CLAUDE_CONFIG_DIR or ~/.claude. Unarmed sessions cost one fast file check per hook.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

CLAUDE_DIR = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
STATE_DIR = Path(os.environ.get("CLAUDE_KEEPALIVE_DIR") or CLAUDE_DIR / "keepalive")
TAIL_BYTES = 4 * 1024 * 1024
POLL_SEC = 30
DEFAULT_MAX_PINGS = 6
FALLBACK_TTL = 300  # unknown TTL: assume the short one so a ping is never late
PING_TEXT = (
    "Cache keep-alive ping. Reply with exactly `pong` and nothing else. "
    "Use no tools."
)


# ---------- state ----------

def state_path(sid: str) -> Path:
    return STATE_DIR / f"{sid}.json"


def load(sid: str) -> dict | None:
    try:
        return json.loads(state_path(sid).read_text())
    except (OSError, ValueError):
        return None


def save(sid: str, st: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = state_path(sid).with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=2))
    tmp.replace(state_path(sid))


def log(sid: str, msg: str) -> None:
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        with open(STATE_DIR / f"{sid}.log", "a") as fh:
            fh.write(f"{iso(time.time())} {msg}\n")
    except OSError:
        pass


def iso(ts: float | None) -> str:
    if ts is None:
        return "-"
    return datetime.fromtimestamp(ts).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def parse_ts(s: str) -> float:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def cache_control_ttl(value) -> tuple[bool, int | None]:
    """Find a cache_control object and its TTL in a decoded transcript event."""
    if isinstance(value, dict):
        control = value.get("cache_control")
        if isinstance(control, dict):
            ttl = control.get("ttl")
            return True, 3600 if ttl == "1h" else 300 if ttl in (None, "5m") else None
        for child in value.values():
            found, ttl = cache_control_ttl(child)
            if found:
                return found, ttl
    elif isinstance(value, list):
        for child in value:
            found, ttl = cache_control_ttl(child)
            if found:
                return found, ttl
    return False, None


# ---------- transcript ----------

def find_transcript(sid: str) -> Path | None:
    hits = list((CLAUDE_DIR / "projects").glob(f"*/{sid}.jsonl"))
    return max(hits, key=lambda p: p.stat().st_mtime) if hits else None


def cache_info(transcript: Path) -> tuple[float | None, int | None]:
    """Return (last main-thread request time, cache TTL seconds).

    The request time is when the cache was last read or written, which is
    when its TTL restarted. TTL comes from the request's cache_control, else
    from the response's cache_creation split.
    """
    try:
        with open(transcript, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - TAIL_BYTES))
            lines = fh.read().decode("utf-8", "ignore").splitlines()
    except OSError:
        return None, None
    req_ts = ttl = None
    usage_ttl = None
    last_asst_ts = None
    for line in reversed(lines):
        if req_ts is not None and (ttl or usage_ttl):
            break
        if '"api-request"' not in line and '"assistant"' not in line:
            continue
        try:
            e = json.loads(line)
        except ValueError:
            continue
        typ = e.get("type")
        if typ == "api-request" and e.get("querySource") == "repl_main_thread":
            if req_ts is None and e.get("timestamp"):
                req_ts = parse_ts(e["timestamp"])
            if ttl is None:
                found, detected_ttl = cache_control_ttl(e)
                if found and detected_ttl is not None:
                    ttl = detected_ttl
        elif typ == "assistant" and not e.get("isSidechain"):
            if last_asst_ts is None and e.get("timestamp"):
                last_asst_ts = parse_ts(e["timestamp"])
            cc = ((e.get("message") or {}).get("usage") or {}).get("cache_creation") or {}
            if usage_ttl is None:
                if cc.get("ephemeral_1h_input_tokens"):
                    usage_ttl = 3600
                elif cc.get("ephemeral_5m_input_tokens"):
                    usage_ttl = 300
    return (req_ts if req_ts is not None else last_asst_ts), (ttl or usage_ttl)


def plan(st: dict, transcript: Path | None) -> dict:
    """Compute the next ping time from the transcript and armed settings."""
    refresh, ttl = cache_info(transcript) if transcript else (None, None)
    ttl_src = "transcript" if ttl else "fallback"
    if st.get("ttl"):
        ttl, ttl_src = st["ttl"], "override"
    ttl = ttl or FALLBACK_TTL
    margin = st.get("margin") or max(60, ttl // 15)
    refresh = refresh or st.get("armed_at") or time.time()
    due = refresh + ttl - margin
    first = st.get("first_ping_at")
    if first and not st.get("pings_total"):
        due = min(due, first)  # an explicit first ping can only be earlier
    return {"refresh": refresh, "ttl": ttl, "ttl_src": ttl_src, "margin": margin,
            "due": due, "expires": refresh + ttl}


# ---------- commands ----------

def session_arg(args) -> str:
    sid = args.session or os.environ.get("CLAUDE_CODE_SESSION_ID")
    if not sid:
        sys.exit("no session: pass --session or run inside Claude Code")
    return sid


def parse_until(s: str) -> float:
    now = datetime.now().astimezone()
    if len(s) <= 5 and ":" in s:
        h, m = map(int, s.split(":"))
        t = now.replace(hour=h, minute=m, second=0, microsecond=0)
        ts = t.timestamp()
        return ts + 86400 if ts <= now.timestamp() else ts  # HH:MM already past means tomorrow
    return datetime.fromisoformat(s).astimezone().timestamp()


def cmd_arm(args) -> None:
    sid = session_arg(args)
    now = time.time()
    st = {
        "session": sid,
        "armed_at": now,
        "max_pings": args.max_pings,
        "until": parse_until(args.until) if args.until else None,
        "first_ping_at": now + args.first_ping_in * 60 if args.first_ping_in is not None else None,
        "margin": args.margin,
        "ttl": args.ttl,
        "idle_pings": 0,
        "pings_total": 0,
        "busy_at": None,
        "stop_at": None,
        "waiter_pid": None,
    }
    save(sid, st)
    log(sid, f"armed max_pings={args.max_pings} until={iso(st['until'])}")
    show(sid, st)
    print("The waiter starts when this turn ends.")


def cmd_disarm(args) -> None:
    sid = session_arg(args)
    st = load(sid)
    try:
        state_path(sid).unlink()
    except FileNotFoundError:
        print("not armed")
        return
    pid = (st or {}).get("waiter_pid")
    if pid:
        try:
            os.kill(pid, 15)
        except OSError:
            pass
    log(sid, "disarmed")
    print(f"disarmed {sid}")


def show(sid: str, st: dict) -> None:
    p = plan(st, find_transcript(sid))
    alive = False
    if st.get("waiter_pid"):
        try:
            os.kill(st["waiter_pid"], 0)
            alive = True
        except OSError:
            pass
    print(f"session      {sid}")
    print(f"cache TTL    {p['ttl']}s ({p['ttl_src']}), margin {p['margin']}s")
    print(f"last refresh {iso(p['refresh'])}  (cache expires {iso(p['expires'])})")
    print(f"next ping    {iso(p['due'])}")
    print(f"idle pings   {st.get('idle_pings', 0)}/{st.get('max_pings')}  total {st.get('pings_total', 0)}"
          f"  until {iso(st.get('until'))}")
    print(f"waiter       {'running pid ' + str(st['waiter_pid']) if alive else 'not running (starts at next turn end)'}")


def cmd_status(args) -> None:
    sid = session_arg(args)
    st = load(sid)
    if not st:
        print(f"not armed: {sid}")
        return
    show(sid, st)
    logf = STATE_DIR / f"{sid}.log"
    if logf.exists():
        print("recent log:")
        for line in logf.read_text().splitlines()[-5:]:
            print("  " + line)


def read_hook_input() -> dict:
    try:
        return json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return {}


def cmd_hook_prompt(_args) -> None:
    data = read_hook_input()
    sid = data.get("session_id")
    if not sid or not state_path(sid).exists():
        return
    st = load(sid)
    if st:
        now = time.time()
        st["busy_at"] = now
        # A delivered ping also fires UserPromptSubmit; only a real prompt resets the cap.
        is_ping = "Cache keep-alive ping" in json.dumps(data) or now - (st.get("last_ping_at") or 0) < 90
        if not is_ping:
            st["idle_pings"] = 0
        save(sid, st)


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def cmd_hook_end(_args) -> None:
    """SessionEnd: stop the waiter. The arm stays, so a resumed session keeps it."""
    data = read_hook_input()
    sid = data.get("session_id")
    st = load(sid) if sid else None
    if not st:
        return
    pid = st.get("waiter_pid")
    st["waiter_pid"] = None
    save(sid, st)
    if pid and pid != os.getpid():
        try:
            os.kill(pid, 15)
        except OSError:
            pass


def cmd_hook_stop(_args) -> int:
    data = read_hook_input()
    sid = data.get("session_id")
    if not sid or not state_path(sid).exists():
        return 0
    st = load(sid)
    if not st:
        return 0
    me = os.getpid()
    claude_pid = int(os.environ.get("CLAUDE_PID") or 0) or None
    st["stop_at"] = time.time()
    st["waiter_pid"] = me  # newest waiter wins; older ones see this and exit
    save(sid, st)
    transcript = Path(data["transcript_path"]) if data.get("transcript_path") else find_transcript(sid)
    last_due = None
    while True:
        st = load(sid)
        if not st or st.get("waiter_pid") != me:
            return 0  # disarmed or superseded by a newer turn's waiter
        if claude_pid and not pid_alive(claude_pid):
            return 0  # Claude Code exited; SessionEnd normally stops us first
        if (st.get("busy_at") or 0) > (st.get("stop_at") or 0):
            log(sid, "turn in progress; the next Stop re-arms")
            return 0
        p = plan(st, transcript)
        if last_due is not None and p["due"] > last_due + 1:
            log(sid, f"cache refreshed at {iso(p['refresh'])}; re-armed for {iso(p['due'])}")
        last_due = p["due"]
        now = time.time()
        if st.get("until") and now >= st["until"]:
            log(sid, "past --until; disarming")
            state_path(sid).unlink(missing_ok=True)
            return 0
        if now < p["due"]:
            wake_at = min(p["due"], st["until"]) if st.get("until") else p["due"]
            time.sleep(min(POLL_SEC, wake_at - now))
            continue
        if now >= p["expires"]:
            log(sid, "cache already expired (machine asleep?); no ping")
            return 0
        if st.get("idle_pings", 0) >= st.get("max_pings", DEFAULT_MAX_PINGS):
            log(sid, f"{st['idle_pings']} idle pings reached the cap; disarming")
            state_path(sid).unlink(missing_ok=True)
            return 0
        st["idle_pings"] = st.get("idle_pings", 0) + 1
        st["pings_total"] = st.get("pings_total", 0) + 1
        st["first_ping_at"] = None
        st["last_ping_at"] = now
        save(sid, st)
        log(sid, f"ping {st['idle_pings']}/{st['max_pings']} (cache expires {iso(p['expires'])})")
        print(PING_TEXT, file=sys.stderr)
        return 2


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("arm")
    a.add_argument("--session")
    a.add_argument("--max-pings", type=int, default=DEFAULT_MAX_PINGS,
                   help="idle pings before auto-disarm; any user prompt resets the count")
    a.add_argument("--until", help="stop pinging after this time (HH:MM local or ISO)")
    a.add_argument("--first-ping-in", type=float, help="minutes until the first ping, if earlier than computed")
    a.add_argument("--margin", type=int, help="seconds before expiry to ping (default ttl/15, min 60)")
    a.add_argument("--ttl", type=int, help="override the detected cache TTL in seconds")
    for name in ("disarm", "status"):
        sub.add_parser(name).add_argument("--session")
    sub.add_parser("hook-stop")
    sub.add_parser("hook-prompt")
    sub.add_parser("hook-end")
    args = ap.parse_args()
    if args.cmd == "hook-end":
        cmd_hook_end(args)
    if args.cmd == "arm":
        cmd_arm(args)
    elif args.cmd == "disarm":
        cmd_disarm(args)
    elif args.cmd == "status":
        cmd_status(args)
    elif args.cmd == "hook-prompt":
        cmd_hook_prompt(args)
    elif args.cmd == "hook-stop":
        return cmd_hook_stop(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
