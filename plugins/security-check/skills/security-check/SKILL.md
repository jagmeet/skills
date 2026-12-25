---
name: security-check
description: Review pending changes for exploitable vulnerabilities. Use for security reviews and before merging auth, input, file, network, agent-tool or dependency changes.
---

# Security check

Find vulnerabilities that the pending change introduces and that an attacker could actually exploit. A short report of real issues is the goal; a long list of maybes is a failure. Report only; never edit files during the check.

## 1. Freeze the scope

Run `python3 <this-skill>/scripts/scope.py --names-only` from the repository first. This lists changed paths without printing file contents. By default it omits credential/private paths, symlinks and untracked files that do not look like source, configuration, tests, fixtures or project documentation. Review the names, then save the chosen paths as a NUL-delimited file and pass `--paths-from FILE` to print the frozen review input. Every selected path must still be pending. The helper bounds diffs and untracked reads and reports omissions. Its automatic redaction is partial. Inspect for sensitive content before sharing results. Recheck the selected revision and file hashes before acceptance. Never review a partial file as if it were complete.

By default, the helper includes commits since the merge base with `origin/HEAD` (or `main`), staged changes, unstaged changes and eligible new files. Pass `--base REF`, `--committed-only` or `--staged-only` for the requested range. If the selected list is empty, report that and stop. A reviewer who discovers relevant omitted files should include them explicitly after inspecting the names.

## 2. Learn the security model

Before judging the diff, read enough of the surrounding code to know how this project already authenticates, authorizes, validates input, builds queries, runs subprocesses, handles paths, renders output, and stores secrets. A new function that skips a guard its neighbours use is the commonest real finding. Trace each changed input from where an attacker controls it to where it is used.

## 3. Find candidates

Look at every changed file for these, in order of how often they matter:

- **Injection:** SQL or NoSQL built from strings, shell commands with untrusted text, template injection, `eval`/`exec`, unsafe deserialization (`pickle`, `yaml.load`, Java serialization), XXE.
- **Broken access control:** a route or query missing the ownership or role check its siblings have, a client-chosen ID read without an owner check, users able to set their own privileged fields.
- **Authentication:** signature or expiry checks skipped or made optional, tokens trusted from an unverified header, weak or predictable tokens, comparisons an attacker can time over the network.
- **Paths and files:** user input joined into a path that is read, written, served or deleted without confinement.
- **Outbound requests:** a server-side fetch whose host or scheme the user or a model controls (SSRF), redirects to user-supplied absolute URLs.
- **Browser output:** HTML built from user content without escaping or sanitizing (`innerHTML`, `dangerouslySetInnerHTML`, `v-html`, `|safe`), CORS that reflects any origin with credentials.
- **Agent and LLM tools:** model output is untrusted input. Flag a tool the model can call that runs commands, writes or deletes files, fetches arbitrary URLs, or reads other users' data, when attacker text can reach the model (user chat, fetched pages, stored records). Text placed in a prompt is not by itself a vulnerability; what the model can then do is.
- **Secrets:** a live-looking credential written into source or config that is committed, or a secret or bearer token written to logs or returned in a response.
- **Dependencies and CI:** in a marked manifest, a misspelt or lookalike package name, a dependency fetched from a URL or git ref, or an install script; in CI, untrusted pull-request code run with secrets or write tokens (`pull_request_target` checking out the PR head).

## 4. Try to refute each candidate

Refute candidates in small batches. For a short list, one reviewer can check several candidates, but each gets a separate pass that tries to prove it wrong. Split large or unrelated groups into bounded batches. Give reviewers only the candidate, relevant code and these rules, not your reasoning. Without an independent reviewer, re-read the cited code and argue against each candidate separately before deciding.

Drop a candidate when:

- an existing guard, framework default or caller already blocks the attack (parameterized query, ORM, React text rendering, `secure_filename`, an allowlist, an owner check upstream);
- the input is trusted: environment variables, CLI flags, server config, values from the project's own code;
- it is only denial of service, rate limiting, resource exhaustion, a missing hardening header, a missing audit log, log spoofing, regex DoS, or an outdated (not malicious) dependency;
- it lives only in tests, fixtures or documentation;
- it is client-side code missing a check the server enforces;
- the flaw predates the change and the change does not touch its source, sink or guard.

Score what survives from 1 to 10 for how sure you are that an attacker can exploit it as described. Keep 8 and above.

## 5. Report

Write each finding as:

```
# Vuln N: <category>: `path:line`
* Severity: High | Medium | Low
* Confidence: N/10
* Description: what the code does wrong
* Exploit scenario: who sends what, and what they get
* Recommendation: the fix, following the project's existing pattern
```

High means remote code execution, authentication bypass or a data breach; Medium needs specific conditions but has real impact. Omit Low unless the user asked for it. If nothing survives, reply `No vulnerabilities found.` and state the scope you checked. End with one line naming the scope and anything you could not read.
