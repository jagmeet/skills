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
        self.assertIn("UNTRACKED FILE: new.py", out)
        self.assertIn("'untracked'", out)
        self.assertIn("requirements.txt  [untracked]  [dependency-manifest]", out)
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
        self.assertIn("\n  my file.py\n", out)
        self.assertNotIn("\n  my\n", out)


if __name__ == "__main__":
    unittest.main()
