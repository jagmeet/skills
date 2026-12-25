#!/usr/bin/env python3
"""List and print a bounded, selected pending-change snapshot for review.

    python3 scope.py [--base REF] [--staged-only | --committed-only]
                    [--repo DIR] [--names-only | --paths-from FILE]

The default includes pending tracked changes and likely-relevant new code/config
files, excluding credential/private paths and untracked notes or media.
Use --names-only first, then pass the selected NUL-delimited names to
--paths-from FILE to freeze a review scope. No files or Git state are changed.
"""
import argparse
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

MANIFESTS = {
    "requirements.txt", "requirements-dev.txt", "pyproject.toml", "setup.py", "setup.cfg", "Pipfile",
    "poetry.lock", "uv.lock", "package.json", "package-lock.json", "pnpm-lock.yaml", "yarn.lock",
    "bun.lockb", "go.mod", "go.sum", "Cargo.toml", "Cargo.lock", "Gemfile", "Gemfile.lock",
    "composer.json", "build.gradle", "pom.xml", "Dockerfile",
}
FILE_LIMIT = 200_000
TOTAL_LIMIT = 1_000_000
EXCLUDED_PARTS = {"private", "secret", "secrets", "credential", "credentials"}
SECRET_SUFFIXES = {".pem", ".p12", ".pfx", ".key", ".keystore", ".mobileprovision"}
SECRET_NAMES = re.compile(r"(^|[._-])(secrets?|credentials?|private[-_]?key|id_rsa|id_ed25519)([._-]|$)", re.I)
SECRET_ASSIGNMENT = re.compile(
    r"(?i)(\b(?:api[_-]?key|secret(?:[_-]?key)?|password|passwd|token|access[_-]?token|"
    r"client[_-]?secret|private[_-]?key|aws_secret_access_key)\b\s*[\"']?\s*[:=]\s*[\"']?)"
    r"([^\"'\s,;]+)"
)
AUTH_HEADER = re.compile(r"(?i)(\bauthorization\s*[:=]\s*(?:bearer\s+)?)([^\s,;]+)")
REVIEW_SUFFIXES = {
    ".py", ".pyi", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".go", ".rs", ".java", ".kt",
    ".swift", ".c", ".h", ".cc", ".cpp", ".hpp", ".cs", ".rb", ".php", ".sh", ".bash", ".zsh",
    ".ps1", ".sql", ".html", ".htm", ".css", ".scss", ".json", ".jsonc", ".yaml", ".yml", ".toml",
    ".xml", ".gradle", ".lock", ".md",
}
REVIEW_NAMES = {"Dockerfile", "Makefile", "Justfile", ".gitignore", ".dockerignore"}


def git(repo, *args, check=True):
    p = subprocess.run(["git", *args], cwd=repo, capture_output=True)
    if check and p.returncode != 0:
        raise SystemExit(f"git {' '.join(args)} failed: {p.stderr.decode(errors='replace').strip()}")
    return p.stdout


def resolve_base(repo, base):
    candidates = [base] if base else ["origin/HEAD", "origin/main", "origin/master", "main", "master"]
    for ref in candidates:
        if subprocess.run(["git", "rev-parse", "--verify", "-q", ref + "^{commit}"], cwd=repo,
                          capture_output=True).returncode == 0:
            return ref
    return None


def path_exclusion(name):
    """Return a reason for paths inappropriate to expose in review output."""
    path = Path(name)
    parts = path.parts
    if any(part.lower() in EXCLUDED_PARTS for part in parts):
        return "private-path"
    basename = path.name
    lower = basename.lower()
    if lower == ".env" or (lower.startswith(".env.") and lower not in {".env.example", ".env.sample", ".env.template"}):
        return "environment-file"
    if lower.endswith(tuple(SECRET_SUFFIXES)) or SECRET_NAMES.search(basename):
        return "credential-like-name"
    return None


