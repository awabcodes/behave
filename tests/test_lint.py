"""Tests for `scripts/lint <spec.yaml>`, driven only through its CLI."""

import json
import os
import re
import stat
import subprocess
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LINT = os.path.join(REPO_ROOT, "scripts", "lint")


# ---------------------------------------------------------------- fixtures


class Raw(str):
    """A YAML scalar written verbatim (e.g. an unquoted date)."""


def _scalar(value):
    if isinstance(value, Raw):
        return str(value)
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    raise TypeError(f"fixture cannot emit {value!r}")


def _emit(value, indent):
    pad = "  " * indent
    if isinstance(value, dict):
        if not value:
            return " {}\n"
        return "\n" + "".join(f"{pad}{k}:" + _emit(v, indent + 1) for k, v in value.items())
    if isinstance(value, list):
        if not value:
            return " []\n"
        return "\n" + "".join(f"{pad}-" + _emit(item, indent + 1) for item in value)
    return " " + _scalar(value) + "\n"


def to_yaml(spec):
    """Emit a top-level mapping as block YAML; strings are double-quoted."""
    return "".join(f"{k}:" + _emit(v, 1) for k, v in spec.items())


def base_spec():
    """A spec in which every field is valid (no nfr behavior, so no_nfr_reason is set)."""
    return {
        "ticket": "DEMO-1",
        "status": "draft",
        "problem": "The widget crashes on empty input.",
        "success_signal": "No crash reports for empty input.",
        "constraints": ["stdlib only"],
        "tradeoffs": ["slower start-up in exchange for simpler code"],
        "non_goals": ["supporting Python 2"],
        "assumptions": ["Python 3 is installed"],
        "no_nfr_reason": "The change makes no performance, security, or reliability promise.",
        "test_cmds": {
            "unit": "python -m unittest",
            "integration": "python -m unittest discover -s it",
        },
        "behaviors": [
            {
                "id": "B1",
                "tag": "happy",
                "kind": "change",
                "method": "unit",
                "given": "a widget with input",
                "when": "the widget runs",
                "then": [
                    "it exits 0",
                    {"text": "it writes the result file", "method": "integration",
                     "tradeoff": "a slower write in exchange for durability"},
                ],
                "fakes": [
                    {
                        "what": "the payment gateway",
                        "category": "third-party",
                        "why": "it charges real money",
                    }
                ],
            },
            {
                "id": "B2",
                "tag": "failure",
                "kind": "preserve",
                "method": "unit",
                "given": "a widget with empty input",
                "when": "the widget runs",
                "then": ["it exits 1"],
            },
        ],
    }


def nfr_behavior(then, fakes=None, bid="B3"):
    behavior = {
        "id": bid,
        "tag": "nfr",
        "kind": "change",
        "method": "unit",
        "given": "a large input",
        "when": "the widget runs",
        "then": then,
    }
    if fakes is not None:
        behavior["fakes"] = fakes
    return behavior


TIME_FAKE = {"what": "the clock", "category": "time", "why": "tests must not wait on real time"}

_TOKEN = re.compile(r"([^.\[\]]+)|\[(\d+)\]")


def _parse_path(path):
    tokens = []
    for name, index in _TOKEN.findall(path):
        tokens.append(int(index) if index else name)
    return tokens


def set_path(spec, path, value):
    *parents, last = _parse_path(path)
    node = spec
    for token in parents:
        node = node[token]
    node[last] = value
    return spec


def del_path(spec, path):
    *parents, last = _parse_path(path)
    node = spec
    for token in parents:
        node = node[token]
    del node[last]
    return spec


def spec_with(path, value):
    return set_path(base_spec(), path, value)


def spec_without(*paths):
    spec = base_spec()
    for path in paths:
        del_path(spec, path)
    return spec


def duplicate_line(text, line, extra):
    """Insert `extra` right after the single occurrence of `line`."""
    if text.count(line) != 1:
        raise ValueError(f"fixture line {line!r} must occur exactly once")
    return text.replace(line, line + extra)


# ---------------------------------------------------------------- running lint


class Result:
    def __init__(self, proc):
        self.code = proc.returncode
        self.out_bytes = proc.stdout
        self.err_bytes = proc.stderr
        self.out = proc.stdout.decode("utf-8", "replace")
        self.err = proc.stderr.decode("utf-8", "replace")
        self.lines = self.out.splitlines()

    def errors(self):
        """(path, message) for each stdout line."""
        return [tuple(line.partition(": ")[::2]) for line in self.lines]

    def paths(self):
        return [path for path, _ in self.errors()]

    def describe(self):
        return f"\n--- exit: {self.code}\n--- stdout:\n{self.out}--- stderr:\n{self.err}---"


