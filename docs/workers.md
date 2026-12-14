# Workers

A gem can send tasks to workers of its own. A worker works for that one gem, its boss,
in the background, and answers it. Every frame and field the app reads is in
[the contract](chat-contract.md#workers). The code is
[`worker_ent.py`](../app/entities/worker_ent.py).

## What a worker is

- **A gem config with a boss.** `boss` is the id of the gem it works for, null for a
  gem (see [Gems](gems.md#a-gems-config)). Everything a gem has works for it unchanged:
  its stored conversation, its log, its cache and cold start, its compaction, its cost.
  Every route of a gem works with its id.
- **It belongs to one boss**, and never talks to the user: it has no calls, no watches
  and no workers of its own, and a message to it is refused. The gem list holds gems
  only.
- **It keeps its context between tasks.** Its boss chooses, for each task, to continue
  it, to start it fresh (reset first), or to compact it first.
- **It is made by its boss**, the first time the boss sends a task under a new name. It
  is given that name, the worker instructions (`WORKER_INSTRUCTIONS` in
  [`gem_ent.py`](../app/entities/gem_ent.py): you work for a gem, you get a task, you do
  it with your tools, your last message is your answer and all your gem sees), and the
  model and built-in tools its boss has then, or the model its boss names for it
  ([below](#the-model-of-a-worker)). From there they are its own, the user's to change
  as a gem's are: its boss's model can change and its own stays. Its name is its own
  among its boss's workers only, whatever its case.
- **It is not told the Darbar text**
  ([`instructions.py`](../app/entities/instructions.py)): only its own instructions.
- **It may use exactly the connections its boss may use**, with the same narrowings for
  one tool, looked up through its boss for every turn. Its own id cannot be named on a
  connection.
- **Deleting a gem deletes its workers**, and keeps them as it is kept: with their logs,
  marked `deleted_at` (see [Gems](gems.md#deleting-a-gem)).

## The boss's tools

Every gem that is not a worker is offered four tools for its workers, in a call and in
writing, after its tools to watch with:

- **`send_worker(worker, task, context, model)`** sends a task. `worker` is a short
  name the boss picks (a new one makes the worker), `task` the brief in plain words,
  `context` `continue`, `fresh` or `compact`, and `model` `same` or the name of a model
  (see [The model of a worker](#the-model-of-a-worker)). It returns at once: "Sent to
  reader. Its answer comes back to you as an event." It is refused, as its result, while
  that worker is working ("reader is still working on its last task: stop it, or wait
  for its answer"), and while four of the gem's workers are (`MOST_WORKING`). What is
  decided (which worker, whether it works, how many do) is decided under one lock for
  each boss (the gem entity's, which a delete holds too), so tool calls made in one
  round cannot make the same worker twice or pass the four.
- **`stop_worker(worker)`** stops one. Its result says it stopped, once its task's turn
  is stored. Nothing else tells the boss.
- **`retire_worker(worker, reason)`** soft deletes an idle worker owned by the gem making
  the call. The gem gives a name or id that matches exactly one of its workers and
  a nonblank reason. The tool refuses to
  retire a worker during a task or compaction and lets the work finish. The reason is
  kept in the boss's tool arguments. The tool returns the result to the boss
  and sends `worker.changed` to the app. Retirement creates no event or wake.
  The worker's config, chat, log and cost stay readable under its original id, and
  its name is free for a new worker.
- **`workers()`** lists them, a line each: its name, id and model, `idle`, `working` or `compacting`, the first line
  of its latest task, the size of its context in tokens (the estimate
  [`GET /context`](chat-contract.md#get-v1gemsgem_idcontext) gives), and how long ago
  it was last active. Size and age only: never its cache or its cost.
- **`worker_activity(worker)`** looks at one, named by its name or its id (as are the
  workers of `stop_worker`); its description says to use it, not the list, to see what a
  worker is doing now. It never steers it, wakes it, or writes
  anything. While it works: its task, how long ago it started, how many requests it
  has sent the model, what it does now (thinking, writing, or running which tool for
  how long), its tool calls this task (the latest 10, each with its arguments cut to
  120 characters), and the last 1,500 characters of its text so far. That is read from
  its reply in memory ([`written_ent.py`](../app/entities/written_ent.py)): the text of a
  request still running is in no log yet. Idle: its latest task and the last 1,500
  characters of its last answer, from its log.

### The model of a worker

The boss sees the available models and their providers in the tool description.
It can call `workers()` to see the live list and each worker's status.

At the next turn in chat or a call, Cortex appends a roster note if the boss needs
its first snapshot, a refresh after reset or compaction, or an update for changed
names or models. A deletion can leave an empty roster. The note contains only worker
names and configured models. A blank model uses the server default. The note stays
in the boss's history, outside the instructions. Cache expiry alone adds no note.

Successful `send_worker` results include the name and configured model, and
successful `retire_worker` results remove the name from the known roster. The
historical credit recovery event can include the saved model. Cortex uses results
and events already in the request's history when deciding if a roster note is needed.
Worker config edits wait for the next turn. They create no event and wake no gem.

| `send_worker` model | New worker | Existing idle worker |
| --- | --- | --- |
| `same` | Copies its boss's model | Keeps its saved model |
| A model name | Starts on that model | Saves that model before the task starts |

A switch keeps the worker's id and follows the requested `context`. With `continue`,
the new provider gets the retained conversation on a cold start. The tool result tells
the boss what changed. An unknown model, a missing key for a named model, a busy worker
or a full set of running workers leaves the config alone.

### When a provider fails

A worker uses the same [fallback models](models.md#fallback-models) as a gem. Its
task, attempts and tool results stay under one turn. The boss gets one event with
the task's outcome. When Cortex uses a fallback during the task, that event also
says which provider and model failed and why, which fallbacks were tried, and whether
an OpenAI attempt went through CLIProxy. It asks the boss to tell the user about
the fallback and the outcome. Fallback leaves the worker's configured model as it
was. The boss can choose a configured model with `send_worker`.

## How a task runs

A task runs as a turn of the worker's own conversation, the way a reply an event wakes
runs: chat runs it ([`chat_ent.py`](../app/entities/chat_ent.py)), sent to every socket
open when it begins, and made and stored even with none. It begins with `chat.task`.

1. With `fresh`, the worker is reset first, as the user resets a gem. Otherwise it may
   be compacted first (see below).
2. The turn takes the worker as a reply does: a reset or compaction that holds it is
   waited for.
3. The worker's next request is built as any gem's is, and its turn's number is taken.
   The boss's log gets `worker.sent`, naming that turn, and the turn opens `by` `boss`,
   naming that entry (see [Observability](observability.md#who-caused-what)).
4. The task is the message the turn answers: a user message whose source is `boss`. It
   is given the time first, when one is due, in the time zone the app last sent the boss.
   That zone is kept in memory only: after a restart, until the app sends it again, the
   time is given in UTC.

## Compacting a worker

A worker is compacted before a task, with the compaction the user asks for
([`compaction_ent.py`](../app/entities/compaction_ent.py)), in two cases:

- **Its boss asks**, sending the task with `compact`. The log says `by` `boss`.
- **It is past its line.** Before any other task that is not `fresh`, a worker whose
  context is estimated past 150,000 tokens (`WORKER_COMPACT_OVER` in
  [`compaction.py`](../app/entities/compaction.py)) is compacted by itself. The size is
  the estimate `GET /context` gives. The log says `by` `auto`.

A gem is never compacted by itself: only when the user asks (the app offers it past
70,000 tokens).

The compaction comes before the task's turn opens: in the worker's log, before the
task's `turn.opened`, and so before the boss's `worker.sent` too. With nothing to
compact, the task runs at once. A compaction that fails ends `failed` in the log
(`compaction.ended`, with why), and the task runs on the conversation as it was. A size
that cannot be worked out compacts nothing. Nothing cuts a compaction: a `stop_worker`
meanwhile is answered once it is over, and the task does not begin. Whoever listens is
told the worker changed.

## The answer

When a task ends, its boss is told what came of it as an event, through the sink every
watch hands its events to ([`events_ent.py`](../app/entities/events_ent.py)). So it
never cuts a reply, waits for the boss's next turn, and wakes a quiet boss, in writing or
in a call (see [the architecture](architecture.md#one-conversation)).

| How it ended | The boss is told |
| --- | --- |
| It answered | `worker.done`, with the worker's last message, cut to 20,000 characters |
| Its model failed, or its turn could not be stored, or no reply could be made | `worker.failed`, with why |
| The user reset or deleted the worker meanwhile | `worker.failed`, "It was reset before it finished." or "It was deleted before it finished." |
| Its boss stopped it, or its boss was reset after it sent the task: even once the worker's answer was written, while it was stored or on its way to the boss | Nothing |
| The backend restarted while it ran | `worker.failed`, "lost when the backend restarted", once, after startup |

The tag the boss is told names its worker, in a plain line of its own, not the words a
watch's event is told in. Each event has an id of its own (the worker and its turn), so
one handed over again is kept once.

## Stopping

Stopping cuts the task where it is, as a new message cuts a reply: what was sent of its
text is kept, ending in "…". Its tool calls still running are stopped with it, each
given a result of ours that says so, so none is left running in the background with a
placeholder (see [`written_ent.py`](../app/entities/written_ent.py)). A reply cut any
other way still leaves its calls running, as before.

## Reset, delete and restart

- **Resetting a boss** stops its workers that are working, tells it nothing, and keeps
  them and their conversations. Resetting a worker resets its own conversation only.
- **Deleting a boss** deletes its workers, each as a gem is deleted: kept, with its log
  and the boss's `deleted_at`, and listed by its boss's `/workers` still. Deleting a
  worker that is working stops its task, which is written down as cut. A worker deleted
  on its own leaves its boss's list, even once the boss is deleted, and its name is free:
  the boss's next task under it makes a new worker. The app can list independently
  deleted workers through the [retired workers route](chat-contract.md#workers).
- **Deletion, retirement and dispatch take turns.** They share the boss's lock.
  `send_worker` holds it from its check of the boss until its task is counted as
  working. Compaction takes the same lock to claim the worker's conversation. Deleting
  a boss cuts tasks already sent and deletes the workers carrying them out. A boss's reply
  that runs on after the delete sends no task: `send_worker` answers that it was
  deleted.
- **A restart.** A task runs in the backend's memory, so a restart loses it. At startup
  ([`main.py`](../app/main.py)), after the events waiting, each worker whose last turn
  was opened by its boss and never closed has the boss told `worker.failed` first, and
  the turn then closed as `failed` with the same words. One told and not closed (the
  backend stopped in between) is told no second time. A deleted worker is passed by.

## What the app is told

The link sends `worker.changed` `{gem, worker}` to every socket when one of a gem's
workers is made, starts a task, ends one, is compacted, reset, saved or deleted. The app
then reads `GET /v1/gems/{gem}/workers` again.

## Not in this version

- A task lost to a restart while its worker is compacted first is not told: its turn
  had not opened, so nothing in the log says it was sent.
- A worker's answer that is stored when the backend stops before its boss's `event.came`
  is written is not told: its turn is closed, so a restart does not count it lost.