def untracked_exclusion(name):
    """Keep unrelated notes/media out of default review input."""
    if path_exclusion(name):
        return path_exclusion(name)
    path = Path(name)
    lower_parts = {part.lower() for part in path.parts[:-1]}
    if path.name in MANIFESTS or path.name.startswith("requirements"):
        return None
    if path.suffix.lower() == ".md":
        if path.name.lower() in {"readme.md", "agents.md", "claude.md", "gemini.md", "security.md", "contributing.md", "license.md"}:
            return None
        if lower_parts.intersection({"docs", "doc", "tests", "test", "spec", "specs", "fixtures", "src", "lib", "app", "config", ".github", ".agents"}):
            return None
        return "untracked-non-code"
    if path.suffix.lower() in REVIEW_SUFFIXES or path.name in REVIEW_NAMES:
        return None
    # Common textual project instructions and manifests have no extension.
    if path.name.lower() in {"readme", "agents", "claude", "gemini", "security", "license"}:
        return None
    if lower_parts.intersection({"docs", "doc", "tests", "test", "spec", "specs", "fixtures", "src", "lib", "app", "config", ".github", ".agents"}):
        return None
    return "untracked-non-code"


def tag(path):
    name = Path(path).name
    marks = []
    if name in MANIFESTS or name.startswith("requirements"):
        marks.append("dependency-manifest")
    if path.startswith(".github/workflows/") or name in {".gitlab-ci.yml", "Jenkinsfile"}:
        marks.append("ci")
    return f"  [{', '.join(marks)}]" if marks else ""


def changed_paths(repo, diff_args, working_tree):
    tracked = [p.decode("utf-8", "surrogateescape") for p in git(repo, "diff", "--name-only", "-z", *diff_args).split(b"\0") if p]
    untracked = []
    if working_tree:
        untracked = [p.decode("utf-8", "surrogateescape") for p in
                     git(repo, "ls-files", "-z", "--others", "--exclude-standard").split(b"\0") if p]
    return tracked, untracked


def read_selection(path):
    try:
        with open(path, "rb") as f:
            raw = f.read(4_000_001)
    except OSError as e:
        raise SystemExit(f"cannot read selected path list: {e}") from e
    if len(raw) > 4_000_000:
        raise SystemExit("--paths-from list exceeds 4 MB")
    if raw and not raw.endswith(b"\0"):
        raise SystemExit("--paths-from requires a NUL-terminated path list")
    return [v.decode("utf-8", "surrogateescape") for v in raw.split(b"\0") if v]


def display_name(name):
    return json.dumps(name, ensure_ascii=True)


def redact(text):
    text = SECRET_ASSIGNMENT.sub(r"\1[REDACTED]", text)
    return AUTH_HEADER.sub(r"\1[REDACTED]", text)


