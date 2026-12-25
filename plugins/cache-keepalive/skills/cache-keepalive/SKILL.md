---
name: cache-keepalive
description: Keep this Claude Code session's prompt cache warm while idle. Use to arm, disarm or check keep-alive.
---

# Cache keep-alive

After each turn, a background waiter reads the session transcript to find when
the cache was last refreshed and how long it lasts (1 hour or 5 minutes). It
sleeps until shortly before the cache expires. If you or the user refreshed the
cache in the meantime, it waits again without calling the model. Only when the
session is truly idle does it wake you with a ping. A new turn replaces the
waiter, and a turn still in progress suppresses the ping.

The script is `scripts/keepalive.py` next to this file. Run it with `python3`.

## Arm

```sh
python3 <skill-dir>/scripts/keepalive.py arm [--until HH:MM|ISO] [--max-pings N] [--first-ping-in MIN]
```

Map the user's words to flags: "until 6pm" → `--until 18:00`; for a stated
duration, compute its absolute local deadline and pass that as an ISO timestamp
to `--until`; "first ping in 20 min" →
`--first-ping-in 20`. The default `--max-pings 6` counts idle pings in a row,
and any user prompt resets it. It limits consecutive idle pings, not elapsed
time. For a requested hold longer than the cap covers, size the cap to cover the
observed ping interval and retain the absolute deadline. Show the user the printed
status; the waiter starts when your turn ends.

Cost, for the user: each ping re-reads the whole context at the cache-read rate
(about 0.1x the input price), while rebuilding an expired 1-hour cache costs
about 2x. One rebuild costs about as much as 20 pings.

## Disarm and status

`... keepalive.py disarm` and `... keepalive.py status`. Status shows the
detected cache lifetime, last refresh, next ping, ping counts and the recent log
(`~/.claude/keepalive/<session>.log`).

## Answering a ping

A ping arrives as Stop hook feedback reading "Cache keep-alive ping". Reply with
exactly `pong`, use no tools, and resume nothing. The point is the cache read, so
any extra output is waste.

## Limits

- It needs three hooks: Stop (the waiter), UserPromptSubmit and SessionEnd. The
  plugin registers them. If `status` keeps saying the waiter is not running
  after a turn ends, the hooks are missing.
- A sleeping computer pauses the waiter. If the cache expired meanwhile it skips
  the ping, because rebuilding the cache for an absent user is waste. On macOS,
  run `caffeinate -i` alongside for an overnight hold.
- It is meant for interactive sessions. In a headless `claude -p` run, an armed
  session keeps the process open until the waiter ends.
- When the cache lifetime is unknown it assumes 5 minutes, so a ping comes early,
  never late. Override with `--ttl SEC`. Cache-control settings are read from the
  parsed transcript, so JSON whitespace does not change the detected lifetime.
