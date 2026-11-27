"""lint <spec.yaml> — validate a /behave behaviors spec.

exit 0: prints "OK"
exit 1: one "<path>: <message>" line per rule error on stdout, sorted by source line, then path
exit 2: usage error or unreadable input, on stderr

Works on PyYAML's node tree (not loaded values) so it can report source lines and
duplicate keys, which the normal loader silently drops.
"""

import os
import re
import sys

import yaml

TOP_KEYS = ["ticket", "status", "problem", "success_signal", "constraints", "tradeoffs",
            "non_goals", "assumptions", "no_nfr_reason", "test_cmds", "behaviors"]
TOP_REQUIRED = ["ticket", "problem", "success_signal", "test_cmds", "behaviors"]
LIST_FIELDS = ["constraints", "tradeoffs", "non_goals", "assumptions"]
BEHAVIOR_KEYS = ["id", "tag", "kind", "method", "given", "when", "then", "fakes"]
BEHAVIOR_REQUIRED = ["id", "tag", "kind", "given", "when", "then"]
THEN_KEYS = ["text", "method", "tradeoff"]
FAKE_KEYS = ["what", "category", "why"]

STATUSES = ["draft", "spec-approved", "tests-approved"]
TAGS = ["happy", "edge", "failure", "nfr", "observe"]
KINDS = ["preserve", "change"]
METHODS = ["unit", "integration", "e2e"]
CATEGORIES = ["third-party", "time", "randomness", "transport-fault"]

TICKET_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
ID_RE = re.compile(r"B[1-9][0-9]*")
PLACEHOLDER_RE = re.compile(r"^\W*(tbd|todo)\b", re.IGNORECASE)
QUESTION_MARKS_RE = re.compile(r"^[?\s]+$")
TIME_RE = re.compile(
    r"(?<![\w.])\d+(?:\.\d+)?[ -]?"
    r"(ms|s|sec|secs|second|seconds|min|mins|minute|minutes|h|hr|hrs|hour|hours|us|µs|μs)"
    r"(?!\w)",
    re.IGNORECASE,
)

STR_TAG = "tag:yaml.org,2002:str"


class Unreadable(Exception):
    pass


# ---------------------------------------------------------------- nodes


class Node:
    """A YAML node with its source line. kind: 'map', 'seq', 'str', or 'other'."""

    def __init__(self, kind, value, line):
        self.kind, self.value, self.line = kind, value, line


class Errors:
    def __init__(self):
        self.items = []

    def add(self, line, path, message):
        self.items.append((line, path, message))

    def lines(self):
        return [f"{path}: {message}" for line, path, message in sorted(self.items)]


def convert(node, path, errors):
    """Convert a PyYAML node to Node, reporting duplicate keys (the first one wins)."""
    line = node.start_mark.line
    if isinstance(node, yaml.MappingNode):
        entries = {}
        for key_node, value_node in node.value:
            key = str(key_node.value) if isinstance(key_node, yaml.ScalarNode) else "?"
            child = f"{path}.{key}" if path else key
            if key in entries:
                errors.add(key_node.start_mark.line, child, "duplicate key")
                continue
            entries[key] = (key_node.start_mark.line, convert(value_node, child, errors))
        return Node("map", entries, line)
    if isinstance(node, yaml.SequenceNode):
        return Node("seq", [convert(n, f"{path}[{i}]", errors) for i, n in enumerate(node.value)], line)
    if node.tag == STR_TAG:
        return Node("str", node.value, line)
    return Node("other", node.value, line)


def read_spec(path):
    try:
        with open(path, "rb") as f:
            data = f.read()
    except FileNotFoundError:
        raise Unreadable("does not exist")
    except IsADirectoryError:
        raise Unreadable("is a directory")
    except OSError:
        raise Unreadable("cannot be read")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise Unreadable("not UTF-8")
    try:
        docs = list(yaml.compose_all(text, Loader=yaml.SafeLoader))
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        raise Unreadable("invalid YAML" + (f" (line {mark.line + 1})" if mark else ""))
    if len(docs) > 1:
        raise Unreadable("more than one YAML document")
    root = docs[0] if docs else None
    if root is None or (isinstance(root, yaml.ScalarNode) and root.tag.endswith(":null") and root.value in ("", "~", "null")):
        raise Unreadable("empty")
    if not isinstance(root, yaml.MappingNode):
        raise Unreadable("not a mapping")
    return root


