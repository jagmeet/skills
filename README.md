# Skills

Skills I use with Claude Code and Codex, packaged as plugins.

| Plugin | What it does | Works in |
|---|---|---|
| [security-check](plugins/security-check) | Reviews your pending code changes for security bugs an attacker could actually exploit, and keeps the report short. | Claude Code, Codex |
| [cache-keepalive](plugins/cache-keepalive) | Keeps an idle Claude Code session's prompt cache warm, so coming back to the session later does not pay to rebuild it. | Claude Code |
| [usage-limit-guard](plugins/usage-limit-guard) | Has Claude save its work before you reach the 5-hour usage limit, then carry on after the limit resets. | Claude Code |

## Install

### Claude Code

```sh
claude plugin marketplace add jagmeet/skills
claude plugin install security-check@jagmeet-skills
claude plugin install cache-keepalive@jagmeet-skills
claude plugin install usage-limit-guard@jagmeet-skills
```

Or inside a session: `/plugin marketplace add jagmeet/skills`, then `/plugin install security-check@jagmeet-skills`.

### Codex

```sh
codex plugin marketplace add jagmeet/skills
codex plugin add security-check@jagmeet-skills
```

To use a skill without the plugin, copy its folder into your skills directory, for example `plugins/security-check/skills/security-check` into `~/.codex/skills/` or `~/.claude/skills/`.

## Use

### security-check

Ask for it once you have changes you have not merged yet:

```
Run a security check on my changes.
```

It starts by listing the files you changed, and leaves out secrets, private folders, symlinks and unrelated notes without opening them. Then it reviews the rest: commits since `main`, plus staged, unstaged and new files. Name a narrower scope if you want one ("only what's staged", "since v2.1"). Very large or unreadable files are listed as skipped. It reports only issues it is confident can be exploited, with the file, the line, how an attacker would use it and a fix. It never edits your code.

### cache-keepalive

Arm it in the session you want to keep warm:

```
Keep this session warm until 6pm.
```

When the session sits idle, Claude gets a short ping just before the cache expires and answers `pong`. Any message from you resets the count. It stops on its own after 6 idle pings by default, or at the time you gave. Ask for `status` to see the next ping, or `disarm` to stop.

Each ping costs a little, because it re-reads the conversation from the cache. The price depends on the model and the length of the conversation, but it is normally far less than rebuilding an expired cache. To limit the cost, say when to stop ("for the next 3 hours").

Sessions you have not armed are not affected.

### usage-limit-guard

Start it yourself in a session with long work to protect:

```
/usage-limit-guard:usage-limit-guard
```

When you have used 95% of your 5-hour limit, Claude stops starting new work, writes a note of where it got to, and pauses. Ten minutes after the limit resets, it picks the work up again. If the limit resets early, it resumes early; if your other sessions use up the new limit first, it waits for the next reset. To choose your own numbers, add them: `/usage-limit-guard:usage-limit-guard 90 15` pauses at 90% and resumes 15 minutes after the reset. Add `status` to see your usage, or `disarm` to stop.

Claude Code can already wait for the reset and continue on its own. This adds the chance to save first, which matters most with subagents, because they fail when the limit is reached.

- Keep the session open during the pause. If it closes, start a new one and point it at the note.
- On a Mac, the pause keeps the computer awake, even on battery. Add `allow sleep` to turn that off.
- It needs a Claude subscription. It watches the 5-hour limit only, not the weekly one.
- Checking usage does not use up any of your limit. It relies on a usage reading that Claude Code stores on your computer, which a future version could change. If the reading stops working, Claude tells you.

## Requirements

- Python 3.9 or later on your `PATH` as `python3`
- Git, for security-check
- macOS or Linux, for usage-limit-guard

## License

[MIT](LICENSE)
