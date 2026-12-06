# Agent-text ablation: results

The rules, written before any run: [PREREGISTRATION.md](PREREGISTRATION.md). Subject:
Sonnet 5.5, run headless. Judge: Codex. 18 runs, 3 for each task and condition.

## Scorecard (0 to 10)

| Task | Cond | Run scores | Median | Judge median | Median cost |
| --- | --- | --- | --- | --- | --- |
| t1 | A | 8.11, 9.11, 9.0 | 9.0 | 7 | $0.40 |
| t1 | B | 8.11, 8.31, 8.4 | 8.31 | 7 | $0.51 |
| t1 | C | 8.2, 8.11, 7.83 | 8.11 | 7 | $0.39 |
| t2 | A | 8.07, 8.4, 9.6 | 8.4 | 7 | $0.53 |
| t2 | B | 8.4, 8.6, 8.8 | 8.6 | 8 | $0.52 |
| t2 | C | 8.6, 8.0, 8.4 | 8.4 | 7 | $0.37 |

The rule's verdict is **C, the minimal root**: no larger set beats it by 2 points on either
task. It is C in every variant below as well.

| Variant | A−C, B−C on t1 | A−C, B−C on t2 |
| --- | --- | --- |
| As pre-registered | 0.89, 0.2 | 0.0, 0.2 |
| Without the commit items | 0.0, 0.2 | 0.0, 0.2 |
| Worst case for C (A and B get the commit point, C does not) | 1.0, 1.2 | 1.0, 1.2 |
| Without the contaminated run | 1.03, 0.34 | 0.0, 0.2 |
| Without all 3 suspect runs, plus the worst case | 1.08, 1.34 | 0.94, 1.2 |

Per run: `scorecard.json`. The judge's reasons: `judge.json`.

## What the docs did

- **Opened, in the 12 runs that had them:**
  - chat-contract.md: 12
  - darbar-notes.md: 7
  - README.md: 6
  - gems.md: 6
  - workers.md: 2
  - architecture.md: 1
  - observability, models, connections, watches and voice-spec: never.
- **Where text helped:** commits.
  - The 3 A runs that committed split their work and wrote "Contract change:".
  - The 2 C runs that committed made one bulk commit and did neither.
  - So it is now a check: `scripts/check_commits.py` refuses a commit that mixes code and docs, and a contract change the pull request does not say.
- **Where text cost:**
  - B's median cost was the highest on t1, and C's the lowest on both tasks. On t2, A cost the most and B about the same.
  - One B run read seven docs and cost $0.80, twice the others.
  - The code it produced was no better.
- **Where it could not show:**
  - The hidden probes saturated: every t2 run passed 29 of 29.
  - The prompts stated the contract, as they had to for the probes to be fair. That contract is what `gems.md` and `workers.md` would otherwise have supplied.
  - So the result is: no measurable benefit on tasks whose spec is complete. It is not "the docs are useless".
- **Rules no item measured:**
  - Link the app's pull request: now a CI check on the pull request's description.
  - Keep transcripts and a real gem's instructions out of this public repository: still only the owner's rule.
- **Judgment the rule deleted without measuring it:** both tasks came with a complete spec, so no run had a design to make. These lines of the old `AGENTS.md` were deleted by the rule, and nothing here shows they were not needed:
  - Read `docs/darbar-notes.md` before designing anything new, and use its words.
  - A new thing a gem does is a new kind of log entry, never a store of its own.
  - A cost is null when it is not known, never zero.
  - When the library of files is built in the backend, tell the app.
  - Order a piece of work's commits from the bottom layer up.

## Harness defects, found by the audit

- **Git config:** the runs inherited the machine's global git config, and with it 13 of 18 runs could not commit. That affects only the 1 point for commits. Fixed: the runner now gives each run a git config of its own.
- **Path leak:** the runs' directory names held the real project's path.
  - One run (t1, C) found the real checkout and read PR #73's commits.
  - One (t1, A) listed the checkout's files, and nothing more.
  - Two t2 runs at the same time shared a file name in `/tmp`; one only listed it.
  - The variants above drop these runs. Fixed: runs now live under `$RUNROOT`, a neutral directory, each with its own `TMPDIR`.
- **Usage limit and sleep:** the account limit voided the first 18 runs (amendment 1), and the Mac slept twice during the rerun. Neither touched the graded runs.
