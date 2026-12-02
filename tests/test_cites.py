"""Tests for `scripts/cites <record.md>`, driven only through its CLI in real temp dirs and git repos."""

import os
import stat
import subprocess
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CITES = os.path.join(REPO_ROOT, "scripts", "cites")

# Only a guard against a hang (e.g. cites opening a FIFO for reading); no test measures time.
HANG_GUARD_SECONDS = 60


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
        "LC_ALL": "C",  # Python runs in UTF-8 mode under the C locale, whatever the developer's locale is
    })
    return env


class Sandbox:
    """A temp directory acting as the ceiling for git repository discovery, with its own HOME."""

    def __init__(self, testcase):
        self._tmp = tempfile.TemporaryDirectory()
        testcase.addCleanup(self._tmp.cleanup)
        self.root = os.path.realpath(self._tmp.name)
        self.home = os.path.join(self.root, "home")
        os.makedirs(os.path.join(self.home, ".config"))
        self.env = isolated_env(self.root, self.home)

    def path(self, rel):
        return os.path.join(self.root, rel)

    def mkdir(self, rel):
        os.makedirs(self.path(rel), exist_ok=True)
        return self.path(rel)

    def write(self, rel, content):
        """Write str (as UTF-8, newlines untranslated) or bytes; returns the absolute path."""
        full = self.path(rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as f:
            f.write(content.encode("utf-8") if isinstance(content, str) else content)
        return full

    def git_repo(self, rel):
        root = self.mkdir(rel)
        proc = subprocess.run(["git", "init", "-q", "-b", "main"], cwd=root, env=self.env, capture_output=True)
        if proc.returncode != 0:
            raise RuntimeError(f"fixture git init failed: {proc.stderr.decode(errors='replace')}")
        return root


class Run:
    def __init__(self, proc):
        self.code = proc.returncode
        self.out_bytes = proc.stdout
        self.err_bytes = proc.stderr
        self.out = proc.stdout.decode("utf-8", "replace")
        self.err = proc.stderr.decode("utf-8", "replace")

    def describe(self):
        return f"\n--- exit: {self.code}\n--- stdout:\n{self.out}--- stderr:\n{self.err}---"


def run_cites(sandbox, cwd, *args):
    try:
        proc = subprocess.run(["/bin/sh", CITES, *args], cwd=cwd, env=sandbox.env, capture_output=True,
                              stdin=subprocess.DEVNULL, timeout=HANG_GUARD_SECONDS)
    except subprocess.TimeoutExpired as e:
        raise AssertionError(f"cites never exited (did it block reading a FIFO?): args={args}") from e
    return Run(proc)


def record_text(lines, endings=None):
    """Join record lines; `endings` maps a 1-based line number to its terminator (default "\\n")."""
    endings = endings or {}
    return "".join(line + endings.get(n, "\n") for n, line in enumerate(lines, start=1))


class CitesTestCase(unittest.TestCase):
    maxDiff = None

    def sandbox(self):
        return Sandbox(self)

    def assertOk(self, run, why):
        self.assertEqual(run.code, 0, f"{why}: expected exit 0{run.describe()}")
        self.assertEqual(run.out_bytes, b"OK\n", f"{why}: stdout must be exactly 'OK\\n'{run.describe()}")
        self.assertEqual(run.err_bytes, b"", f"{why}: stderr must be empty{run.describe()}")

    def assertReported(self, run, expected_lines, why):
        self.assertEqual(run.code, 1, f"{why}: a record with broken cites must exit 1{run.describe()}")
        self.assertEqual(run.err_bytes, b"", f"{why}: stderr must be empty{run.describe()}")
        self.assertNotIn("OK", run.out.split("\n"), f"{why}: stdout must not contain an 'OK' line{run.describe()}")
        self.assertEqual(run.out.split("\n")[:-1], expected_lines,
                         f"{why}: expected exactly these '<record-line>: <cite>: <reason>' lines, "
                         f"in record order{run.describe()}")
        self.assertEqual(run.out, "".join(line + "\n" for line in expected_lines),
                         f"{why}: each report must be one newline-terminated stdout line{run.describe()}")


# ---------------------------------------------------------------- valid record


class ValidCitationsPass(CitesTestCase):
    def test_record_whose_every_citation_resolves_from_the_top_prints_only_ok(self):
        sb = self.sandbox()
        sb.git_repo("repo")
        sb.write("repo/top.txt", "one\ntwo\nthree\n")
        sb.mkdir("repo/docs")
        sb.write("repo/nonl.txt", "x\ny\nz")  # 3 lines, no trailing newline
        sb.write("repo/with space.txt", "w\n")
        sb.write("repo/a:b.txt", "colon\n")
        os.symlink("top.txt", sb.path("repo/link.txt"))
        cwd = sb.mkdir("repo/sub")  # cites runs here; none of the relative cites exist relative to it
        absolute = sb.write("outside/abs.txt", "a\nb\n")
        sb.write("home/notes.txt", "note\n")
        sb.write("sibling.txt", "s\n")  # ../sibling.txt from the top; repo/sibling.txt does not exist
        record = sb.write("records/record.md", record_text([
            "# Design record",
            "",
            "Top-level file [verified: top.txt] and a directory [verified: docs].",
            "Lines [verified: top.txt:2] and a range to the last line [verified: top.txt:1-3].",
            "No trailing newline [verified: nonl.txt:3] and [verified: nonl.txt:2-3].",
            f"Absolute [verified: {absolute}:2].",
            "Home [verified: ~/notes.txt:1].",
            "Up from the top [verified: ../sibling.txt:1].",
            "Symlink [verified: link.txt:3].",
            "Space [verified: with space.txt:1].",
            "Colon [verified: a:b.txt:1].",
            "Several [verified:  top.txt:1 ,  nonl.txt , docs  ].",
            "Two tags [verified: top.txt] and [verified: nonl.txt:1].",
            "Same cite twice [verified: top.txt:2] [verified: top.txt:2].",
            "Command [verified: cmd: kubectl get deploy -n x, y].",
            "Command after spaces [verified:    cmd: kubectl get deploy -n x, y  ].",
        ]))

        run = run_cites(sb, cwd, record)

        self.assertOk(run, "every cite is valid, and the cmd: tags (whose ', y' names no file) must be "
                           "skipped whole without splitting on commas")


class TextWithoutTagSyntaxPasses(CitesTestCase):
    def test_lookalike_tags_are_not_citations(self):
        sb = self.sandbox()
        sb.git_repo("repo")
        record = sb.write("records/record.md", record_text([
            "# Design record",
            "Plain prose with no tags at all.",
            "Capitalised [Verified: missing.txt] is not a tag.",
            "No colon [verified missing.txt] is not a tag.",
            "A tag [verified: that opens on one line and",
            "names missing.txt] on the next is not a tag.",
        ]))

        run = run_cites(sb, sb.path("repo"), record)

        self.assertOk(run, "a record with no valid tag syntax")


# ---------------------------------------------------------------- broken citations


class BrokenCitationsAreReported(CitesTestCase):
    def test_each_broken_cite_is_one_line_in_record_order(self):
        sb = self.sandbox()
        sb.git_repo("repo")
        sb.write("repo/ok.txt", "one\ntwo\n")
        sb.write("repo/a.txt", "a\n")
        sb.write("repo/b.txt", "b\n")
        sb.write("repo/x", "1\n2\n3\n4\n5\n")  # so x:1- or x:<non-ASCII 3> misread as a line of x would pass
        os.symlink("no-such-target", sb.path("repo/dangling"))
        cwd = sb.mkdir("repo/sub")
        sb.write("repo/sub/only-here.txt", "here\n")
        missing_abs = sb.path("nowhere/abs.txt")
        arabic_three = "x:\u0663"  # ARABIC-INDIC DIGIT THREE: not an ASCII digit
        lines = [
            "# Record\fwith a form feed",                                                     # 1 (CRLF)
            "Missing [verified:  missing.txt ] next to valid [verified: ok.txt:1].",          # 2
            "Only in the subdirectory\f[verified: only-here.txt].",                           # 3
            f"Absolute [verified: {missing_abs}].",                                           # 4
            "Broken symlink [verified: dangling] and valid [verified: ok.txt:1-2].",           # 5 (CRLF)
            "URL\x85here [verified: https://example.com/x].",                                 # 6
            f"No line reference [verified: x:, x:1-, ok.txt:2, x:-3, {arabic_three}].",       # 7
            "Empty [verified: ] and [verified:].",                                            # 8
            "Whitespace only [verified:  \t  ].",                                             # 9 (CRLF)
            "Empty item [verified: a.txt,,b.txt] and trailing comma [verified: a.txt,].",     # 10
            "Repeated [verified: zeta.txt, gone.txt] [verified: gone.txt].",                  # 11
            "Nested [verified: absent.txt [verified: missing.txt].",                          # 12
            "```",                                                                            # 13 (CRLF)
            "[verified: fenced-missing.txt]",                                                 # 14
            "```",                                                                            # 15
            "Inline `[verified: inline-missing.txt]` code.",                                  # 16
            "Written forms [verified: ./missing.txt, ~/missing.txt].",                        # 17
        ]
        record = sb.write("records/record.md", record_text(lines, endings={1: "\r\n", 5: "\r\n", 9: "\r\n",
                                                                            13: "\r\n"}))

        run = run_cites(sb, cwd, record)

        self.assertReported(run, [
            "2: missing.txt: not found",
            "3: only-here.txt: not found",
            f"4: {missing_abs}: not found",
            "5: dangling: not found",
            "6: https://example.com/x: not found",
            "7: x:: not found",
            "7: x:1-: not found",
            "7: x:-3: not found",
            f"7: {arabic_three}: not found",
            "8: : empty cite",
            "8: : empty cite",
            "9: : empty cite",
            "10: : empty cite",
            "10: : empty cite",
            "11: zeta.txt: not found",
            "11: gone.txt: not found",
            "11: gone.txt: not found",
            "12: missing.txt: not found",
            "14: fenced-missing.txt: not found",
            "16: inline-missing.txt: not found",
            "17: ./missing.txt: not found",
            "17: ~/missing.txt: not found",
        ], "broken cites (lines counted by \\n only, despite form feeds, \\x85 and CRLF)")


class BadLineReferencesAreReported(CitesTestCase):
    def test_each_bad_line_reference_gets_exactly_its_first_applicable_reason(self):
        sb = self.sandbox()
        repo = sb.git_repo("repo")
        sb.write("repo/f", "1\n2\n3\n4\n5\n")  # 5 lines, ends with a newline
        sb.write("repo/g", "a\nb\nc")  # 3 lines, no trailing newline
        sb.write("repo/empty", "")
        sb.write("repo/mixed", b"a\fb\x85c\rd\xff\n")  # form feed, \x85, \r, non-UTF-8: one newline byte, 1 line
        sb.mkdir("repo/dir")
        os.mkfifo(sb.path("repo/fifo"))
        why = ("bad line references (one reason each, first in the order not found, is a directory, "
               "not a regular file, cannot be read, line 0 is invalid, range start after end, beyond end of file)")

        with self.subTest(case="readable or non-regular files"):
            cases = [  # (cite, reason); None means a valid cite, which prints nothing
                ("f:0", "line 0 is invalid"),
                ("f:4-2", "range start after end"),
                ("f:6", "line 6 beyond end of file (5 lines)"),
                ("g:4", "line 4 beyond end of file (3 lines)"),
                ("empty:1", "line 1 beyond end of file (0 lines)"),
                ("f:2-7", "line 7 beyond end of file (5 lines)"),
                ("mixed:2", "line 2 beyond end of file (1 lines)"),
                ("mixed:1", None),
                ("dir:1", "is a directory"),
                ("fifo:1", "not a regular file"),
                ("/dev/null:1", "not a regular file"),
                ("missing.txt:0", "not found"),
                ("dir:0", "is a directory"),
                ("dir:5-2", "is a directory"),
                ("fifo:0", "not a regular file"),
                ("f:0-3", "line 0 is invalid"),
                ("f:0-9", "line 0 is invalid"),
                ("f:9-3", "range start after end"),
            ]
            record = sb.write("records/record.md", record_text(
                ["# Record"] + [f"Cite [verified: {cite}]." for cite, _ in cases]))

            run = run_cites(sb, repo, record)

            self.assertReported(run, [f"{n}: {cite}: {reason}" for n, (cite, reason) in enumerate(cases, start=2)
                                      if reason is not None], why)

        with self.subTest(case="file without read permission"):
            if os.geteuid() == 0:
                self.skipTest("root can read a file without read permission")
            locked = sb.write("repo/locked", "1\n2\n3\n")
            os.chmod(locked, 0)
            self.addCleanup(os.chmod, locked, stat.S_IRUSR | stat.S_IWUSR)
            self.assertFalse(os.access(locked, os.R_OK), "precondition: the fixture file must be unreadable")
            record = sb.write("records/locked.md", record_text([
                "# Record",
                "Cite [verified: locked:1].",
                "Cite [verified: locked:0].",
            ]))

            run = run_cites(sb, repo, record)

            self.assertReported(run, ["2: locked:1: cannot be read", "3: locked:0: cannot be read"], why)


# ---------------------------------------------------------------- outside a work tree


class OutsideAWorkTreeCitesResolveAgainstTheCurrentDirectory(CitesTestCase):
    def test_cite_next_to_the_record_but_not_in_the_current_directory_is_not_found(self):
        sb = self.sandbox()
        cwd = sb.mkdir("cwd")
        sb.write("cwd/here.txt", "here\n")
        sb.write("records/beside.txt", "beside\n")
        record = sb.write("records/record.md", record_text([
            "# Record",
            "In the current directory [verified: here.txt].",
            "Next to the record [verified: beside.txt].",
        ]))

        run = run_cites(sb, cwd, record)

        self.assertReported(run, ["3: beside.txt: not found"], "no work tree: resolve against the current directory")


# ---------------------------------------------------------------- unreadable record


class UnreadableRecordIsAUsageError(CitesTestCase):
    def assertCannotReadRecord(self, sb, reason, records_dir, name):
        """The record named `name` in `records_dir` fails with `reason`, given absolute and relative."""
        for form, cwd, arg in (("absolute argument", sb.path("cwd"), os.path.join(records_dir, name)),
                               ("relative argument", records_dir, name)):
            with self.subTest(argument=form):
                run = run_cites(sb, cwd, arg)
                why = f"record that {reason} ({form})"
                self.assertEqual(run.code, 2, f"{why}: must exit 2{run.describe()}")
                self.assertEqual(run.out_bytes, b"", f"{why}: stdout must be empty{run.describe()}")
                self.assertEqual(run.err, f"cites: {arg}: {reason}\n",
                                 f"{why}: stderr must be exactly 'cites: <path>: {reason}\\n' "
                                 f"with the argument as given{run.describe()}")

    def test_bad_arguments_or_unreadable_record_exit_2_with_empty_stdout(self):
        sb = self.sandbox()
        cwd = sb.mkdir("cwd")
        records = sb.mkdir("records")
        a = sb.write("records/a.md", "# A\n")
        b = sb.write("records/b.md", "# B\n")
        sb.mkdir("records/a-directory")
        sb.write("records/latin1.md", b"# Caf\xe9 [verified: a.md]\n")

        for name, args in {"no argument": [], "two arguments": [a, b]}.items():
            with self.subTest(case=name):
                run = run_cites(sb, cwd, *args)
                self.assertEqual(run.code, 2, f"{name}: must exit 2{run.describe()}")
                self.assertEqual(run.out_bytes, b"", f"{name}: stdout must be empty{run.describe()}")
                self.assertTrue(run.err.startswith("usage: cites <record.md>"),
                                f"{name}: stderr must start with the usage line{run.describe()}")

        for reason, name in {"does not exist": "missing.md", "is a directory": "a-directory",
                             "not UTF-8": "latin1.md"}.items():
            with self.subTest(case=reason):
                self.assertCannotReadRecord(sb, reason, records, name)

        with self.subTest(case="cannot be read"):
            if os.geteuid() == 0:
                self.skipTest("root can read a file without read permission")
            unreadable = sb.write("records/unreadable.md", "# U\n")
            os.chmod(unreadable, 0)
            self.addCleanup(os.chmod, unreadable, stat.S_IRUSR | stat.S_IWUSR)
            self.assertFalse(os.access(unreadable, os.R_OK), "precondition: the fixture file must be unreadable")
            self.assertCannotReadRecord(sb, "cannot be read", records, "unreadable.md")


if __name__ == "__main__":
    unittest.main()
