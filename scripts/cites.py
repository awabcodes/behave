"""cites <record.md> — check every [verified: ...] citation in a design record.

A tag is "[verified:" + content + "]" on one line; content cannot contain "[" or "]".
Content starting with "cmd:" (after trimming) is skipped whole. Otherwise it is split on
"," into cites: "path", "path:N" or "path:N-M" (ASCII digits). Relative paths resolve against
the top of the current directory's git work tree, or the current directory outside one.

exit 0: "OK"    exit 1: one "<record-line>: <cite>: <reason>" line per broken cite
exit 2: usage error or unreadable record, on stderr
"""

import os
import re
import stat
import subprocess
import sys

TAG_RE = re.compile(r"\[verified:([^\[\]\n]*)\]")
LINE_REF_RE = re.compile(r"(.+):([0-9]+)(?:-([0-9]+))?")
CHUNK = 1 << 20


class Unreadable(Exception):
    pass


def read_record(path):
    try:
        st = os.stat(path)
    except FileNotFoundError:
        raise Unreadable("does not exist")
    except OSError:
        raise Unreadable("cannot be read")
    if stat.S_ISDIR(st.st_mode):
        raise Unreadable("is a directory")
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        raise Unreadable("cannot be read")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise Unreadable("not UTF-8")


def resolution_root():
    try:
        proc = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True,
                              stdin=subprocess.DEVNULL)
    except OSError:
        return os.getcwd()
    top = proc.stdout.decode("utf-8", "surrogateescape").rstrip("\n")
    return top if proc.returncode == 0 and top else os.getcwd()


def resolve(path, root):
    if path.startswith("~/"):
        return os.path.join(os.environ.get("HOME", os.path.expanduser("~")), path[2:])
    return os.path.join(root, path)


def count_lines(f):
    lines, last = 0, b""
    while True:
        chunk = f.read(CHUNK)
        if not chunk:
            break
        lines += chunk.count(b"\n")
        last = chunk[-1:]
    return lines + (1 if last and last != b"\n" else 0)


def check(cite, root):
    """Return the reason a cite is broken, or None if it is valid."""
    if not cite:
        return "empty cite"
    m = LINE_REF_RE.fullmatch(cite)
    path, start, end = (m.group(1), int(m.group(2)), int(m.group(3) or m.group(2))) if m else (cite, None, None)
    try:
        st = os.stat(resolve(path, root))
    except OSError:
        return "not found"
    if start is None:
        return None
    if stat.S_ISDIR(st.st_mode):
        return "is a directory"
    if not stat.S_ISREG(st.st_mode):
        return "not a regular file"
    try:
        with open(resolve(path, root), "rb") as f:
            if start == 0:
                return "line 0 is invalid"
            if start > end:
                return "range start after end"
            total = count_lines(f)
    except OSError:
        return "cannot be read"
    if end > total:
        return f"line {end} beyond end of file ({total} lines)"
    return None


def main(argv):
    if len(argv) != 1:
        print("usage: cites <record.md>", file=sys.stderr)
        return 2
    path = argv[0]
    try:
        text = read_record(path)
    except Unreadable as e:
        print(f"cites: {path}: {e}", file=sys.stderr)
        return 2

    root = resolution_root()
    problems = []
    for n, line in enumerate(text.split("\n"), start=1):
        for tag in TAG_RE.finditer(line):
            content = tag.group(1)
            if content.strip().startswith("cmd:"):
                continue
            for cite in (c.strip() for c in content.split(",")):
                reason = check(cite, root)
                if reason:
                    problems.append(f"{n}: {cite}: {reason}\n")

    out = sys.stdout.buffer
    out.write("".join(problems).encode("utf-8", "surrogateescape") if problems else b"OK\n")
    out.flush()
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
