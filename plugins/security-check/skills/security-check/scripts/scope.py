#!/usr/bin/env python3
"""Print the change a security check reviews, read-only.

    python3 scope.py [--base REF] [--staged-only | --committed-only] [--repo DIR]

Default scope is everything pending: commits since the merge base with the
base ref, plus staged, unstaged and untracked files. The base ref defaults to
origin/HEAD, then origin/main, origin/master, main, master. Output is the
resolved refs, the list of changed paths (dependency manifests and CI files
marked), the unified diff, and the full text of untracked files. Nothing in
the repository is modified: no staging, no index writes.
"""
import argparse
import subprocess
import sys
from pathlib import Path

MANIFESTS = {
    "requirements.txt", "requirements-dev.txt", "pyproject.toml", "setup.py", "setup.cfg", "Pipfile",
    "poetry.lock", "uv.lock", "package.json", "package-lock.json", "pnpm-lock.yaml", "yarn.lock",
    "bun.lockb", "go.mod", "go.sum", "Cargo.toml", "Cargo.lock", "Gemfile", "Gemfile.lock",
    "composer.json", "build.gradle", "pom.xml", "Dockerfile",
}
UNTRACKED_LIMIT = 200_000


def git(repo, *args, check=True):
    p = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)
    if check and p.returncode != 0:
        raise SystemExit(f"git {' '.join(args)} failed: {p.stderr.strip()}")
    return p.stdout


def resolve_base(repo, base):
    candidates = [base] if base else ["origin/HEAD", "origin/main", "origin/master", "main", "master"]
    for ref in candidates:
        if subprocess.run(["git", "rev-parse", "--verify", "-q", ref + "^{commit}"], cwd=repo,
                          capture_output=True).returncode == 0:
            return ref
    return None


def tag(path):
    name = Path(path).name
    marks = []
    if name in MANIFESTS or name.startswith("requirements"):
        marks.append("dependency-manifest")
    if path.startswith(".github/workflows/") or name in {".gitlab-ci.yml", "Jenkinsfile"}:
        marks.append("ci")
    return f"  [{', '.join(marks)}]" if marks else ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base")
    ap.add_argument("--repo", default=".")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--staged-only", action="store_true")
    mode.add_argument("--committed-only", action="store_true")
    a = ap.parse_args()
    repo = git(a.repo, "rev-parse", "--show-toplevel").strip()
    head = git(repo, "rev-parse", "HEAD").strip()

    if a.staged_only:
        diff_args, label, merge_base = ["--cached"], "staged changes against HEAD", None
    else:
        base = resolve_base(repo, a.base)
        if base is None:
            raise SystemExit("no base ref found; pass --base REF")
        merge_base = git(repo, "merge-base", base, "HEAD").strip()
        if a.committed_only:
            diff_args, label = [f"{merge_base}..HEAD"], f"commits since {base}"
        else:
            diff_args, label = [merge_base], f"all pending changes since {base} (committed, staged, unstaged)"

    names = [n for n in git(repo, "diff", "--name-only", "-z", *diff_args).split("\0") if n]
    untracked = [] if (a.staged_only or a.committed_only) else \
        [u for u in git(repo, "ls-files", "-z", "--others", "--exclude-standard").split("\0") if u]

    print(f"SCOPE: {label}")
    print(f"HEAD: {head}" + (f"\nMERGE-BASE: {merge_base}" if merge_base else ""))
    dirty = git(repo, "status", "--porcelain")
    print(f"WORKING TREE: {'dirty' if dirty else 'clean'}")
    print("\nCHANGED FILES:")
    for n in names:
        print(f"  {n}{tag(n)}")
    for u in untracked:
        print(f"  {u}  [untracked]{tag(u)}")
    if not names and not untracked:
        print("  (none)")
    print("\nDIFF:")
    sys.stdout.write(git(repo, "diff", "--no-color", "-U5", *diff_args))
    for u in untracked:
        path = Path(repo) / u
        try:
            data = path.read_bytes()
        except OSError:
            continue
        print(f"\nUNTRACKED FILE: {u}")
        if b"\0" in data[:4096]:
            print("(binary, not shown)")
        elif len(data) > UNTRACKED_LIMIT:
            print(f"(large: {len(data)} bytes, first {UNTRACKED_LIMIT} shown)")
            print(data[:UNTRACKED_LIMIT].decode("utf-8", "replace"))
        else:
            print(data.decode("utf-8", "replace"))


if __name__ == "__main__":
    main()
