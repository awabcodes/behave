# behave

A spec-first, tests-first loop for Claude Code that takes **one ticket**. It turns a vague ticket into
an approved behaviors spec. A fresh subagent then writes tests from that spec alone, and the loop
proves those tests fail for the right reason and freezes them in a commit. Only then is the code
written, and it has to pass without touching the tests.

The goal is tests that check the *real* need and keep catching regressions when AI agents change the
code later.

## Why

When an agent writes both the code and the tests, the tests tend to:
- mirror the implementation instead of the requirement;
- mock away the very dependency where the bug lives;
- check internals instead of what a user sees;
- miss failure paths and non-functional limits;
- get quietly weakened until they pass.

`behave` adds checkpoints that prevent each of these. Scripts judge, agents write, and you approve.

## How it works

```
/behave:behave PROJ-123   (a Jira key, pasted ticket text, or nothing)

1. Spec       Claude reads the code, then grills you one question at a time (each with a recommended answer)
              → behaviors spec (temp YAML inside .git, never tracked)
              → lint → independent reviewer critiques it → YOU APPROVE

2. Tests      Fresh test-writer subagent (sees only the spec + code) writes unit / integration / e2e tests
              → red check: new behavior must FAIL on its assertion, existing behavior must PASS
              → independent reviewer: line-by-line table against every "then" → YOU APPROVE
              → one commit "test: PROJ-123 …" with the intent + behaviors in its message

3. Implement  Code until every level is green, without editing the frozen tests
              → frozen check → merge-ready
```

If implementation shows a test or the spec is wrong, the loop stops. The problem is classified as a
test bug, a spec gap or a wrong spec, and you approve the fix. The single `test:` commit is then
rewritten, so `git blame` on any test still leads to the intent behind it.

### The spec

```yaml
ticket: PROJ-123
problem: Exports fail permanently when the upstream API returns a transient 503.
success_signal: export.failed{reason=upstream_503} drops; users see a retryable error.
no_nfr_reason: The retry path adds no queries, memory, or payload; latency budget is unchanged.
test_cmds:
  integration: make test-integration
behaviors:
  - id: B1
    tag: failure          # happy | edge | failure | nfr | observe
    kind: change          # change = must be RED before coding; preserve = must stay GREEN
    method: integration   # unit | integration | e2e
    given: the upstream API returns 503 for every call
    when: a user triggers an export
    then:
      - the user sees error EXPORT_UPSTREAM_UNAVAILABLE
      - no export rows are written
    fakes:
      - {what: upstream HTTP, category: transport-fault, why: inject 503s at the transport}
```

The full format and all rules are in [`skills/behave/SKILL.md`](skills/behave/SKILL.md).

### Rules it enforces

- **Level rule:** test where the bug would show up, through the public interface. Storage, queues
  and real boundaries are tested at integration level, against the real dependency.
- **Fake policy:** real by default. Fakes are allowed only for third parties, time, randomness and
  injected transport faults, and each needs a reason.
- **NFR rule:** no wall-clock assertions. Assert a deterministic cause instead, such as query counts,
  call counts, memory or batch bounds, or backoff under a controlled clock.
- **Test rubric:** complete, observable, real by default, deterministic, isolated, readable as the
  spec, fails meaningfully, follows the repo's conventions, and meaningful (it could fail against a
  plausible wrong implementation).

It never adds files or config to your repository. It only produces commits, and it uses your
existing test commands.

## Install

Add the repository as a marketplace and install the plugin:

```sh
claude plugin marketplace add <path-or-git-url-of-this-repo>
claude plugin install behave@behave
```

To try it without installing, load it for one session:

```sh
claude --plugin-dir /path/to/behave
```

Then run `/behave:behave <TICKET>` inside a git repository.

**Requirements:** git, a POSIX `sh`, and `python3`. If `python3` doesn't already have PyYAML, `lint`
creates a plugin-local venv with it on first run, so no system-wide installs are needed.

## Components

| Path | What |
|---|---|
| `skills/behave/SKILL.md` | The loop: stages, gates, spec format, rules, rubric |
| `agents/test-writer.md` | `behave:test-writer`, which writes tests from the spec only and reports ambiguity instead of guessing |
| `agents/reviewer.md` | `behave:reviewer`, read-only, with two modes: spec critique and line-by-line test review |
| `scripts/lint` | Validates a spec. Exit 0 `OK`, 1 rule errors (`<path>: <message>`), 2 unreadable |
| `scripts/frozen` | Reports any change to files from the `test: <TICKET>` commit. Exit 0 OK, 1 VIOLATED, 2 cannot run. Read-only |

## Development

`behave` was built with its own method. The spec for `lint` and `frozen` is ticket `BEHAVE-1`, and
its tests were written and frozen before the scripts existed.

```sh
python3 -m venv .venv && .venv/bin/pip install pyyaml
.venv/bin/python -m unittest discover -s tests      # 71 tests: lint (unit) + frozen (integration, real git repos)
scripts/frozen BEHAVE-1                              # the frozen tests are unchanged
claude plugin validate .
```

## License

[MIT](LICENSE) © Awab Abdoun