def run_lint(*args):
    return Result(subprocess.run([LINT, *args], capture_output=True))


def lint_text(text):
    """Write `text` (str or bytes) to a fresh temp spec file and lint it."""
    data = text.encode("utf-8") if isinstance(text, str) else text
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "spec.yaml")
        with open(path, "wb") as f:
            f.write(data)
        return run_lint(path)


def lint_spec(spec):
    return lint_text(to_yaml(spec))


ERROR_LINE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*|\[\d+\])*: \S.*$")


class LintTestCase(unittest.TestCase):
    maxDiff = None

    def assertAccepted(self, result, why):
        self.assertEqual(
            (result.code, result.out, result.err), (0, "OK\n", ""),
            f"{why}: expected exit 0, stdout 'OK\\n', empty stderr{result.describe()}",
        )

    def assertRejected(self, result):
        """Everything promised for any readable spec that breaks a rule."""
        self.assertEqual(result.code, 1, f"a spec breaking a rule must exit 1{result.describe()}")
        self.assertEqual(result.err, "", f"rule errors must not write to stderr{result.describe()}")
        self.assertTrue(result.lines, f"rule errors must be printed on stdout{result.describe()}")
        for line in result.lines:
            self.assertRegex(line, ERROR_LINE, f"each error must be one '<path>: <message>' line{result.describe()}")

    def assertErrorAt(self, result, path, containing=None):
        self.assertRejected(result)
        messages = [msg for p, msg in result.errors() if p == path]
        if containing is not None:
            messages = [msg for msg in messages if containing in msg]
        wanted = f"an error line '{path}: ...'" + (f" containing {containing!r}" if containing else "")
        self.assertTrue(messages, f"expected {wanted}{result.describe()}")

    def assertErrorLine(self, result, line):
        self.assertRejected(result)
        self.assertIn(line, result.lines, f"expected the exact line {line!r}{result.describe()}")

    def assertErrorContaining(self, result, text):
        self.assertRejected(result)
        self.assertTrue([line for line in result.lines if text in line],
                        f"expected an error containing {text!r}{result.describe()}")


# ---------------------------------------------------------------- happy path


class ValidSpecIsAccepted(LintTestCase):
    def test_valid_spec_exits_zero_printing_only_ok(self):
        with_nfr = spec_without("no_nfr_reason")
        with_nfr["behaviors"].append(
            nfr_behavior(["responds within 200 ms", {"text": "uses under 50 MB", "method": "unit"}],
                         fakes=[TIME_FAKE])
        )
        minimal = {
            "ticket": "X",
            "problem": "It is broken.",
            "success_signal": "It works.",
            "test_cmds": {"e2e": "make e2e"},
            "behaviors": [
                {"id": "B1", "tag": "failure", "kind": "change", "method": "e2e",
                 "given": "bad input", "when": "it runs", "then": ["it refuses"]},
                {"id": "B2", "tag": "nfr", "kind": "preserve", "given": "1000 rows", "when": "it runs",
                 "then": [{"text": "memory stays flat", "method": "e2e"}]},
            ],
        }
        empty_lists = base_spec()
        for key in ("constraints", "tradeoffs", "non_goals", "assumptions"):
            empty_lists[key] = []
        specs = {
            "every optional field set": base_spec(),
            "nfr behavior with a time fake": with_nfr,
            "only required fields": minimal,
            "empty optional lists": empty_lists,
            "status spec-approved": spec_with("status", "spec-approved"),
            "status tests-approved": spec_with("status", "tests-approved"),
            "tag observe": spec_with("behaviors[0].tag", "observe"),
            "kind preserve": spec_with("behaviors[0].kind", "preserve"),
            "method e2e": set_path(spec_with("test_cmds.e2e", "make e2e"), "behaviors[0].method", "e2e"),
            "fake category randomness": spec_with("behaviors[0].fakes[0].category", "randomness"),
            "fake category transport-fault": spec_with("behaviors[0].fakes[0].category", "transport-fault"),
            "ticket with '.', '_' and '-'": spec_with("ticket", "a.b_c-1"),
            "behavior id B10": spec_with("behaviors[1].id", "B10"),
        }
        for name, spec in specs.items():
            with self.subTest(spec=name):
                result = lint_spec(spec)
                self.assertEqual(result.code, 0, f"valid spec ({name}) must exit 0{result.describe()}")
                self.assertEqual(result.out_bytes, b"OK\n", f"stdout must be exactly 'OK\\n'{result.describe()}")
                self.assertEqual(result.err_bytes, b"", f"stderr must be empty{result.describe()}")


