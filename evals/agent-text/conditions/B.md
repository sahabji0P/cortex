# Notes for agents working on Cortex

Cortex is the backend for "gems", the user's assistants, reached by a call or in writing.
Each gem has one stored conversation. Its only client is the macOS app in
`../cortex-desktop` (<https://github.com/sahabji0P/cortex-desktop>), which mirrors this
backend's routes, frames and fields by hand.

## Checks

`uv run ruff check app tests scripts`, `uv run ruff format --check app tests scripts`,
`uv run pyright` and `uv run pytest`; CI runs them and `scripts/check_commits.py`. Tests
pin the layering, the contract (`tests/contract.json`), and that docs/chat-contract.md
names every route, frame and log kind. A failing check's message says what to do.

## What the checks cannot catch

- A change the app can see (a route, a status or error it answers, a frame, a field) is a
  contract change, whether or not `tests/contract.json` moves: say "Contract change:" in
  the commit and the pull request, update docs/chat-contract.md, and name the app's pull
  request that follows. The app plays a call's audio by the rules in the contract's
  "Calls" section, and the backend judges interruptions by its own copy of them: change
  both or neither.
- Never change what a gem was already sent. Its instructions change only when the user
  changes them; the date and time are a line of ours in the conversation.
- Store each thing the moment it is final. Writing the log never fails a reply. Nothing
  in the log but what the gem remembers is sent to a model (docs/architecture.md, rule 4).
- A new thing a gem does is a new kind of log entry (`LogKind`), never a store of its own.
- The repository is public: no transcripts, records, a real gem's instructions or a real
  gem's name in code, tests or docs.

## Docs

Each fact has one home; link to it, never copy it. The contract is docs/chat-contract.md
(the app cites it by name, and its "Connections" and "A gem's log" by heading). The
topic docs are docs/architecture.md, observability.md, gems.md, models.md,
connections.md, watches.md, workers.md and voice-spec.md. Change a doc in the same work
as the code it describes. docs/darbar-notes.md is the plan in short lines: read it before
designing something new, use its words, and add a line for anything new or put off.

## Commits

Small commits, one per step a reader would follow, bottom-up: a setting, an adapter, an
entity, the routes, the link's frames, then the docs (the contract, then the topic docs,
then the notes). A test goes with the code it tests. Each commit passes the checks by
itself. Never one bulk commit.
