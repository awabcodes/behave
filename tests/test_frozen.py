"""Tests for `scripts/frozen <TICKET>`, driven only through its CLI in real temp git repos."""

import os
import subprocess
import tempfile
import unicodedata
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FROZEN = os.path.join(REPO_ROOT, "scripts", "frozen")


def isolated_env(ceiling, home):
    """Environment free of the user's git config, ~/.config/git files, and inherited GIT_* variables."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update({
        "HOME": home,
        "XDG_CONFIG_HOME": os.path.join(home, ".config"),
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CEILING_DIRECTORIES": ceiling,
        "GIT_AUTHOR_NAME": "Test Author",
        "GIT_AUTHOR_EMAIL": "author@example.invalid",
        "GIT_AUTHOR_DATE": "2024-01-01T00:00:00+0000",
        "GIT_COMMITTER_NAME": "Test Committer",
        "GIT_COMMITTER_EMAIL": "committer@example.invalid",
        "GIT_COMMITTER_DATE": "2024-01-01T00:00:00+0000",
    })
    return env


class Sandbox:
    """A temp directory acting as the ceiling for git repository discovery."""

    def __init__(self, testcase):
        self._tmp = tempfile.TemporaryDirectory()
        testcase.addCleanup(self._tmp.cleanup)
        self.root = os.path.realpath(self._tmp.name)
        home = os.path.join(self.root, "home")
        os.makedirs(os.path.join(home, ".config"))
        self.env = isolated_env(self.root, home)

    def path(self, *parts):
        return os.path.join(self.root, *parts)

    def repo(self, name="repo"):
        return Repo(self, self.path(name))


class Repo:
    def __init__(self, sandbox, root):
        self.sandbox = sandbox
        self.root = root
        os.makedirs(root, exist_ok=True)
        self.git("init", "-q", "-b", "main")

    def git(self, *args, extra_env=None):
        env = dict(self.sandbox.env, **(extra_env or {}))
        proc = subprocess.run(["git", *args], cwd=self.root, env=env, capture_output=True)
        if proc.returncode != 0:
            raise RuntimeError(f"fixture git {args} failed: {proc.stderr.decode(errors='replace')}")
        return proc.stdout.decode("utf-8").strip()

    def path(self, rel):
        return os.path.join(self.root, rel)

    def write(self, rel, content):
        full = self.path(rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as f:
            f.write(content)

    def stage(self, *rels):
        self.git("add", "--", *rels)

    def commit(self, subject, body=None):
        """Stage everything and commit; returns the full SHA."""
        self.git("add", "-A")
        message = subject if body is None else f"{subject}\n\n{body}"
        self.git("commit", "-q", "--allow-empty", "-m", message)
        sha = self.git("rev-parse", "HEAD")
        if len(sha) != 40:
            raise RuntimeError(f"fixture expected a 40-char SHA, got {sha!r}")
        return sha


class Run:
    def __init__(self, proc):
        self.code = proc.returncode
        self.out_bytes = proc.stdout
        self.err_bytes = proc.stderr
        self.out = unicodedata.normalize("NFC", proc.stdout.decode("utf-8", "replace"))
        self.err = proc.stderr.decode("utf-8", "replace")
        self.lines = self.out.splitlines()

    def describe(self):
        return f"\n--- exit: {self.code}\n--- stdout:\n{self.out}--- stderr:\n{self.err}---"


def run_frozen(sandbox, cwd, *args):
    proc = subprocess.run(["/bin/sh", FROZEN, *args], cwd=cwd, env=sandbox.env, capture_output=True)
    return Run(proc)


def standard_repo(sandbox):
    """A repo whose test commit adds tests/test_app.py and modifies tests/helper.py.

    Frozen files: tests/helper.py, tests/test_app.py.  Not frozen: README.md, src/app.py.
    """
    repo = sandbox.repo()
    repo.write("README.md", "hello\n")
    repo.write("src/app.py", "VALUE = 1\n")
    repo.write("tests/helper.py", "def helper():\n    pass\n")
    repo.commit("chore: initial layout")
    repo.write("tests/test_app.py", "def test_value():\n    assert True\n")
    repo.write("tests/helper.py", "def helper():\n    return 1\n")
    sha = repo.commit("test: DEMO-1 freeze tests")
    return repo, sha


class FrozenTestCase(unittest.TestCase):
    maxDiff = None

    def sandbox(self):
        return Sandbox(self)

    def assertOk(self, run, sha, why):
        self.assertEqual((run.code, run.out_bytes), (0, f"frozen OK {sha}\n".encode()),
                         f"{why}: expected exit 0 and exactly 'frozen OK {sha}\\n'{run.describe()}")

    def assertViolated(self, run, sha, paths, why):
        self.assertEqual(run.code, 1, f"{why}: expected exit 1{run.describe()}")
        self.assertEqual(run.lines, [f"frozen VIOLATED {sha}", *paths],
                         f"{why}: expected the VIOLATED header, then exactly these paths sorted{run.describe()}")
        self.assertTrue(run.out.endswith("\n"), f"{why}: every line must end with a newline{run.describe()}")

    def assertCannotStart(self, run, why):
        self.assertEqual(run.code, 2, f"{why}: expected exit 2{run.describe()}")
        self.assertEqual(run.out_bytes, b"", f"{why}: stdout must be empty{run.describe()}")


# ---------------------------------------------------------------- clean freeze


class UntouchedFrozenFilesPass(FrozenTestCase):
    def test_edits_outside_frozen_files_print_frozen_ok_with_the_full_sha(self):
        sandbox = self.sandbox()
        repo, sha = standard_repo(sandbox)
        repo.write("src/app.py", "VALUE = 2\n")
        repo.write("docs/notes.md", "notes\n")
        repo.commit("feat: change the app")
        repo.write("README.md", "hello, staged\n")
        repo.stage("README.md")
        repo.write("src/app.py", "VALUE = 3\n")  # unstaged
        repo.write("untracked.txt", "new\n")
        self.assertOk(run_frozen(sandbox, repo.root, "DEMO-1"), sha, "edits outside frozen files")


# ---------------------------------------------------------------- violations


class ChangedFrozenFilesAreReported(FrozenTestCase):
    def test_content_or_mode_change_from_any_source_is_reported(self):
        def content_commit(repo):
            repo.write("tests/test_app.py", "weakened\n")
            repo.commit("fix: weaken test")

        def content_staged(repo):
            repo.write("tests/test_app.py", "weakened\n")
            repo.stage("tests/test_app.py")

        def content_unstaged(repo):
            repo.write("tests/test_app.py", "weakened\n")

        def mode_commit(repo):
            os.chmod(repo.path("tests/test_app.py"), 0o755)
            repo.commit("chore: make test executable")

        def mode_staged(repo):
            os.chmod(repo.path("tests/test_app.py"), 0o755)
            repo.stage("tests/test_app.py")

        def mode_unstaged(repo):
            os.chmod(repo.path("tests/test_app.py"), 0o755)

        for change in (content_commit, content_staged, content_unstaged, mode_commit, mode_staged, mode_unstaged):
            with self.subTest(change=change.__name__):
                sandbox = self.sandbox()
                repo, sha = standard_repo(sandbox)
                change(repo)
                self.assertViolated(run_frozen(sandbox, repo.root, "DEMO-1"), sha, ["tests/test_app.py"],
                                    change.__name__)

    def test_deleted_or_renamed_file_is_reported_by_its_original_path(self):
        def deleted_in_commit(repo):
            repo.git("rm", "-q", "tests/helper.py")
            repo.commit("chore: drop helper")

        def deleted_staged(repo):
            repo.git("rm", "-q", "tests/helper.py")

        def deleted_unstaged(repo):
            os.remove(repo.path("tests/helper.py"))

        def renamed_in_commit(repo):
            repo.git("mv", "tests/helper.py", "tests/helpers.py")
            repo.commit("chore: rename helper")

        def renamed_staged(repo):
            repo.git("mv", "tests/helper.py", "tests/helpers.py")

        def renamed_unstaged(repo):
            os.rename(repo.path("tests/helper.py"), repo.path("tests/helpers.py"))

        for change in (deleted_in_commit, deleted_staged, deleted_unstaged,
                       renamed_in_commit, renamed_staged, renamed_unstaged):
            with self.subTest(change=change.__name__):
                sandbox = self.sandbox()
                repo, sha = standard_repo(sandbox)
                change(repo)
                self.assertViolated(run_frozen(sandbox, repo.root, "DEMO-1"), sha, ["tests/helper.py"],
                                    change.__name__)

    def test_file_changed_and_restored_is_not_reported(self):
        def restored_by_later_commit(repo):
            repo.write("tests/helper.py", "weakened\n")
            repo.commit("fix: weaken helper")
            repo.write("tests/helper.py", "def helper():\n    return 1\n")
            repo.commit("revert: restore helper")

        def restored_in_working_tree(repo):
            repo.write("tests/helper.py", "weakened\n")
            repo.commit("fix: weaken helper")
            repo.write("tests/helper.py", "def helper():\n    return 1\n")

        for change in (restored_by_later_commit, restored_in_working_tree):
            with self.subTest(change=change.__name__):
                sandbox = self.sandbox()
                repo, sha = standard_repo(sandbox)
                change(repo)
                repo.write("tests/test_app.py", "weakened\n")  # a real violation, so the run reports something
                self.assertViolated(run_frozen(sandbox, repo.root, "DEMO-1"), sha, ["tests/test_app.py"],
                                    f"{change.__name__}: the restored tests/helper.py must not be listed")

    def test_each_differing_path_is_listed_once_sorted_after_the_header(self):
        sandbox = self.sandbox()
        repo = sandbox.repo()
        repo.write("keep.txt", "base\n")
        repo.commit("chore: base")
        for rel in ("z.py", "a/x.py", "m.py", "c.txt", "B.py"):  # no "b.py": macOS file names are case-insensitive
            repo.write(rel, f"{rel} frozen\n")
        sha = repo.commit("test: DEMO-1 freeze")
        repo.write("z.py", "changed in a commit\n")
        repo.git("rm", "-q", "c.txt")
        repo.commit("chore: later work")
        repo.write("z.py", "changed again and staged\n")
        repo.stage("z.py")
        repo.write("z.py", "changed a third time, unstaged\n")
        repo.write("a/x.py", "changed, unstaged\n")
        repo.write("B.py", "changed, unstaged\n")  # byte order puts "B.py" before "a/x.py"
        repo.write("keep.txt", "not frozen\n")
        self.assertViolated(run_frozen(sandbox, repo.root, "DEMO-1"), sha, ["B.py", "a/x.py", "c.txt", "z.py"],
                            "z.py changed three ways, B.py and a/x.py changed, c.txt deleted; byte order")

    def test_paths_with_spaces_or_non_ascii_are_printed_literally(self):
        names = ["café.py", "dir with space/my file.py", "日本語.py"]  # already in sorted order
        sandbox = self.sandbox()
        repo = sandbox.repo()
        repo.write("keep.txt", "base\n")
        repo.commit("chore: base")
        for rel in names + ["plain.py"]:
            repo.write(rel, "frozen\n")
        sha = repo.commit("test: DEMO-1 freeze")
        for rel in names:
            repo.write(rel, "changed\n")
        self.assertViolated(run_frozen(sandbox, repo.root, "DEMO-1"), sha,
                            [unicodedata.normalize("NFC", n) for n in names],
                            "paths must be printed verbatim, not quoted or escaped")


# ---------------------------------------------------------------- which files are frozen


class FrozenSetIsWhatTheTestCommitAddedOrModified(FrozenTestCase):
    def test_files_deleted_by_the_test_commit_are_not_frozen(self):
        sandbox = self.sandbox()
        repo = sandbox.repo()
        repo.write("tests/test_old.py", "old\n")
        repo.commit("chore: base")
        repo.git("rm", "-q", "tests/test_old.py")
        repo.write("tests/test_new.py", "new\n")
        sha = repo.commit("test: DEMO-1 replace old tests")
        repo.write("tests/test_old.py", "brought back with different content\n")
        repo.commit("chore: bring old test back")
        self.assertOk(run_frozen(sandbox, repo.root, "DEMO-1"), sha, "a file the test commit deleted is not frozen")

    def test_root_test_commit_works(self):
        for violated in (False, True):
            with self.subTest(frozen_file_changed=violated):
                sandbox = self.sandbox()
                repo = sandbox.repo()
                repo.write("tests/test_a.py", "frozen\n")
                sha = repo.commit("test: DEMO-1 first tests")
                repo.write("src/app.py", "code\n")
                repo.commit("feat: add app")
                if violated:
                    repo.write("tests/test_a.py", "weakened\n")
                run = run_frozen(sandbox, repo.root, "DEMO-1")
                if violated:
                    self.assertViolated(run, sha, ["tests/test_a.py"], "root test commit, frozen file changed")
                else:
                    self.assertOk(run, sha, "root test commit, frozen files untouched")

    def test_merge_test_commit_exits_two_naming_merge_commit(self):
        sandbox = self.sandbox()
        repo = sandbox.repo()
        repo.write("base.txt", "base\n")
        repo.commit("chore: base")
        repo.git("checkout", "-q", "-b", "side")
        repo.write("tests/test_side.py", "side\n")
        repo.commit("chore: side work")
        repo.git("checkout", "-q", "main")
        repo.write("main.txt", "main\n")
        repo.commit("chore: main work")
        repo.git("merge", "-q", "--no-ff", "--no-edit", "-m", "test: DEMO-1 merged tests", "side")
        run = run_frozen(sandbox, repo.root, "DEMO-1")
        self.assertEqual(run.code, 2, f"a merge test commit must exit 2{run.describe()}")
        self.assertIn("merge commit", run.err, f"stderr must say 'merge commit'{run.describe()}")

    def test_running_from_a_subdirectory_matches_running_from_the_root(self):
        def untouched(repo):
            return []

        def violated(repo):
            repo.write("tests/test_app.py", "weakened\n")
            os.remove(repo.path("tests/helper.py"))
            return ["tests/helper.py", "tests/test_app.py"]

        for change in (untouched, violated):
            with self.subTest(state=change.__name__):
                sandbox = self.sandbox()
                repo, sha = standard_repo(sandbox)
                os.makedirs(repo.path("src/deep/er"))
                differing = change(repo)
                from_root = run_frozen(sandbox, repo.root, "DEMO-1")
                for cwd in ("tests", "src/deep/er"):
                    with self.subTest(cwd=cwd):
                        run = run_frozen(sandbox, repo.path(cwd), "DEMO-1")
                        if differing:
                            self.assertViolated(run, sha, differing, f"run from {cwd}")
                        else:
                            self.assertOk(run, sha, f"run from {cwd}")
                        self.assertEqual((run.code, run.out_bytes, run.err_bytes),
                                         (from_root.code, from_root.out_bytes, from_root.err_bytes),
                                         f"run from {cwd} differs from the root run:\n"
                                         f"root:{from_root.describe()}\nsub:{run.describe()}")


# ---------------------------------------------------------------- no single test commit


class NoSingleTestCommitIsAnError(FrozenTestCase):
    def test_bad_argument_count_or_empty_argument_prints_usage(self):
        for name, args in {"no argument": [], "two arguments": ["DEMO-1", "DEMO-2"], "empty argument": [""]}.items():
            with self.subTest(case=name):
                sandbox = self.sandbox()
                repo, _ = standard_repo(sandbox)
                run = run_frozen(sandbox, repo.root, *args)
                self.assertCannotStart(run, name)
                self.assertTrue(run.err.startswith("usage: frozen <TICKET>"),
                                f"{name}: stderr must start with the usage line{run.describe()}")

    def test_outside_a_work_tree_says_not_a_git_work_tree(self):
        with self.subTest(case="not a repo"):
            sandbox = self.sandbox()
            os.makedirs(sandbox.path("plain"))
            run = run_frozen(sandbox, sandbox.path("plain"), "DEMO-1")
            self.assertCannotStart(run, "not a repo")
            self.assertIn("not a git work tree", run.err, f"stderr must explain{run.describe()}")
        with self.subTest(case="bare repo"):
            sandbox = self.sandbox()
            subprocess.run(["git", "init", "-q", "--bare", sandbox.path("bare.git")], env=sandbox.env, check=True)
            run = run_frozen(sandbox, sandbox.path("bare.git"), "DEMO-1")
            self.assertCannotStart(run, "bare repo")
            self.assertIn("not a git work tree", run.err, f"stderr must explain{run.describe()}")

    def test_unborn_head_or_no_reachable_match_says_no_test_commit(self):
        def unborn_head(repo):
            repo.write("tests/test_a.py", "staged only\n")
            repo.stage("tests/test_a.py")

        def no_matching_commit(repo):
            repo.write("a.txt", "a\n")
            repo.commit("chore: base")
            repo.write("b.txt", "b\n")
            repo.commit("test: DEMO-2 other ticket")

        def match_only_on_an_unreachable_branch(repo):
            repo.write("a.txt", "a\n")
            repo.commit("chore: base")
            repo.git("checkout", "-q", "-b", "side")
            repo.write("tests/test_a.py", "x\n")
            repo.commit("test: DEMO-1 on a side branch")
            repo.git("checkout", "-q", "main")

        for build in (unborn_head, no_matching_commit, match_only_on_an_unreachable_branch):
            with self.subTest(case=build.__name__):
                sandbox = self.sandbox()
                repo = sandbox.repo()
                build(repo)
                run = run_frozen(sandbox, repo.root, "DEMO-1")
                self.assertCannotStart(run, build.__name__)
                self.assertIn("no test commit for DEMO-1", run.err, f"stderr must explain{run.describe()}")

    def test_several_reachable_matches_list_each_sha_on_its_own_line(self):
        sandbox = self.sandbox()
        repo = sandbox.repo()
        repo.write("a.txt", "a\n")
        repo.commit("chore: base")
        repo.write("tests/test_a.py", "a\n")
        first = repo.commit("test: DEMO-1 first attempt")
        repo.write("tests/test_b.py", "b\n")
        second = repo.commit("test: DEMO-1 second attempt")
        run = run_frozen(sandbox, repo.root, "DEMO-1")
        self.assertCannotStart(run, "two matching commits")
        err_lines = run.err.splitlines()
        for sha, other in ((first, second), (second, first)):
            with self.subTest(sha=sha):
                holding = [line for line in err_lines if sha in line]
                self.assertEqual(len(holding), 1, f"{sha} must appear on exactly one stderr line{run.describe()}")
                self.assertNotIn(other, holding[0], f"each SHA needs its own line{run.describe()}")


# ---------------------------------------------------------------- subject matching


class TestCommitSubjectMatching(FrozenTestCase):
    def repo_with_real_and_decoy(self, real_subject, decoy_subject, decoy_body=None):
        """A real test commit, then a later decoy commit touching an unrelated file."""
        sandbox = self.sandbox()
        repo = sandbox.repo()
        repo.write("base.txt", "base\n")
        repo.commit("chore: base")
        repo.write("tests/t.py", "frozen\n")
        sha = repo.commit(real_subject)
        repo.write("unrelated.txt", "decoy\n")
        repo.commit(decoy_subject, body=decoy_body)
        return sandbox, repo, sha

    def repo_with_only(self, subject, body=None):
        sandbox = self.sandbox()
        repo = sandbox.repo()
        repo.write("tests/t.py", "x\n")
        sha = repo.commit(subject, body=body)
        return sandbox, repo, sha

    def assertNotAMatch(self, ticket, subject, body=None):
        """`subject` neither collides with a real test commit nor counts on its own."""
        sandbox, repo, sha = self.repo_with_real_and_decoy(f"test: {ticket} real", subject, decoy_body=body)
        self.assertOk(run_frozen(sandbox, repo.root, ticket), sha,
                      f"{subject!r} must not match {ticket} (else there would be two test commits)")
        sandbox, repo, _ = self.repo_with_only(subject, body=body)
        run = run_frozen(sandbox, repo.root, ticket)
        self.assertCannotStart(run, f"{subject!r} alone")
        self.assertIn(f"no test commit for {ticket}", run.err, f"{subject!r} alone must not match{run.describe()}")

    def test_subject_matches_only_when_exact_or_followed_by_a_single_space(self):
        for subject in ("test: BEHAVE-1", "test: BEHAVE-1 add tests"):
            with self.subTest(matching=subject):
                sandbox, repo, sha = self.repo_with_only(subject)
                self.assertOk(run_frozen(sandbox, repo.root, "BEHAVE-1"), sha, f"{subject!r} must match")
        for subject in ("test: BEHAVE-1x", "test: BEHAVE-1-2 x", "test:  BEHAVE-1 x", "test:BEHAVE-1 x",
                        "retest: BEHAVE-1 x", "test: BEHAVE-1\tx"):
            with self.subTest(not_matching=subject):
                self.assertNotAMatch("BEHAVE-1", subject)

    def test_near_miss_subjects_do_not_match(self):
        for subject in ("test: BEHAVE-10 x", "test: BEHAVE-1: x", "Test: BEHAVE-1 x"):
            with self.subTest(subject=subject):
                self.assertNotAMatch("BEHAVE-1", subject)

    def test_ticket_is_matched_literally(self):
        self.assertNotAMatch("A.B", "test: AxB y")

    def test_message_body_is_never_matched(self):
        self.assertNotAMatch("BEHAVE-1", "chore: tidy", body="test: BEHAVE-1\n\ntest: BEHAVE-1 sneaky body line")


# ---------------------------------------------------------------- read-only


class FrozenIsReadOnly(FrozenTestCase):
    def observe(self, repo):
        with open(repo.path(".git/index"), "rb") as f:
            index = f.read()
        no_locks = {"GIT_OPTIONAL_LOCKS": "0"}  # so observing does not itself refresh the index
        return {
            "HEAD": repo.git("rev-parse", "HEAD", extra_env=no_locks),
            "git status --porcelain": repo.git("status", "--porcelain", extra_env=no_locks),
            ".git/index bytes": index,
        }

    def git_dir_entries(self, repo):
        git_dir = repo.path(".git")
        entries = set()
        for dirpath, dirnames, filenames in os.walk(git_dir):
            for name in dirnames + filenames:
                entries.add(os.path.relpath(os.path.join(dirpath, name), git_dir))
        return entries

    def test_repo_state_and_dot_git_are_unchanged_by_a_run(self):
        def clean_with_dirty_tree(sandbox):
            repo, sha = standard_repo(sandbox)
            repo.write("README.md", "staged\n")
            repo.stage("README.md")
            repo.write("src/app.py", "unstaged\n")
            repo.write("untracked.txt", "x\n")
            return repo, lambda run: self.assertOk(run, sha, "dirty tree outside frozen files")

        def violated(sandbox):
            repo, sha = standard_repo(sandbox)
            repo.write("tests/test_app.py", "weakened\n")
            repo.stage("tests/test_app.py")
            repo.write("tests/helper.py", "weakened\n")
            return repo, lambda run: self.assertViolated(run, sha, ["tests/helper.py", "tests/test_app.py"],
                                                         "staged and unstaged frozen edits")

        def stale_index_stat_info(sandbox):
            repo, sha = standard_repo(sandbox)
            fixed = 1_000_000_000 * 10**9
            for rel in ("tests/test_app.py", "tests/helper.py", "README.md"):
                os.utime(repo.path(rel), ns=(fixed, fixed))  # same content, stale stat data in the index
            return repo, lambda run: self.assertOk(run, sha, "only stat data changed")

        def two_matching_commits(sandbox):
            repo, _ = standard_repo(sandbox)
            repo.write("tests/test_more.py", "more\n")
            repo.commit("test: DEMO-1 again")
            return repo, lambda run: self.assertCannotStart(run, "two matching commits")

        for build in (clean_with_dirty_tree, violated, stale_index_stat_info, two_matching_commits):
            with self.subTest(state=build.__name__):
                sandbox = self.sandbox()
                repo, check_verdict = build(sandbox)
                state_before, entries_before = self.observe(repo), self.git_dir_entries(repo)
                run = run_frozen(sandbox, repo.root, "DEMO-1")
                state_after, entries_after = self.observe(repo), self.git_dir_entries(repo)
                for key in state_before:
                    self.assertEqual(state_after[key], state_before[key], f"{key} changed{run.describe()}")
                self.assertEqual(sorted(entries_after - entries_before), [],
                                 f"frozen created files inside .git{run.describe()}")
                # precondition: frozen actually ran and gave its verdict for this state
                check_verdict(run)


if __name__ == "__main__":
    unittest.main()
