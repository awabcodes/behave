---
name: behave
description: Spec-first, tests-first loop for one ticket. Grills the user into a behaviors spec, has a fresh subagent write tests from it, proves they fail for the right reason, freezes them in a "test:" commit, then implements until green without touching them. Use when the user runs /behave, pastes a ticket (Jira or text) and wants it built tests-first, or asks for verified, behavior-driven tests before code.
---

# /behave

One ticket → behaviors spec → frozen tests → code. The goal is tests that check the *real* need and
keep catching regressions when agents change the code later.

**Principles.** Scripts judge; agents write. Use the repo's existing test commands and conventions;
add no files or config to the repo. The only artifacts are a temp spec and the commits.

```
ROOT   = ${CLAUDE_PLUGIN_ROOT}                                # this plugin's root directory
SPEC   = $(git rev-parse --git-dir)/behave/<TICKET>.yaml       # inside .git: never tracked, survives sessions
lint   = "$ROOT/scripts/lint" <SPEC>                           # exit 0 OK, 1 rule errors, 2 unreadable
frozen = "$ROOT/scripts/frozen" <TICKET>                       # run in the repo; 0 OK, 1 VIOLATED, 2 cannot run
```

If `${CLAUDE_PLUGIN_ROOT}` above was not filled in with a real path, locate the plugin by globbing for
`**/behave/scripts/frozen` under `~/.claude/plugins` (or the `--plugin-dir` in use) and use that root.
Quote the paths; they may contain spaces.

## Start / resume

Input: a Jira key, pasted ticket text, or nothing (ask). `TICKET` must match `[A-Za-z0-9][A-Za-z0-9._-]*`;
for pasted text without a key, propose a short slug and confirm it.

Determine the stage from state. Don't rely on memory:

| State | Go to |
|---|---|
| No SPEC | Stage 1 |
| SPEC `status: draft` | Stage 1 (continue grilling / review) |
| SPEC `status: spec-approved` | Stage 2 |
| `git log --format=%s` has `test: <TICKET> …` and SPEC `status: tests-approved` | Stage 3 |
| Stage 3 and every level green and `frozen` OK | Merge-ready: report and stop |

## Stage 1: Spec

1. **Read the ticket and the code first.** Find current behavior, the code paths touched, existing tests
   per level, how the repo runs them (package.json scripts, Makefile, CI config, README). Never ask the
   user what the code can answer.