# ---------------------------------------------------------------- unreadable input


class UnreadableInputIsAUsageError(LintTestCase):
    def assertUsageFailure(self, result, why):
        self.assertEqual(result.code, 2, f"{why}: must exit 2{result.describe()}")
        self.assertEqual(result.out_bytes, b"", f"{why}: stdout must be empty{result.describe()}")

    def test_wrong_argument_count_prints_usage(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = os.path.join(tmp, "a.yaml")
            b = os.path.join(tmp, "b.yaml")
            for path in (a, b):
                with open(path, "w") as f:
                    f.write(to_yaml(base_spec()))
            for name, args in {"no argument": [], "two arguments": [a, b]}.items():
                with self.subTest(case=name):
                    result = run_lint(*args)
                    self.assertUsageFailure(result, name)
                    self.assertTrue(result.err.startswith("usage: lint <spec.yaml>"),
                                    f"{name}: stderr must start with the usage line{result.describe()}")

    def test_path_that_cannot_be_opened_is_named(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = os.path.join(tmp, "missing.yaml")
            directory = os.path.join(tmp, "a-directory")
            os.mkdir(directory)
            unreadable = os.path.join(tmp, "unreadable.yaml")
            with open(unreadable, "w") as f:
                f.write(to_yaml(base_spec()))
            os.chmod(unreadable, 0)
            try:
                self.assertFalse(os.access(unreadable, os.R_OK),
                                 "precondition: the fixture file must be unreadable (are tests running as root?)")
                for name, path in {"does not exist": missing, "is a directory": directory,
                                   "is unreadable": unreadable}.items():
                    with self.subTest(case=name):
                        result = run_lint(path)
                        self.assertUsageFailure(result, f"path that {name}")
                        self.assertIn(path, result.err, f"path that {name}: stderr must name it{result.describe()}")
            finally:
                os.chmod(unreadable, stat.S_IRUSR | stat.S_IWUSR)

    def test_file_without_a_single_yaml_mapping_names_the_path_and_reason(self):
        valid = to_yaml(base_spec())
        cases = {
            "not UTF-8": valid.encode("utf-8").replace(b"The widget crashes", b"The caf\xe9 crashes"),
            "invalid YAML": b"ticket: DEMO-1\nproblem: [unclosed\n",
            "more than one YAML document": (valid + "---\n" + valid).encode("utf-8"),
            "empty": b"",
            "not a mapping": b"- ticket\n- problem\n",
        }
        with tempfile.TemporaryDirectory() as tmp:
            for reason, data in cases.items():
                with self.subTest(reason=reason):
                    path = os.path.join(tmp, "spec.yaml")
                    with open(path, "wb") as f:
                        f.write(data)
                    result = run_lint(path)
                    self.assertUsageFailure(result, reason)
                    self.assertIn(path, result.err, f"{reason}: stderr must name the path{result.describe()}")
                    self.assertIn(reason, result.err, f"stderr must say {reason!r}{result.describe()}")
                    message = result.err.replace(path, "<path>")
                    for other in cases:
                        if other != reason:
                            self.assertNotIn(other, message,
                                             f"{reason}: stderr must not also say {other!r}{result.describe()}")


# ---------------------------------------------------------------- error format


class RuleErrorsAreReportedAsPathLines(LintTestCase):
    def test_errors_are_path_lines_with_dotted_keys_and_zero_based_indexes(self):
        spec = base_spec()
        spec["problem"] = ""
        spec["test_cmds"]["unit"] = 5
        spec["behaviors"][0]["fakes"][0]["category"] = "clock"
        spec["behaviors"].append({
            "id": "B3", "tag": "edge", "kind": "change", "method": "integration",
            "given": "a third case", "when": "it runs",
            "then": ["it exits 0", {"text": "it logs", "method": "manual"}],
        })
        result = lint_spec(spec)
        self.assertRejected(result)  # exit 1, empty stderr, every line '<path>: <message>'
        for path in ("problem", "test_cmds.unit", "behaviors[2].then[1].method", "behaviors[0].fakes[0].category"):
            with self.subTest(path=path):
                self.assertIn(path, result.paths(), f"expected an error at {path!r}{result.describe()}")


# ---------------------------------------------------------------- top level


class TopLevelRules(LintTestCase):
    def test_missing_required_key_is_reported_at_that_key_as_required(self):
        for key in ("ticket", "problem", "success_signal", "test_cmds", "behaviors"):
            with self.subTest(missing=key):
                self.assertErrorAt(lint_spec(spec_without(key)), key, "required")

    def test_unknown_top_level_key_is_reported_as_unknown_key(self):
        for key in ("owner", "Ticket", "behaviours", "fakes"):
            with self.subTest(key=key):
                spec = base_spec()
                spec[key] = "something"
                self.assertErrorLine(lint_spec(spec), f"{key}: unknown key")

    def test_repeated_mapping_key_at_any_level_is_reported_as_duplicate_key(self):
        text = to_yaml(base_spec())
        cases = {
            "problem": ('problem: "The widget crashes on empty input."\n', 'problem: "Stated twice."\n'),
            "test_cmds.unit": ('  unit: "python -m unittest"\n', '  unit: "pytest"\n'),
            "behaviors[0].given": ('    given: "a widget with input"\n', '    given: "another widget"\n'),
            "behaviors[0].then[1].text": ('        text: "it writes the result file"\n',
                                          '        text: "it writes twice"\n'),
            "behaviors[0].fakes[0].why": ('        why: "it charges real money"\n', '        why: "again"\n'),
        }
        for path, (line, extra) in cases.items():
            with self.subTest(path=path):
                self.assertErrorAt(lint_text(duplicate_line(text, line, extra)), path, "duplicate key")

    def test_ticket_not_wholly_matching_the_pattern_is_reported_at_ticket(self):
        for value in ("", "-DEMO-1", ".hidden", "DEMO 1", "DEMO/1", "DÉMO-1", "DEMO-1\n", 42, None, ["DEMO-1"]):
            with self.subTest(ticket=value):
                self.assertErrorAt(lint_spec(spec_with("ticket", value)), "ticket")

    def test_status_not_in_the_allowed_set_is_reported_at_status(self):
        for value in ("approved", "Draft", "tests_approved", "", 1):
            with self.subTest(status=value):
                self.assertErrorAt(lint_spec(spec_with("status", value)), "status")
        with self.subTest(status="null counts as present and is validated"):
            text = to_yaml(spec_with("status", None))
            self.assertIn("status: null\n", text, "fixture must contain a literal 'status: null'")
            self.assertErrorAt(lint_text(text), "status")

    def test_list_field_that_is_not_a_list_is_reported_at_the_key(self):
        for key in ("constraints", "tradeoffs", "non_goals", "assumptions"):
            for value in ("stdlib only", {"a": "b"}, None, 3):
                with self.subTest(key=key, value=value):
                    self.assertErrorAt(lint_spec(spec_with(key, value)), key)

    def test_list_item_that_is_not_a_non_empty_string_is_reported_at_its_index(self):
        for key in ("constraints", "tradeoffs", "non_goals", "assumptions"):
            for value, index in (([3], 0), (["ok", ""], 1), (["ok", "   "], 1), (["ok", "fine", ["x"]], 2), ([None], 0)):
                with self.subTest(key=key, value=value):
                    self.assertErrorAt(lint_spec(spec_with(key, value)), f"{key}[{index}]")


# ---------------------------------------------------------------- text fields


TEXT_FIELDS = (
    "problem",
    "success_signal",
    "no_nfr_reason",
    "behaviors[0].given",
    "behaviors[0].when",
    "behaviors[0].then[0]",
    "behaviors[0].then[1].text",
    "behaviors[0].then[1].tradeoff",
    "behaviors[0].fakes[0].what",
    "behaviors[0].fakes[0].category",
    "behaviors[0].fakes[0].why",
)


class TextFieldsMustBeConcreteStrings(LintTestCase):
    def test_non_string_value_must_be_a_string(self):
        for path in TEXT_FIELDS:
            if path == "behaviors[0].then[0]":
                continue  # a then item that is not a string is B8's case, with no promised message
            for value in (42, 3.5, True, None, Raw("2024-01-01")):
                with self.subTest(field=path, value=value):
                    self.assertErrorAt(lint_spec(spec_with(path, value)), path, "must be a string")

    def test_empty_or_whitespace_value_must_not_be_empty(self):
        for path in TEXT_FIELDS:
            for value in ("", "   ", "\t \n"):
                with self.subTest(field=path, value=value):
                    self.assertErrorAt(lint_spec(spec_with(path, value)), path, "must not be empty")

    def test_value_starting_with_tbd_or_todo_must_be_concrete(self):
        for path in TEXT_FIELDS:
            for value in ("TBD", "tbd", "TODO", "todo", "TODO:", "(TBD)", "Tbd later", "TODO: write this",
                          "TBD.", "todo - fill in"):
                with self.subTest(field=path, value=value):
                    self.assertErrorContaining(lint_spec(spec_with(path, value)), "must be concrete")

    def test_value_of_only_question_marks_must_be_concrete(self):
        for path in TEXT_FIELDS:
            for value in ("?", "???"):
                with self.subTest(field=path, value=value):
                    self.assertErrorContaining(lint_spec(spec_with(path, value)), "must be concrete")

    def test_tbd_or_todo_after_the_first_word_is_not_an_error(self):
        for path in TEXT_FIELDS:
            if path.endswith(".category"):
                continue  # a category must also be one of the fixed categories
            for value in ("Clear the TODO list", "exits 0 even when TBD appears", "the tbd flag is ignored"):
                with self.subTest(field=path, value=value):
                    self.assertAccepted(lint_spec(spec_with(path, value)),
                                        f"{path}={value!r} has TBD/TODO only after the first word")


# ---------------------------------------------------------------- behaviors shape


class BehaviorListShape(LintTestCase):
    def test_behaviors_not_a_list_or_empty_is_reported_at_behaviors(self):
        for value in ("B1", {"id": "B1"}, 5, None, []):
            with self.subTest(behaviors=value):
                self.assertErrorAt(lint_spec(spec_with("behaviors", value)), "behaviors")

    def test_behavior_that_is_not_a_mapping_is_reported_at_its_index(self):
        for value in ("just text", 7, ["id", "B3"], None):
            with self.subTest(item=value):
                spec = base_spec()
                spec["behaviors"].append(value)
                self.assertErrorAt(lint_spec(spec), "behaviors[2]")

    def test_unknown_behavior_key_is_reported_with_its_name(self):
        for key in ("notes", "Then", "fake", "status"):
            with self.subTest(key=key):
                self.assertErrorLine(lint_spec(spec_with(f"behaviors[0].{key}", "x")),
                                     f"behaviors[0]: unknown key '{key}'")

    def test_missing_required_behavior_key_is_reported_at_that_key_as_required(self):
        for key in ("id", "tag", "kind", "given", "when", "then"):
            with self.subTest(missing=key):
                self.assertErrorAt(lint_spec(spec_without(f"behaviors[0].{key}")), f"behaviors[0].{key}", "required")


class BehaviorCoreFields(LintTestCase):
    def test_id_not_matching_the_pattern_is_reported_at_the_id(self):
        for value in ("B0", "B01", "b1", "1", "B", "B1a", "B-1", " B1", 1):
            with self.subTest(id=value):
                self.assertErrorAt(lint_spec(spec_with("behaviors[0].id", value)), "behaviors[0].id")

    def test_repeated_id_is_reported_at_the_later_one_as_duplicate_id(self):
        result = lint_spec(spec_with("behaviors[1].id", "B1"))
        self.assertErrorAt(result, "behaviors[1].id", "duplicate id")
        earlier = [m for p, m in result.errors() if p == "behaviors[0].id" and "duplicate id" in m]
        self.assertEqual(earlier, [], f"the earlier id must not be blamed{result.describe()}")

    def test_kind_other_than_preserve_or_change_is_reported_at_the_kind(self):
        for value in ("keep", "Change", "", 1, None):
            with self.subTest(kind=value):
                self.assertErrorAt(lint_spec(spec_with("behaviors[0].kind", value)), "behaviors[0].kind")

    def test_tag_outside_the_allowed_set_is_reported_at_the_tag(self):
        for value in ("Happy", "perf", "fail", "", 2, None):
            with self.subTest(tag=value):
                self.assertErrorAt(lint_spec(spec_with("behaviors[0].tag", value)), "behaviors[0].tag")

    def test_then_not_a_list_or_empty_is_reported_at_the_then(self):
        for value in ("it exits 0", {"text": "it exits 0"}, 3, None, []):
            with self.subTest(then=value):
                self.assertErrorAt(lint_spec(spec_with("behaviors[0].then", value)), "behaviors[0].then")


class ThenItems(LintTestCase):
    def test_item_neither_string_nor_mapping_is_reported_at_its_index(self):
        for value in (5, True, None, ["it exits 0"]):
            with self.subTest(item=value):
                self.assertErrorAt(lint_spec(spec_with("behaviors[0].then[0]", value)), "behaviors[0].then[0]")

    def test_unknown_key_in_a_mapping_item_is_reported_with_its_name(self):
        for key in ("note", "Text", "tag"):
            with self.subTest(key=key):
                self.assertErrorLine(lint_spec(spec_with(f"behaviors[0].then[1].{key}", "x")),
                                     f"behaviors[0].then[1]: unknown key '{key}'")

    def test_mapping_item_without_text_is_reported_at_text_as_required(self):
        self.assertErrorAt(lint_spec(spec_without("behaviors[0].then[1].text")), "behaviors[0].then[1].text",
                           "required")


# ---------------------------------------------------------------- methods & test_cmds


class MethodResolution(LintTestCase):
    def test_item_with_no_method_anywhere_is_reported_as_no_method(self):
        spec = spec_without("behaviors[0].method")
        spec["behaviors"][0]["then"].append({"text": "it logs a line"})
        result = lint_spec(spec)
        self.assertErrorAt(result, "behaviors[0].then[0]", "no method")
        self.assertErrorAt(result, "behaviors[0].then[2]", "no method")
        own = [m for p, m in result.errors() if p.startswith("behaviors[0].then[1]") and "no method" in m]
        self.assertEqual(own, [], f"then[1] sets its own method and must not be blamed{result.describe()}")

    def test_method_outside_unit_integration_e2e_is_reported_at_that_method(self):
        for path in ("behaviors[0].method", "behaviors[0].then[1].method"):
            for value in ("manual", "Unit", "", 3, None):
                with self.subTest(path=path, method=value):
                    self.assertErrorAt(lint_spec(spec_with(path, value)), path)

    def test_valid_method_without_a_test_cmds_entry_is_reported(self):
        for path in ("behaviors[0].method", "behaviors[0].then[1].method"):
            with self.subTest(path=path):
                self.assertErrorAt(lint_spec(spec_with(path, "e2e")), path, "no test_cmds entry")
        with self.subTest(case="test_cmds lacks integration"):
            self.assertErrorAt(lint_spec(spec_without("test_cmds.integration")),
                               "behaviors[0].then[1].method", "no test_cmds entry")


class TestCmdsRules(LintTestCase):
    def test_test_cmds_not_a_mapping_or_empty_is_reported_at_test_cmds(self):
        for value in ("python -m unittest", ["python -m unittest"], 5, None, {}):
            with self.subTest(test_cmds=value):
                self.assertErrorAt(lint_spec(spec_with("test_cmds", value)), "test_cmds")

    def test_unknown_test_cmds_key_gives_exactly_one_error_at_that_key(self):
        for key in ("smoke", "Unit", "perf"):
            with self.subTest(key=key):
                result = lint_spec(spec_with(f"test_cmds.{key}", "make check"))
                self.assertRejected(result)
                self.assertEqual(result.paths(), [f"test_cmds.{key}"],
                                 f"expected exactly one error, at test_cmds.{key}{result.describe()}")

    def test_command_that_is_not_a_non_empty_string_is_reported_at_its_key(self):
        for value in (5, "", "   ", None, ["pytest"], True):
            with self.subTest(command=value):
                self.assertErrorAt(lint_spec(spec_with("test_cmds.unit", value)), "test_cmds.unit")


# ---------------------------------------------------------------- coverage rules


class FailureCoverage(LintTestCase):
    def test_no_failure_behavior_gives_exactly_one_error_at_behaviors(self):
        result = lint_spec(spec_with("behaviors[1].tag", "edge"))
        self.assertErrorAt(result, "behaviors", "at least one failure behavior")
        self.assertEqual(len(result.lines), 1, f"expected exactly one error line{result.describe()}")


class NfrCoverage(LintTestCase):
    def test_no_nfr_behavior_and_no_reason_is_reported_at_behaviors(self):
        self.assertErrorAt(lint_spec(spec_without("no_nfr_reason")), "behaviors", "nfr")

    def test_no_nfr_behavior_with_a_valid_reason_gives_no_nfr_error(self):
        result = lint_spec(base_spec())
        mentions = [line for line in result.lines if "nfr" in line.lower()]
        self.assertEqual(mentions, [], f"a valid no_nfr_reason covers nfr{result.describe()}")
        self.assertAccepted(result, "a valid no_nfr_reason covers nfr")

    def test_nfr_behavior_alongside_a_reason_contradicts(self):
        spec = base_spec()
        spec["behaviors"].append(nfr_behavior(["handles 1000 rows"]))
        self.assertErrorAt(lint_spec(spec), "no_nfr_reason", "contradicts")


TIME_TEXTS = [
    "responds within 200 ms", "responds within 200ms", "responds within 200-ms", "takes 1.5 s",
    "takes 0.5sec", "takes 2 secs", "takes 1 second", "takes 5 seconds", "takes 2 min", "takes 3 mins",
    "takes 1 minute", "takes 10 minutes", "takes 1 h", "takes 2 hr", "takes 3 hrs", "takes 1 hour",
    "takes 24 hours", "takes 500 us", "takes 500 µs", "responds within 200 MS", "takes 2 Hours",
    "takes 5 SECONDS",
]


def spec_with_nfr_then(then, fakes=None):
    spec = spec_without("no_nfr_reason")
    spec["behaviors"].append(nfr_behavior(then, fakes=fakes))
    return spec


class TimeQuantitiesInNfrBehaviors(LintTestCase):
    def test_nfr_behavior_without_a_time_fake_is_reported_at_the_then_text(self):
        for text in TIME_TEXTS:
            with self.subTest(text=text):
                self.assertErrorAt(lint_spec(spec_with_nfr_then([text])), "behaviors[2].then[0]", "time")
        with self.subTest(text="in a mapping item"):
            result = lint_spec(spec_with_nfr_then(["handles 1000 rows", {"text": "responds within 200 ms"}]))
            self.assertErrorAt(result, "behaviors[2].then[1].text", "time")

    def test_nfr_behavior_with_a_time_fake_gives_no_time_error(self):
        for text in TIME_TEXTS:
            with self.subTest(text=text):
                self.assertAccepted(lint_spec(spec_with_nfr_then([text], fakes=[TIME_FAKE])),
                                    f"{text!r} is backed by a time fake")

    def test_behavior_not_tagged_nfr_gives_no_time_error(self):
        for text in TIME_TEXTS:
            with self.subTest(text=text):
                self.assertAccepted(lint_spec(spec_with("behaviors[0].then[0]", text)),
                                    f"{text!r} is in a behavior not tagged nfr")

    def test_number_followed_by_a_non_unit_word_gives_no_time_error(self):
        for text in ("retries 3 retries", "handles 500 rows", "keeps 2 sessions", "uses 5 hosts",
                     "sends 10 msgs", "stores 2 secrets", "runs 4 hourly jobs", "keeps 3 users"):
            with self.subTest(text=text):
                self.assertAccepted(lint_spec(spec_with_nfr_then([text])), f"{text!r} has no time unit")


class Fakes(LintTestCase):
    def test_fakes_not_a_list_is_reported_at_fakes(self):
        for value in ("the clock", {"what": "x", "category": "time", "why": "y"}, 5, None):
            with self.subTest(fakes=value):
                self.assertErrorAt(lint_spec(spec_with("behaviors[0].fakes", value)), "behaviors[0].fakes")

    def test_fake_that_is_not_a_mapping_is_reported_at_its_index(self):
        for value in ("the clock", 5, ["the clock"], None):
            with self.subTest(fake=value):
                self.assertErrorAt(lint_spec(spec_with("behaviors[0].fakes[0]", value)), "behaviors[0].fakes[0]")

    def test_unknown_fake_key_is_reported_with_its_name(self):
        for key in ("how", "What", "reason"):
            with self.subTest(key=key):
                self.assertErrorLine(lint_spec(spec_with(f"behaviors[0].fakes[0].{key}", "x")),
                                     f"behaviors[0].fakes[0]: unknown key '{key}'")

    def test_missing_fake_key_is_reported_at_that_key_as_required(self):
        for key in ("what", "category", "why"):
            with self.subTest(missing=key):
                self.assertErrorAt(lint_spec(spec_without(f"behaviors[0].fakes[0].{key}")),
                                   f"behaviors[0].fakes[0].{key}", "required")

    def test_category_outside_the_allowed_set_is_reported_at_the_category(self):
        for value in ("clock", "Time", "third_party", "network"):
            with self.subTest(category=value):
                self.assertErrorAt(lint_spec(spec_with("behaviors[0].fakes[0].category", value)),
                                   "behaviors[0].fakes[0].category")


# ---------------------------------------------------------------- aggregation


class IndependentErrorsAreAllReported(LintTestCase):
    def test_three_independent_errors_give_exactly_three_lines(self):
        spec = base_spec()
        spec["behaviors"].append({"id": "B3", "tag": "edge", "kind": "change", "method": "unit",
                                  "given": "a third case", "when": "it runs", "then": ["it exits 0"]})
        spec["behaviors"][0]["kind"] = "keep"
        spec["behaviors"][1]["given"] = ""
        spec["behaviors"][2]["id"] = "b3"
        result = lint_spec(spec)
        self.assertEqual(result.code, 1, f"must exit 1{result.describe()}")
        self.assertEqual(sorted(result.paths()), ["behaviors[0].kind", "behaviors[1].given", "behaviors[2].id"],
                         f"expected exactly three error lines, one per error{result.describe()}")


class DependentRulesAreSuppressed(LintTestCase):
    def test_broken_behaviors_suppress_failure_and_nfr_coverage(self):
        cases = {"missing": "missing", "a string": "B1", "a mapping": {"id": "B1"}, "a number": 5, "null": None}
        for name, value in cases.items():
            with self.subTest(behaviors=name):
                spec = spec_without("no_nfr_reason")  # nfr coverage would otherwise fire
                if value == "missing":
                    del spec["behaviors"]
                else:
                    spec["behaviors"] = value
                result = lint_spec(spec)
                self.assertErrorAt(result, "behaviors")  # the root cause is still reported
                failure = [line for line in result.lines if "at least one failure behavior" in line]
                self.assertEqual(failure, [], f"failure coverage must not be reported{result.describe()}")
                nfr = [m for p, m in result.errors() if p == "behaviors" and "nfr" in m.lower()]
                self.assertEqual(nfr, [], f"nfr coverage must not be reported{result.describe()}")

    def test_broken_test_cmds_suppress_no_test_cmds_entry_errors(self):
        cases = {"missing": "missing", "a string": "pytest", "a list": ["pytest"], "a number": 5,
                 "null": None, "empty": {}}
        for name, value in cases.items():
            with self.subTest(test_cmds=name):
                spec = base_spec()
                if value == "missing":
                    del spec["test_cmds"]
                else:
                    spec["test_cmds"] = value
                result = lint_spec(spec)
                self.assertErrorAt(result, "test_cmds")  # the root cause is still reported
                lookups = [line for line in result.lines if "no test_cmds entry" in line]
                self.assertEqual(lookups, [], f"'no test_cmds entry' must not be reported{result.describe()}")


# ---------------------------------------------------------------- ordering


ORDERING_FIXTURE = """\
ticket: DEMO-1
problem: TBD
status: bogus
no_nfr_reason: Nothing performance-related changes.
test_cmds:
  unit: python -m unittest
behaviors:
  - id: B1
    tag: happy
    kind: change
    method: unit
    given: a widget
    when: it runs
    then:
      - exits 0
    fakes: [{what: "", category: clock, why: the clock is slow}]
  - id: B2
    tag: failure
    kind: keep
    method: unit
    given: a broken widget
    then:
      - exits 1
"""


class ErrorsAreOrderedBySourceLine(LintTestCase):
    def test_errors_sort_by_source_line_then_path_with_missing_keys_at_their_mapping(self):
        result = lint_text(ORDERING_FIXTURE)
        expected = [
            "success_signal",                   # missing from the top-level mapping (line 1)
            "problem",                          # line 2
            "status",                           # line 3
            "behaviors[0].fakes[0].category",   # line 16; same line as the next, so path order
            "behaviors[0].fakes[0].what",       # line 16
            "behaviors[1].when",                # missing from the mapping starting on line 17
            "behaviors[1].kind",                # line 19
        ]
        self.assertRejected(result)
        self.assertEqual(result.paths(), expected,
                         f"errors must be ordered by source line (a missing key at its mapping's line), "
                         f"then by path{result.describe()}")


if __name__ == "__main__":
    unittest.main()
