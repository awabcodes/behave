# behave

Two Claude Code skills that keep the engineer in charge and make the AI show its evidence:

- **`/behave:behave`** is a spec-first, tests-first loop for one ticket ([below](#behave-1)).
- **`/behave:design`** is an engineering design partner. It investigates the problem and the existing
  system before proposing anything, then turns the decisions you make into a design doc
  ([below](#design)).

They are independent: use either one alone.

## behave

A spec-first, tests-first loop for Claude Code that takes **one ticket**. It turns a vague ticket into
an approved behaviors spec. A fresh subagent then writes tests from that spec alone, and the loop
proves those tests fail for the right reason and freezes them in a commit. Only then is the code
written, and it has to pass without touching the tests.

The goal is tests that check the *real* need and keep catching regressions when AI agents change the
code later.

### Why

When an agent writes both the code and the tests, the tests tend to:
- mirror the implementation instead of the requirement;
- mock away the very dependency where the bug lives;
- check internals instead of what a user sees;
- miss failure paths and non-functional limits;
- get quietly weakened until they pass.

`behave` adds checkpoints that prevent each of these. Scripts judge, agents write, and you approve.

### How it works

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

#### The spec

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

#### Rules it enforces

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

## design

An engineering design partner that works like a staff engineer in a design session. It investigates,
explains, challenges and recommends, and you decide. The goal isn't writing design docs faster. It is
making better technical decisions by understanding the problem and the system before designing.

### How it works

```
/behave:design PROJ-123   (a ticket key, pasted text, a file, or nothing; optionally "→ hand off to <target>")

1. Frame        Restate the problem, then grill you one question at a time (each with a recommended answer)
                → problem, scope, non-goals, success signal           → YOU CONFIRM
                (it doesn't recommend anything yet; trivial problems get an early exit)

2. Investigate  Code, config, infra and integrations, with Explore subagents for broad sweeps
                → findings and constraints, each tagged with evidence → cites → YOU CONFIRM "this is the system"

3. Decide       2–3 options with trade-offs and reuse points
                → an independent critic (without the recommendation) attacks them
                → each significant decision is put to you, one at a time → cites → YOU CONFIRM

4. Render       Fill a template (yours, one found in the repo, or the bundled default)
   or hand off  ...or pass the record to any doc-writing skill or agent, which reports gaps instead of filling them
```

Everything goes into one **design record**, a Markdown file inside `.git` that is never tracked. It
survives across sessions, so you can resume, and resuming re-checks every citation first. Every claim
about the system carries one tag:

- `[verified: path:line]`: read in the code. `scripts/cites` fails if the file or the lines don't exist.
- `[verified: cmd: …]`: the output of a command you approved.
- `[assumption]` or `[hypothesis]`: not verified, and kept visibly marked in the final doc.

Investigation is read-only. Any call to a remote system (a cluster, cloud, database, tracker or wiki)
is proposed with a reason and runs only once you approve it. Whatever it can't reach becomes an
assumption or an open question, never a guess.

It only runs when you invoke it, never on its own, and it adds nothing to your repository except the
doc you ask for.

## Install

Add the repository as a marketplace and install the plugin:

```sh
claude plugin marketplace add awabcodes/behave
claude plugin install behave@behave
```

Or from inside Claude Code: `/plugin marketplace add awabcodes/behave`, then `/plugin install behave@behave`.

To try it without installing, load it for one session:

```sh
claude --plugin-dir /path/to/behave
```

Then run `/behave:behave <TICKET>` or `/behave:design <TICKET>` inside the repository you're working on.

**Requirements:** git, a POSIX `sh`, and `python3`. If `python3` doesn't already have PyYAML, `lint`
creates a plugin-local venv with it on first run, so no system-wide installs are needed. `cites` uses
only the standard library.

## Components

| Path | What |
|---|---|
| `skills/behave/SKILL.md` | The loop: stages, gates, spec format, rules, rubric |
| `agents/test-writer.md` | `behave:test-writer`, which writes tests from the spec only and reports ambiguity instead of guessing |
| `agents/reviewer.md` | `behave:reviewer`, read-only, with two modes: spec critique and line-by-line test review |
| `scripts/lint` | Validates a spec. Exit 0 `OK`, 1 rule errors (`<path>: <message>`), 2 unreadable |
| `scripts/frozen` | Reports any change to files from the `test: <TICKET>` commit. Exit 0 OK, 1 VIOLATED, 2 cannot run. Read-only |
| `skills/design/SKILL.md` | The design session: record format, evidence tags, stages, gates, critic prompt, handoff contract |
| `skills/design/template.md` | Lean default design-doc template (context, goals, design, alternatives, cross-cutting, open questions) |
| `scripts/cites` | Checks every `[verified: …]` cite in a design record. Run from the repo. Exit 0 `OK`, 1 broken (`<line>: <cite>: <reason>`), 2 unreadable. Read-only |
