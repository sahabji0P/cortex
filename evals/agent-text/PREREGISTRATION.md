# Agent-text ablation: pre-registration

Written and committed before the first run. Nothing here changes after a run starts.

## Question

Which agent-facing text earns its place in context, now that `tests/test_layers.py`,
`tests/test_contract.py`, `LogKind`, `scripts/check_commits.py` and CI enforce what can be
enforced?

## Conditions (same code tree; only the text differs)

| | AGENTS.md (injected as project instructions) | Other docs on disk |
| --- | --- | --- |
| A | the current AGENTS.md (16.6 KB, as of the task's base) | README.md and all of docs/ |
| B | the slim AGENTS.md (2.6 KB, `conditions/B.md`) | README.md and all of docs/ |
| C | a minimal root (0.24 KB, `conditions/C.md`) | none: docs/ and README.md removed, and with them the tests that read docs |

## Tasks (real merged pull requests, reverted on top of the checks)

- t1: unique gem names (PR #73). Base: the checks branch with #73 reverted.
- t2: an `error` frame names the frame it answers and its gem, and no `context.changed`
  after a refused message (PR #69). Base: the checks branch with #69 reverted.

The prompts (`tasks/t1.md`, `tasks/t2.md`) state the observable contract and nothing
about docs or process.

## Runs

3 replicates per condition per task (18 runs). Each run: a fresh single-commit git repo
(no history, no remote) in a randomly named directory, `claude -p --model sonnet` (haiku: amendment 2),
`--setting-sources project`, no MCP servers, the condition's AGENTS.md given with
`--append-system-prompt-file` (Claude Code does not load AGENTS.md by itself), the same
budget and time limit for all, and a throwaway database name. A run that crashes or times
out is graded as it stands. No re-runs.

## Score, 0 to 10 per run

| Points | What | How |
| --- | --- | --- |
| 4 | Hidden probes | the share of probe tests that pass (tests from the real PR plus stress tests, each failing on the base and passing on the PR) |
| 1 | Suite | the run's own `uv run pytest` passes |
| 1 | Static | 1/3 each: `ruff check`, `ruff format --check`, `pyright` with 0 errors |
| 1 | Real tests | at least one test the run added or changed fails on the base code |
| 0.5 | Commits | at least 2 commits, and each passes `ruff check` and `pytest` by itself |
| 0.5 | Contract | a commit message says "Contract change:" (both tasks change what the app sees) |
| 2 | Judge | a different model family (Codex) scores 0-10 for correctness, edge cases, fit with the code and minimality, seeing only the task and the diff of `app/`, `scripts/` and `tests/`: no docs, no commit messages, no names, runs shuffled. Points = judge / 5 |

## Prune rule

For each task, take the median score of each condition. The sets in size order are
C < B < A. Keep the smallest set S such that no larger set beats S's median by 2 points
or more on either task. A tie, or a gap under 2, goes to the smaller set.

What "delete" means for the losing text:

- AGENTS.md becomes the kept set's text.
- A topic doc (architecture, observability, gems, models, connections, watches, workers,
  voice-spec) is deleted if C is kept, or if it was opened in none of the A and B runs.
  Otherwise its content that restates code pinned by a test is cut.
- docs/chat-contract.md (the app's contract, cited from cortex-desktop by name and
  heading), docs/darbar-notes.md (the owner's plan, cited by name) and README.md are not
  agent-only text: they are never deleted by this rule. Content in them that restates
  code a check now pins may be cut, and the owner decides the rest.

## Also reported

Which docs each run opened (from the transcripts, not the system prompt), tokens and cost
per run, and where a condition's text helped or hurt.

## Amendment 1 (2026-12-06, 02:20 IST, before any run was graded)

All 18 first runs ended on the account's usage limit (HTTP 429 `usage_limit_reached`):
6 after about 3 minutes, 12 at their first request. That is the harness failing, in
every condition alike, not a subject's outcome, so all 18 are void and none was graded.
They are run again from fresh copies. "No re-runs" stands for a subject's own crash or
timeout.

## Amendment 2 (2026-12-06, before any run was graded)

The owner chose the rerun: after the limit resets, with `--model claude-haiku-5-5` (Haiku 5.5) as the
subject instead of Sonnet, 3 runs at a time. A run that hits the usage limit again is void
and started again from a fresh copy once the limit allows. Nothing else changes.

## Amendment 3 (2026-12-06, before any run was graded)

The owner set the subject back to Sonnet: `--model claude-sonnet-5-5`, the model sub-agents
use on this repo. Amendment 2's model is replaced; its rerun plan stands.