# ---------------------------------------------------------------- rules


class Linter:
    def __init__(self, root):
        self.errors = Errors()
        self.spec = convert(root, "", self.errors)

    def err(self, node_or_line, path, message):
        line = node_or_line.line if isinstance(node_or_line, Node) else node_or_line
        self.errors.add(line, path, message)

    # -- generic checks

    def check_keys(self, mapping, path, allowed, required, top=False):
        for key, (key_line, _) in mapping.value.items():
            if key not in allowed:
                if top:
                    self.err(key_line, key, "unknown key")
                else:
                    self.err(key_line, path, f"unknown key '{key}'")
        for key in required:
            if key not in mapping.value:
                self.err(mapping, f"{path}.{key}" if path else key, "required")

    def text(self, node, path):
        """B5: a concrete string. Returns True when the value passed."""
        if node.kind != "str":
            self.err(node, path, "must be a string")
        elif not node.value.strip():
            self.err(node, path, "must not be empty")
        elif PLACEHOLDER_RE.match(node.value.strip()) or QUESTION_MARKS_RE.match(node.value):
            self.err(node, path, "must be concrete, not a placeholder")
        else:
            return True
        return False

    def one_of(self, node, path, allowed):
        if node.kind != "str" or node.value not in allowed:
            self.err(node, path, f"must be one of {', '.join(allowed)}")
            return False
        return True

    def get(self, mapping, key):
        entry = mapping.value.get(key)
        return entry[1] if entry else None

    # -- top level

    def run(self):
        spec = self.spec
        self.check_keys(spec, "", TOP_KEYS, TOP_REQUIRED, top=True)

        ticket = self.get(spec, "ticket")
        if ticket is not None and not (ticket.kind == "str" and TICKET_RE.fullmatch(ticket.value)):
            self.err(ticket, "ticket", f"must match {TICKET_RE.pattern}")

        status = self.get(spec, "status")
        if status is not None:
            self.one_of(status, "status", STATUSES)

        for key in ("problem", "success_signal", "no_nfr_reason"):
            node = self.get(spec, key)
            if node is not None:
                self.text(node, key)

        for key in LIST_FIELDS:
            node = self.get(spec, key)
            if node is None:
                continue
            if node.kind != "seq":
                self.err(node, key, "must be a list")
                continue
            for i, item in enumerate(node.value):
                if item.kind != "str" or not item.value.strip():
                    self.err(item, f"{key}[{i}]", "must be a non-empty string")

        levels = self.test_cmds(self.get(spec, "test_cmds"))
        behaviors = self.get(spec, "behaviors")
        valid = self.behaviors(behaviors, levels)
        if valid is not None:
            self.coverage(behaviors, valid)
        return self.errors.lines()

    def test_cmds(self, node):
        """Returns the set of defined levels, or None when test_cmds is missing or invalid."""
        if node is None:
            return None
        if node.kind != "map" or not node.value:
            self.err(node, "test_cmds", "must be a non-empty mapping of unit/integration/e2e to commands")
            return None
        for key, (key_line, cmd) in node.value.items():
            path = f"test_cmds.{key}"
            if key not in METHODS:
                self.err(key_line, path, f"unknown test level; must be one of {', '.join(METHODS)}")
            elif cmd.kind != "str" or not cmd.value.strip():
                self.err(cmd, path, "must be a non-empty command")
        return {k for k in node.value if k in METHODS}

    # -- behaviors

    def behaviors(self, node, levels):
        """Validate every behavior; returns the behavior mappings, or None if the list is unusable."""
        if node is None:
            return None
        if node.kind != "seq" or not node.value:
            self.err(node, "behaviors", "must be a non-empty list")
            return None
        seen_ids = {}
        mappings = []
        for i, b in enumerate(node.value):
            path = f"behaviors[{i}]"
            if b.kind != "map":
                self.err(b, path, "must be a mapping")
                continue
            mappings.append(b)
            self.behavior(b, path, levels, seen_ids)
        return mappings

    def behavior(self, b, path, levels, seen_ids):
        self.check_keys(b, path, BEHAVIOR_KEYS, BEHAVIOR_REQUIRED)

        bid = self.get(b, "id")
        if bid is not None:
            if bid.kind != "str" or not ID_RE.fullmatch(bid.value):
                self.err(bid, f"{path}.id", "must be B<number> (e.g. B1, B12)")
            elif bid.value in seen_ids:
                self.err(bid, f"{path}.id", f"duplicate id {bid.value} (first at {seen_ids[bid.value]})")
            else:
                seen_ids[bid.value] = path

        for key, allowed in (("tag", TAGS), ("kind", KINDS)):
            node = self.get(b, key)
            if node is not None:
                self.one_of(node, f"{path}.{key}", allowed)
        for key in ("given", "when"):
            node = self.get(b, key)
            if node is not None:
                self.text(node, f"{path}.{key}")

        method = self.get(b, "method")
        if method is not None:
            self.method(method, f"{path}.method", levels)

        fakes = self.get(b, "fakes")
        has_time_fake = self.fakes(fakes, f"{path}.fakes") if fakes is not None else False
        tag = self.get(b, "tag")
        is_nfr = tag is not None and tag.kind == "str" and tag.value == "nfr"

        then = self.get(b, "then")
        if then is None:
            return
        if then.kind != "seq" or not then.value:
            self.err(then, f"{path}.then", "must be a non-empty list")
            return
        for j, item in enumerate(then.value):
            ipath = f"{path}.then[{j}]"
            if item.kind == "str":
                text_node, text_path, item_method = item, ipath, None
            elif item.kind == "map":
                self.check_keys(item, ipath, THEN_KEYS, ["text"])
                text_node, text_path = self.get(item, "text"), f"{ipath}.text"
                item_method = self.get(item, "method")
                if item_method is not None:
                    self.method(item_method, f"{ipath}.method", levels)
                tradeoff = self.get(item, "tradeoff")
                if tradeoff is not None:
                    self.text(tradeoff, f"{ipath}.tradeoff")
            else:
                self.err(item, ipath, "must be a string or a mapping with text")
                continue
            if method is None and item_method is None:
                self.err(item, ipath, "no method: set one on the then item or its behavior")
            if text_node is not None and self.text(text_node, text_path) and is_nfr and not has_time_fake:
                m = TIME_RE.search(text_node.value)
                if m:
                    self.err(text_node, text_path,
                             f"raw time quantity '{m.group(0)}' in an nfr behavior; assert a deterministic "
                             f"proxy or add a fake with category time")

    def method(self, node, path, levels):
        if self.one_of(node, path, METHODS) and levels is not None and node.value not in levels:
            self.err(node, path, f"no test_cmds entry for '{node.value}'")

    def fakes(self, node, path):
        """Validate fakes; returns True when a fake has category time."""
        if node.kind != "seq":
            self.err(node, path, "must be a list")
            return False
        has_time = False
        for k, fake in enumerate(node.value):
            fpath = f"{path}[{k}]"
            if fake.kind != "map":
                self.err(fake, fpath, "must be a mapping with what, category, why")
                continue
            self.check_keys(fake, fpath, FAKE_KEYS, FAKE_KEYS)
            for key in ("what", "why"):
                node_ = self.get(fake, key)
                if node_ is not None:
                    self.text(node_, f"{fpath}.{key}")
            category = self.get(fake, "category")
            if category is not None and self.text(category, f"{fpath}.category"):
                if self.one_of(category, f"{fpath}.category", CATEGORIES) and category.value == "time":
                    has_time = True
        return has_time

    # -- coverage (only when the behaviors list is usable)

    def coverage(self, behaviors_node, mappings):
        tags = []
        for b in mappings:
            tag = self.get(b, "tag")
            if tag is not None and tag.kind == "str":
                tags.append(tag.value)
        if "failure" not in tags:
            self.err(behaviors_node, "behaviors", "at least one failure behavior is required")
        reason = self.get(self.spec, "no_nfr_reason")
        if "nfr" in tags:
            if reason is not None:
                self.err(reason, "no_nfr_reason", "contradicts the nfr behaviors; remove it")
        elif reason is None:
            self.err(behaviors_node, "behaviors", "no nfr behavior: add one or set no_nfr_reason")


def main(argv):
    if len(argv) != 1:
        print("usage: lint <spec.yaml>", file=sys.stderr)
        return 2
    path = argv[0]
    try:
        root = read_spec(path)
    except Unreadable as e:
        print(f"lint: {path}: {e}", file=sys.stderr)
        return 2
    lines = Linter(root).run()
    if not lines:
        print("OK")
        return 0
    print("\n".join(lines))
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
