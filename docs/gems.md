# Gems

A gem is one of the user's assistants. Cortex is the name of the project, which holds
the gems, not of an assistant. Every call and every written reply is with a gem.

## A gem's config

Each gem has one config, kept in the `Gems` collection but treated like a config file.
It is the one home of a gem: what a call or a chat acts on, and what the app shows of
it. It is in [`app/entities/gem_ent.py`](../app/entities/gem_ent.py).

| Field | Meaning |
| --- | --- |
| `version` | the version of the config's shape, 6 today. Every stored config carries it |
| `name` | what the gem is called: required, trimmed, at most 100 characters. No other gem has it, whatever its case (a deleted gem aside): another gem's name is a 409 when a gem is made or renamed. A save that keeps a gem's name never fails for it |
| `description` | one line on what the gem is for, shown under its name. The model is not told it. May be empty; at most 200 characters |
| `image` | the gem's picture, as one value the backend does not read: today the app's built-in face and colour, later perhaps the address of a picture. Null for none; at most 500 characters |
| `instructions` | plain text saying who the gem is and how it behaves. A gem made with none, or blank ones, is given the default instructions: how to talk in a call and how to write. After that they are stored as they are sent, so blank means the user removed them. At most 20,000 characters |
| `model` | a `name` from `GET /v1/voice/models`, or null for the configured default (`VOICE_MODEL`). A stored name that is no longer offered is read as null |
| `thinking` | how much the gem asks its model to think: `low`, `medium`, `high` or `max`, or null for none, which is what the model does without a setting (each model's least, and a little more while a search has no result yet). Each model maps it onto what it offers, never below its own least ([Models](models.md#thinking-levels)). A stored level this code does not know is read as null |
| `speaks_first` | whether the gem greets the user when a call connects. Default false |
| `tools` | the names of the built-in tools it may use, no name twice. Default `["web_search"]`, the only one there is today. Any other name is refused when a gem is made or changed. A connection's tools are not named here: who may use them is said on the connection (see [Connections](connections.md#who-may-use-what)) |
| `voice` | the voice its replies are spoken in, as the app names it. Null for none chosen; at most 100 characters. Kept, but a call does not use it yet |
| `speech_speed` | how fast it is spoken, 0.5 to 2.0. Default 1.0. Kept, but a call does not use it yet |
| `boss` | for a worker, the id of the gem it works for; null for a gem. Set when its boss makes it, and never changed: a save that names it leaves it out (see [Workers](workers.md)) |
| `deleted_at` | when the gem was deleted; null for one that is not. Set by a delete, and never by a save (see [Deleting a gem](#deleting-a-gem)) |

A gem is offered `web_search` only if its `tools` name it and it can run: on an OpenAI
model when OpenAI is set up, on an Anthropic model when `PARALLEL_API_KEY` is set (which
search runs is in [Models](models.md#web-search)). With it come the tools of the
connections open to it. With any tool comes
`cancel_tool_call`. A stored config that names a tool which has since gone still loads:
it is just not offered.

### Versions

Something new (skills, say) is added by raising the version and writing one step that
brings older configs up to the new shape (`upgrade_gem_document`):

- **Version 1** is the first shape. A config with no version is read as version 1.
- **Version 2** added `description`, `image`, `voice` and `speech_speed`. A version 1
  config reads with nothing chosen for them.
- **Version 3** made the rules for a call and for writing part of a gem's instructions,
  where the code used to add them. An older config's instructions read as its own text,
  a blank line, then the default instructions (or the defaults alone if it had none).
- **Version 4** added `boss`. An older config reads as a gem's: `boss` null.
- **Version 5** added `deleted_at`. An older config reads as a gem not deleted.
- **Version 6** added `thinking`. An older config reads as one that asks for no level,
  as every gem did.

An older config is stored in the new shape the next time it is changed, whatever the
change. A delete is not such a change: it sets `deleted_at` alone, so even a config this
code cannot read can be deleted. A config from a newer version than the code knows is
refused: a call with that gem gets `call.failed`, and a message `chat.error`.

## What a gem is told

What a gem is told is one text, the same in a call and in writing, whichever tools it is
offered. It is put together in
[`app/entities/instructions.py`](../app/entities/instructions.py), from what changes
least to what changes most:

1. **The Darbar text**: the environment, the same for every gem (below).
2. **"You are {name}."** and the gem's own instructions. By default these say how it
   talks in a call and how it writes.
3. **What the model itself needs**: on an Anthropic model, the line that explains
   `<note>` tags.

A worker is told no Darbar text: only "You are {name}." and its own instructions, which
start as the worker instructions (see [Workers](workers.md)).

The order keeps the start of every request the same for as long as possible, which is
what a prompt cache needs. **Nothing in it changes by itself**: the instructions change
only when the user edits something. What changes as the conversation goes is said by
lines of ours in the conversation instead:

- whether it is spoken or written: "The user has called you. From here on the
  conversation is spoken." before every call's first turn, and "The call has ended.
  From here on the conversation is written." before the first written turn after a
  call;
- the date and the time, in the user's time zone (see
  [the contract](chat-contract.md#the-time)).

The texts in full, as the code has them, are in
[the spec](voice-spec.md#the-instructions).

## The Darbar text

The Darbar text is what every gem is told first: what a call and writing are, what a
reply ending in "…" means, and what a late tool result is. It is a setting the user can
change, in [`app/entities/darbar_ent.py`](../app/entities/darbar_ent.py).

- **Until the user changes it**, it is a built-in text (`DEFAULT_DARBAR`): a draft the
  owner has yet to read.
- **A text the user writes takes its place whole**, so a gem told an empty or custom one
  is not told what the built-in one says. An empty one means gems are told nothing
  there.
- It is kept as one document in the `Darbar` collection, at most 4,000 characters.
- **When a change applies.** A call reads it once, when it opens, and keeps that text to
  its end, so a change reaches the next call, never one already open. A written reply
  reads it each time, so a change applies from the next message.

## Backing up and moving gems

[`scripts/gems.py`](../scripts/gems.py) writes gems to a file, with everything they
remember, and loads them into a database, for a backup or to move them to another
database or machine:

```bash
uv run python -m scripts.gems export --out gems.json             # every gem
uv run python -m scripts.gems export GEM_ID ... --out gems.json  # these gems
uv run python -m scripts.gems import gems.json --dry-run         # what it would write
uv run python -m scripts.gems import gems.json --db other        # into another database
```

- **What is copied.** Each gem's config, its workers' configs, and every entry of their
  logs, exactly as stored and with their ids, in MongoDB's canonical Extended JSON,
  under a header: the format's version, when, from which database, and the counts. An
  id must be a gem's: a worker comes with its gem. The database is the one in `.env`,
  unless `--db` names another on the same server. The file holds whole conversations:
  keep it private.
- **Deleted gems too.** A deleted gem is kept in the database (see
  [Deleting a gem](#deleting-a-gem)), so an export with no ids takes every gem, the
  deleted ones too, each with its `deleted_at`, and every worker of each, deleted or
  not: a backup keeps everything. An id may name a deleted gem.
- **What is not.** Connections and watches: they hold secrets and belong to one machine.
  A gem moved to another machine has no watches there, and may use none of its
  connections until the user opens them to it.
- **An import is all or nothing.** It refuses, writing nothing, if any gem or worker in
  the file is in the database already or has log entries there, or if a gem of the file
  that is not deleted has the name of a gem in the database, or of another in the file,
  and says which. So one file cannot be imported twice into the same database. It writes the logs first, then
  the configs, and takes out what it wrote if a write fails part-way, or the import is
  interrupted (Ctrl-C). If that fails too, it names every gem and worker of the file
  whose config and log entries may be left, to delete by hand.
- **A deleted gem comes in deleted**, as it was in the file: kept, with its log, out of
  the gem list. It cannot be brought back into the database it was deleted from: it is
  still there, so the import refuses it. Bringing a deleted gem back is put off.
- **A backend running on the database can stay running.** It keeps no list of gems in
  memory: the list, a config and a conversation are read from the database when they
  are asked for, so imported gems show the next time the app reads the list. Where a
  gem's log stands is read the first time the backend uses that gem, and counted in
  memory from then on; an import takes only ids the database does not have, so the
  backend holds nothing of them yet. The one way to break it is a gem removed behind
  the backend's back (by hand in the database) and imported again before the backend
  restarts: the backend would number its log from where it was.
- **What waits for a start.** A backend does two things only when it starts: it reads
  the events that wait for each gem, and wakes it with them, and it tells a gem of a
  worker's task that a restart cut off. So an imported gem with events waiting is told
  them only after a start, and a worker exported in the middle of a task is reported
  lost to its gem only after a start. Restart the backend if that matters.
- **Export a quiet gem.** An export reads what is stored: what a reply or a worker's
  task in progress has not stored yet is not in the file.

## Routes

| Route | Does |
| --- | --- |
| `POST /v1/gems` | makes a gem (201). Another gem's name is a 409 |
| `GET /v1/gems` | lists them in the order they were made. Changing a gem does not move it. A worker is not listed, nor a deleted gem |
| `GET /v1/gems/deleted` | lists the deleted gems, the latest deleted first. A worker is not listed |
| `GET /v1/gems/{gem_id}` | one gem, deleted or not |
| `PATCH /v1/gems/{gem_id}` | changes only the fields sent. Only `model`, `thinking`, `image` and `voice` may be null. A new name that another gem has is a 409 |
| `DELETE /v1/gems/{gem_id}` | deletes it (204), and its workers with it, and keeps them with their logs (see [Deleting a gem](#deleting-a-gem)) |
| `GET /v1/gems/{gem_id}/workers` | its workers, the newest first (see [the contract](chat-contract.md#workers)). Every route here works with a worker's id. A worker's name is its own among its boss's workers: a save that takes another's is a 409 |
| `GET /v1/gems/{gem_id}/chat` | its conversation so far, calls included |
| `POST /v1/gems/{gem_id}/reset` | resets it (204): it starts again, knowing nothing from before. Its config and its log stay. 409 while it is in a call (see [the contract](chat-contract.md#post-v1gemsgem_idreset)) |
| `POST /v1/gems/{gem_id}/compact` | compacts its conversation now, as only the user does for a gem (a worker is also compacted before a task: see [Workers](workers.md#compacting-a-worker)): everything it remembers so far is sent as a summary from then on (200, with `summary` and `through`). 409 in a call or with nothing to compact, 502 if the summary could not be written, 500 if it could not be stored (see [the contract](chat-contract.md#post-v1gemsgem_idcompact)) |
| `GET /v1/gems/{gem_id}/context` | where its context stands: its estimated size, when its cache expires, when to offer a compaction, and what keeping the conversation and compacting it would cost (see [the contract](chat-contract.md#get-v1gemsgem_idcontext)) |
| `GET /v1/gems/{gem_id}/log` | its log (see [Observability](observability.md)) |

The Darbar text is read and set at `/v1/darbar` (see
[the contract](chat-contract.md#the-darbar-text-v1darbar)). Ids go out as strings, and a
missing or malformed id is a 404. There is no sign-in on
any of these: this backend has one user for now. What the app reads from them is in
[the contract](chat-contract.md).

### Deleting a gem

A deleted gem is kept, so what it did and what it cost are never lost
([`gem_ent.py`](../app/entities/gem_ent.py)):

- **A delete only sets `deleted_at`**, on the gem and on each of its workers, to one
  time: the workers deleted with it are those whose `deleted_at` is not before the
  gem's. Their configs and their logs stay as they are. The delete holds the gem's lock,
  as making a worker or a watch for it does, so none is made for it as it is deleted.
- **A config the code cannot read** can be deleted all the same. `GET /v1/gems/deleted`
  leaves it out, with a warning in the log, and its `/workers` lists all its deleted
  workers, since its time cannot be read to tell them apart.
- **Nothing runs it any more.** It is taken out of every connection that names it, its
  watches end, its workers that work are stopped, and nothing wakes it. A reply or a
  call under way runs to its end, and is written down.
- **Only the routes that read a gem see it**: the gem, its conversation, its context,
  its log and its workers. Everything else, in the code too, finds only the gems not
  deleted (`or_deleted` says otherwise), so a deleted gem is a 404 to every route that
  changes it, and its name is free: a new gem may take it, and a deleted worker's name a
  new worker. Which route answers what is in
  [the contract](chat-contract.md#a-deleted-gem).
- **Nothing brings it back** yet, nor removes it for good.