def bounded_git_diff(repo, diff_args, path):
    argv = ["git", "--literal-pathspecs", "diff", "--no-color", "--no-ext-diff", "--no-textconv",
            "-U5", *diff_args, "--", path]
    with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=repo) as proc:
        data = proc.stdout.read(FILE_LIMIT + 1)
        if len(data) > FILE_LIMIT:
            proc.kill()
            return None, "file diff exceeds input limit"
        if proc.wait():
            return None, "git diff failed"
    return data, None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base")
    ap.add_argument("--repo", default=".")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--staged-only", action="store_true")
    mode.add_argument("--committed-only", action="store_true")
    selection = ap.add_mutually_exclusive_group()
    selection.add_argument("--names-only", action="store_true", help="list eligible changed names without file contents")
    selection.add_argument("--paths-from", metavar="FILE", help="review only names selected in a NUL-delimited file")
    a = ap.parse_args()
    repo = git(a.repo, "rev-parse", "--show-toplevel").decode().strip()
    head = git(repo, "rev-parse", "HEAD").decode().strip()

    if a.staged_only:
        diff_args, label, merge_base = ["--cached"], "staged changes against HEAD", None
    else:
        base = resolve_base(repo, a.base)
        if base is None:
            raise SystemExit("no base ref found; pass --base REF")
        merge_base = git(repo, "merge-base", base, "HEAD").decode().strip()
        if a.committed_only:
            diff_args, label = [f"{merge_base}..HEAD"], f"commits since {base}"
        else:
            diff_args, label = [merge_base], f"all pending changes since {base} (committed, staged, unstaged)"

    tracked, untracked = changed_paths(repo, diff_args, not (a.staged_only or a.committed_only))
    available = list(dict.fromkeys(tracked + untracked))
    selected = available if a.paths_from is None else read_selection(a.paths_from)
    unknown = sorted(set(selected) - set(available))
    if unknown:
        raise SystemExit("selected path is not in the pending change set: " + display_name(unknown[0]))

    included, excluded = [], []
    tracked_set, untracked_set = set(tracked), set(untracked)
    for name in dict.fromkeys(selected):
        reason = untracked_exclusion(name) if name in untracked_set and a.paths_from is None else path_exclusion(name)
        full = Path(repo) / name
        try:
            is_link = full.is_symlink()
        except OSError:
            is_link = False
        if is_link:
            reason = "symlink"
        if reason:
            excluded.append((name, reason))
        else:
            included.append(name)

    print(f"SCOPE: {label}")
    print(f"HEAD: {head}" + (f"\nMERGE-BASE: {merge_base}" if merge_base else ""))
    print(f"WORKING TREE: {'dirty' if git(repo, 'status', '--porcelain') else 'clean'}")
    print("\nCHANGED FILES:")
    for n in included:
        print(f"  {display_name(n)}{tag(n)}")
    if excluded:
        print("\nEXCLUDED PATHS (contents not read):")
        for n, reason in excluded:
            print(f"  {display_name(n)} [{reason}]")
    if not included and not excluded:
        print("  (none)")
    if a.names_only:
        return

    eligible_tracked = [p for p in included if p in tracked_set]
    if eligible_tracked:
        print("\nDIFF:")
    remaining = TOTAL_LIMIT
    tracked_printed = False
    for n in eligible_tracked:
        if remaining <= 0:
            print(f"(omitted diff for {display_name(n)}: total review input limit reached)")
            continue
        data, error = bounded_git_diff(repo, diff_args, n)
        if error:
            print(f"(omitted diff for {display_name(n)}: {error})")
            continue
        if len(data) > remaining:
            print(f"(omitted diff for {display_name(n)}: total review input limit reached)")
            continue
        tracked_printed = True
        remaining -= len(data)
        sys.stdout.write(redact(data.decode("utf-8", "replace")))
    if eligible_tracked and not tracked_printed:
        print("(no selected tracked diff could be read within the limits)")

    printed_untracked = False
    for n in included:
        if n not in untracked_set:
            continue
        full = Path(repo) / n
        if not printed_untracked:
            print("\nUNTRACKED FILES:")
            printed_untracked = True
        try:
            st = full.lstat()
            if not stat.S_ISREG(st.st_mode):
                print(f"\nUNTRACKED FILE: {display_name(n)}\n(omitted: not a regular file)")
                continue
            if remaining <= 0:
                print(f"\nUNTRACKED FILE: {display_name(n)}\n(omitted: total review input limit reached)")
                continue
            fd = os.open(str(full), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            try:
                opened = os.fstat(fd)
                if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (st.st_dev, st.st_ino):
                    print(f"\nUNTRACKED FILE: {display_name(n)}\n(omitted: file changed or is not regular)")
                    continue
                if opened.st_size > FILE_LIMIT:
                    print(f"\nUNTRACKED FILE: {display_name(n)}\n(omitted: file exceeds {FILE_LIMIT} bytes)")
                    continue
                data = os.read(fd, min(FILE_LIMIT, remaining) + 1)
                if len(data) > FILE_LIMIT:
                    print(f"\nUNTRACKED FILE: {display_name(n)}\n(omitted: file exceeds {FILE_LIMIT} bytes)")
                    continue
                if len(data) > remaining:
                    print(f"\nUNTRACKED FILE: {display_name(n)}\n(omitted: total review input limit reached)")
                    continue
                after = os.fstat(fd)
                if len(data) != opened.st_size or (after.st_size, after.st_mtime_ns) != (opened.st_size, opened.st_mtime_ns):
                    print(f"\nUNTRACKED FILE: {display_name(n)}\n(omitted: file changed while reading)")
                    continue
            finally:
                os.close(fd)
        except OSError as e:
            print(f"\nUNTRACKED FILE: {display_name(n)}\n(omitted: unreadable: {type(e).__name__})")
            continue
        if b"\0" in data[:4096]:
            print(f"\nUNTRACKED FILE: {display_name(n)}\n(binary, not shown)")
            continue
        remaining -= len(data)
        print(f"\nUNTRACKED FILE: {display_name(n)}")
        sys.stdout.write(redact(data.decode("utf-8", "replace")))
        if data and not data.endswith(b"\n"):
            sys.stdout.write("\n")


if __name__ == "__main__":
    main()