2. **Grill the user**, one question at a time, each with your recommended answer. Ask only about intent,
   priorities and tradeoffs. Fill every header field:
   `problem`, `success_signal` (how you'd *know* it works, e.g. a user-visible change, a log, a metric),
   `constraints`, `tradeoffs` (accepted on purpose), `non_goals`, `assumptions`, `test_cmds`
   (one command per level used, confirmed with the user).
   `problem` and `success_signal` must be concrete. No placeholders.
3. **Write behaviors.** Each one is one scenario: `given` / `when` / `then` (a list of atomic, observable outcomes).
   - `kind: change` for new or modified behavior (must be RED before coding); `kind: preserve` for
     existing behavior on the touched paths that must not change (must be GREEN before coding).
   - `tag`: happy | edge | failure | nfr | observe. At least one `failure`. Either an `nfr` behavior
     or a top-level `no_nfr_reason`.
   - `method` per behavior or per then item, picked by the [Level rule](#level-rule).
   - `fakes` only within the [Fake policy](#fake-policy), each with `what`, `category`, `why`.
   - NFR then lines use [deterministic proxies](#nfr-rule).
   - If the right level has no infra in the repo: **stop and tell the user.** If they accept a lower level,
     record it as a `tradeoff` on that then item. Never drop a level silently.
   - Code untestable without a seam: a tiny seam (inject a clock, pass a client in) is allowed, with no
     behavior change. Anything bigger: stop and let the user decide (split it out).
4. **YAML hygiene.** Quote any string containing `: ` or starting with a special character
   (`'...'`, double `''` inside). Unquoted, `- stderr says "usage: x"` silently becomes a mapping.
5. Run `lint`. Fix until `OK`.
6. **Spec critique.** Spawn the `behave:reviewer` agent in *spec mode* with the SPEC path and repo root.
   It must not see this conversation.
7. Show the user the spec as readable text plus the critique, with your proposed fixes. Apply what they
   accept, re-run `lint`. **User approves**, then set `status: spec-approved`.
   Also give them a paste-ready version of the header + behaviors for the Jira ticket.

### Spec format

```yaml
ticket: PROJ-123
status: draft                       # draft | spec-approved | tests-approved
problem: Exports fail permanently when the upstream API returns a transient 503.
success_signal: export.failed{reason=upstream_503} drops; users see a retryable error.
constraints: [no new dependencies]
tradeoffs: ['up to 7s extra latency on the failure path']
non_goals: [changing the export format]
assumptions: [upstream 503s are transient]
test_cmds:
  unit: make test
  integration: make test-integration
behaviors:
  - id: B1
    tag: failure
    kind: change
    method: integration
    given: the upstream API returns 503 for every call
    when: a user triggers an export
    then:
      - the user sees error EXPORT_UPSTREAM_UNAVAILABLE
      - the upstream is called exactly 3 times with backoff 1s, 2s, 4s (controlled clock)
      - no export rows are written
    fakes:
      - {what: upstream HTTP, category: transport-fault, why: inject 503s at the transport}
      - {what: clock, category: time, why: backoff must not wait in real time}
  - id: B2
    tag: nfr
    kind: preserve
    method: integration
    given: an export of 10 rows and an export of 10000 rows
    when: each export runs
    then:
      - both run the same number of DB queries (no per-row queries)
      - no more than 500 rows are held in memory at once
```

## Stage 2: Tests

1. **Write.** Spawn `behave:test-writer` with the SPEC path and repo root. It sees only those and the code.
   If it reports ambiguities, they are spec gaps: go back to Stage 1 for those items (user approves),
   then send it back.
2. **Red check.** Run each `test_cmds` level the spec uses. Show the user one line per behavior:
   - `change` tests must FAIL **on their assertion**, with an expected-vs-actual message about that behavior.
     Import errors, missing fixtures, crashes and collection errors are not valid red.
   - `preserve` tests must PASS.
   - A new test that isn't collected/run counts as a failure of the check.
   Any mismatch: **stop.** A green `change` test means the behavior already exists or the test is hollow.
   A red `preserve` test means the spec misreads current behavior. Fix the test or the spec, and the user decides which.
   A `change` test that passes against the unimplemented code only because it asserts nothing the
   code must do is deleted or merged ([rubric 9](#test-rubric)), not kept.
3. **Test review.** Spawn `behave:reviewer` in *tests mode* (fresh; not the writer). It returns a
   line-by-line table against every then line plus rubric violations.
4. Show the user the red-check lines and the review table with proposed fixes. Apply what they accept
   via the test-writer, then re-run the red check. **User approves.**
5. **Commit** only the test files (and test fixtures/helpers) as one commit. Subject:
   `test: <TICKET> <short summary>`. Body, rendered from the spec:
   ```
   Problem: …
   Success signal: …
   Constraints: / Tradeoffs: / Non goals: / Assumptions:   (one "- item" per line)
   Behaviors:
   B1 [tag/kind] given …; when …
      - then line
   ```
   This commit is the frozen contract; `git log`/`git blame` on a test leads future agents to its intent.
   Then set SPEC `status: tests-approved`.

## Stage 3: Implement

1. Implement in this session until every level in `test_cmds` is green.
2. **Never edit files from the test commit.** Run `frozen` after implementing and before reporting.
3. **Amendment protocol.** If a test or the spec turns out wrong, stop and classify:
   - *test bug* (spec right, test wrong) → test-writer fixes it → red check for that behavior → review;
   - *spec gap* (missing case) or *spec wrong* (a then line is impossible/undesirable) → Stage 1 for
     that item → test → red → review.
   The user approves every amendment. Then **rewrite the single test commit** (e.g. `git commit --fixup`
   + `git rebase --autosquash`, or amend if it is HEAD) so there is still exactly one `test: <TICKET>`
   commit. Update its message if the spec changed. Re-run `frozen`.
4. **Merge-ready** = all `test_cmds` levels green, `frozen` OK. Report: behaviors with their tests'
   results, any recorded tradeoffs, amendments made, and anything you noticed but left out of scope.

## Level rule

Test where the bug would actually show up, through the public interface (API, CLI, UI entry point,
public module API), never through private functions or internal calls.
- **e2e**: user-visible flows across the system.
- **integration**: anything touching storage, queues, serialization, concurrency, or a real boundary.
  Use the real dependency (container, temp dir, real DB).
- **unit**: pure logic with many input combinations.

## Fake policy

Real by default. Your own code is never mocked. Infrastructure you own (DB, cache, queue, filesystem)
is real. Allowed fake categories only:
- `third-party`: APIs you don't own; prefer recorded or contract-verified fakes over hand-written stubs.
- `time`, `randomness`: injected/controlled, never real.
- `transport-fault`: timeouts, 5xx, resets injected at the transport, so your real handling code runs.

## NFR rule

No wall-clock assertions. Assert the deterministic cause instead: query count (same for 10 and 10k rows),
call counts, batch/memory bounds (never holds more than N rows), payload size, configured timeouts and
backoff via a controlled clock. Real latency or load budgets go in `constraints`, recorded but not tested
here. `lint` rejects raw time units in nfr then lines unless the behavior has a `time` fake.

## Test rubric

Every test must satisfy all of these. The writer follows this list, the reviewer checks against it, and the user reviews with it.
1. **Complete**: every `then` line has an explicit assertion.
2. **Observable**: asserts outcomes through the public interface (responses, persisted state, emitted
   events/logs, exit codes, output), never internal calls or private state.
3. **Real by default**: fakes only as the spec justifies, within the fake policy.
4. **Deterministic**: no sleeps, real clock, unseeded randomness, order dependence, or dependence on the
   developer's machine config.
5. **Isolated**: each test owns its setup; no shared mutable state.
6. **Readable as the spec**: arrange/act/assert mirror given/when/then; the name describes the behavior
   (no behavior IDs in names).
7. **Fails meaningfully**: the failure message says which promise broke.
8. **Follows the repo's conventions** for that level: location, naming, fixtures, helpers, runners.
9. **Meaningful**: it can fail against a *plausible* wrong implementation.
   - One test per scenario (given + when), asserting all of its then lines, not one test per line.
   - No tests of the language, framework, libraries or OS.
   - No obvious/empty tests ("doesn't crash", "returns something", restating a constant).
   - Nothing that isn't in a then line.
