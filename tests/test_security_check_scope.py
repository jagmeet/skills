import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCOPE = ROOT / "plugins/security-check/skills/security-check/scripts/scope.py"


def git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


class ScopeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        git(root, "init", "-q", "--bare", "remote.git")
        self.repo = root / "work"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "config", "user.name", "t")
        (self.repo / "a.py").write_text("x = 1\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "base")
        git(self.repo, "remote", "add", "origin", "../remote.git")
        git(self.repo, "push", "-q", "origin", "main")
        git(self.repo, "remote", "set-head", "origin", "main")
        git(self.repo, "checkout", "-qb", "feature")
        (self.repo / "a.py").write_text("x = 'committed'\n")
        git(self.repo, "commit", "-qam", "c")
        (self.repo / "staged.py").write_text("y = 'staged'\n")
        git(self.repo, "add", "staged.py")
        (self.repo / "a.py").write_text("x = 'unstaged'\n")
        (self.repo / "new.py").write_text("z = 'untracked'\n")
        (self.repo / "requirements.txt").write_text("reqeusts==1\n")

    def tearDown(self):
        self.tmp.cleanup()

    def scope(self, *args):
        return subprocess.run(["python3", str(SCOPE), *args], cwd=self.repo, check=True,
                              capture_output=True, text=True).stdout

    def status(self):
        return subprocess.run(["git", "status", "--porcelain"], cwd=self.repo, capture_output=True, text=True).stdout

    def test_default_scope_includes_every_pending_change_and_leaves_the_tree_alone(self):
        before = self.status()
        out = self.scope()
        self.assertIn("'unstaged'", out)
        self.assertIn("'staged'", out)
        self.assertIn('UNTRACKED FILE: "new.py"', out)
        self.assertIn("'untracked'", out)
        self.assertIn('"requirements.txt"  [dependency-manifest]', out)
        self.assertEqual(self.status(), before)

    def test_committed_only_ignores_the_working_tree(self):
        out = self.scope("--committed-only")
        self.assertIn("'committed'", out)
        self.assertNotIn("'unstaged'", out)
        self.assertNotIn("new.py", out)

    def test_staged_only_shows_the_index(self):
        out = self.scope("--staged-only")
        self.assertIn("'staged'", out)
        self.assertNotIn("'unstaged'", out)

    def test_paths_with_spaces_stay_whole(self):
        (self.repo / "my file.py").write_text("w = 'spaced'\n")
        git(self.repo, "add", "my file.py")
        git(self.repo, "commit", "-qm", "spaced")
        out = self.scope("--committed-only")
        self.assertIn('"my file.py"', out)
        self.assertNotIn('"my"', out)

    def test_default_excludes_private_paths_notes_and_symlinks_without_reading_them(self):
        (self.repo / "unrelated-notes.txt").write_text("PRIVATE_MARKER_NOT_FOR_REVIEW")
        (self.repo / ".env.local").write_text("SECRET_MARKER_NOT_FOR_REVIEW")
        private = self.repo / "private"
        private.mkdir()
        (private / "memo.py").write_text("PRIVATE_CODE_MARKER_NOT_FOR_REVIEW")
        outside = Path(self.tmp.name) / "outside.txt"
        outside.write_text("SYMLINK_TARGET_MARKER_NOT_FOR_REVIEW")
        (self.repo / "linked.py").symlink_to(outside)
        out = self.scope()
        for marker in ("PRIVATE_MARKER", "SECRET_MARKER", "PRIVATE_CODE_MARKER", "SYMLINK_TARGET_MARKER"):
            self.assertNotIn(marker, out)
        self.assertIn("untracked-non-code", out)
        self.assertIn("environment-file", out)
        self.assertIn("private-path", out)
        self.assertIn("[symlink]", out)

    def test_names_only_and_frozen_path_list_select_exact_review_input(self):
        names = self.scope("--names-only")
        self.assertIn('"new.py"', names)
        self.assertNotIn("z = 'untracked'", names)
        (self.repo / "selected.paths").write_bytes(b"new.py\0")
        out = self.scope("--paths-from", "selected.paths")
        self.assertIn("z = 'untracked'", out)
        self.assertNotIn("requirements.txt", out)

    def test_manual_selection_can_include_an_otherwise_excluded_note(self):
        (self.repo / "research-notes.md").write_text("selected note")
        (self.repo / "selected.paths").write_bytes(b"research-notes.md\0")
        out = self.scope("--paths-from", "selected.paths")
        self.assertIn("selected note", out)

    def test_frozen_path_selection_treats_git_pathspec_characters_literally(self):
        (self.repo / "literal[1].py").write_text("literal selection")
        (self.repo / "literal1.py").write_text("glob neighbor")
        (self.repo / "selected.paths").write_bytes(b"literal[1].py\0")
        out = self.scope("--paths-from", "selected.paths")
        self.assertIn("literal selection", out)
        self.assertNotIn("glob neighbor", out)

    def test_plural_credential_files_are_excluded_even_when_selected(self):
        for name in ("credentials.json", "secrets.json"):
            (self.repo / name).write_text("DO_NOT_PRINT_" + name)
        (self.repo / "selected.paths").write_bytes(b"credentials.json\0secrets.json\0")
        out = self.scope("--paths-from", "selected.paths")
        self.assertNotIn("DO_NOT_PRINT", out)
        self.assertIn("credential-like-name", out)

    def test_frozen_path_list_rejects_paths_outside_the_pending_change_set(self):
        (self.repo / "selected.paths").write_bytes(b"does-not-exist.py\0")
        result = subprocess.run(["python3", str(SCOPE), "--paths-from", "selected.paths"], cwd=self.repo,
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not in the pending change set", result.stderr)

    def test_large_untracked_file_is_reported_without_content(self):
        (self.repo / "large.py").write_text("UNIQUE_LARGE_MARKER" + "x" * 200_000)
        out = self.scope()
        self.assertIn("omitted: file exceeds", out)
        self.assertNotIn("UNIQUE_LARGE_MARKER", out)

    def test_unreadable_file_is_reported(self):
        source = self.repo / "unavailable.py"
        source.write_text("unavailable-marker")
        source.chmod(0)
        try:
            try:
                source.read_bytes()
            except PermissionError:
                pass
            else:
                self.skipTest("current user can read mode 000")
            out = self.scope()
            self.assertIn("omitted: unreadable", out)
            self.assertNotIn("unavailable-marker", out)
        finally:
            source.chmod(0o600)

    def test_tracked_diff_and_total_limits_omit_whole_files(self):
        (self.repo / "a.py").write_text("BIG_TRACKED_MARKER" + "x" * 200_000)
        for n in range(6):
            (self.repo / f"part{n}.py").write_text(f"PART_{n}_MARKER" + "x" * 180_000)
        out = self.scope()
        self.assertIn("file diff exceeds input limit", out)
        self.assertNotIn("BIG_TRACKED_MARKER", out)
        self.assertIn("total review input limit reached", out)
        self.assertEqual(sum(f"PART_{n}_MARKER" in out for n in range(6)), 5)

    def test_likely_secret_values_are_redacted_in_review_input(self):
        (self.repo / "app.py").write_text('api_key = "UNIQUE_API_SECRET_VALUE"\nAuthorization: Bearer UNIQUE_BEARER_SECRET\n')
        out = self.scope()
        self.assertNotIn("UNIQUE_API_SECRET_VALUE", out)
        self.assertNotIn("UNIQUE_BEARER_SECRET", out)
        self.assertGreaterEqual(out.count("[REDACTED]"), 2)


if __name__ == "__main__":
    unittest.main()
