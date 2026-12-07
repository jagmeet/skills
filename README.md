# Skills

Skills I use with Claude Code and Codex, packaged as plugins.

| Plugin | What it does | Works in |
|---|---|---|
| [security-check](plugins/security-check) | Reviews your pending code changes for security bugs an attacker could actually exploit, and keeps the report short. | Claude Code, Codex |
| [cache-keepalive](plugins/cache-keepalive) | Keeps an idle Claude Code session's prompt cache warm, so coming back to the session later does not pay to rebuild it. | Claude Code |

## Install

### Claude Code

```sh
claude plugin marketplace add jagmeet/skills
claude plugin install security-check@jagmeet-skills
claude plugin install cache-keepalive@jagmeet-skills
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

It looks at everything pending on your branch: commits since `main`, plus staged, unstaged and new files. Name a narrower scope if you want one ("only what's staged", "since v2.1"). It reports only issues it is confident can be exploited, with the file, the line, how an attacker would use it and a fix. It never edits your code.

### cache-keepalive

Arm it in the session you want to keep warm:

```
Keep this session warm until 6pm.
```

When the session sits idle, Claude gets a short ping just before the cache expires and answers `pong`. Any message from you resets the count. It stops on its own after 6 idle pings by default, or at the time you gave. Ask for `status` to see the next ping, or `disarm` to stop.

Each ping costs about a tenth of the input price for the conversation so far. Rebuilding an expired 1-hour cache costs about twice the input price, so a ping is worth it if you plan to come back.

Sessions you have not armed are not affected.

## Requirements

- Python 3.9 or later on your `PATH` as `python3`
- Git, for security-check

## License

[MIT](LICENSE)
