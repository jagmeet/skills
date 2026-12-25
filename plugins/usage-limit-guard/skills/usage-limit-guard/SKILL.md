---
name: usage-limit-guard
description: Checkpoint work before the 5-hour usage limit and resume after the reset.
argument-hint: "[percent] [resume minutes] | status | disarm"
disable-model-invocation: true
---

# Usage limit guard

A background task polls plan usage without calling the model. At 95% of the
5-hour window it wakes you to checkpoint. A second task then wakes you to resume
10 minutes after the window resets. It checks usage every 10 minutes during the
pause, so an early reset brings the resume forward.

Request: $ARGUMENTS

An empty request means arm with the defaults, 95 percent and 10 minutes. The
commands below are all `python3 ${CLAUDE_SKILL_DIR}/scripts/usage_guard.py <command>`.

## Arm

1. Run `status`. If it reports no reading, tell the user the
   guard cannot work here and stop.
2. Run this with Bash `run_in_background`, and give it the description
   "Usage guard: read the output and follow it", which is what you will see when
   it wakes you, even after the conversation has been compacted:

   ```sh
   python3 ${CLAUDE_SKILL_DIR}/scripts/usage_guard.py watch [--at PERCENT] [--resume-after MIN] [--allow-sleep]
   ```

3. Tell the user the current usage, the threshold and the resume delay, and that
   the session must stay open. Then carry on with the work.

Arming again replaces the running guard.
On macOS the pause keeps the computer awake; `--allow-sleep` turns that off, and
work then resumes when the computer wakes.

## When it wakes you

Read the task's output file and follow it. It holds the current figures, the
steps and the exact next command, for both the checkpoint and the resume.

## Disarm and status

Run `disarm` or `status`. Disarm when the work it was armed for is finished.

## Limits

- Usage is shared by every session on the account, so other sessions can use up
  the headroom. Arm each session that has work to protect. An idle session is
  left alone until it is active again.
- Readings come every 1 to 10 minutes, more often near the threshold, so the
  signal can arrive a point or two late. For many parallel subagents, use
  `--at 90`.
- It watches the 5-hour window only. The weekly figure is shown but does not
  trigger a pause.
- If the limit hits before the checkpoint is done, Claude Code itself waits and
  continues after the reset. Subagents running at that moment fail.
- Closing the session ends the guard. The resume note lets a new session continue.
- Cache keep-alive can stay armed through the pause.
