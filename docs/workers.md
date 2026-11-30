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
  it or to start it fresh (reset first).
- **It is made by its boss**, the first time the boss sends a task under a new name. It
  is given that name, the worker instructions (`WORKER_INSTRUCTIONS` in
  [`gem_ent.py`](../app/entities/gem_ent.py): you work for a gem, you get a task, you do
  it with your tools, your last message is your answer and all your gem sees), and the
  model and built-in tools its boss has then. From there they are its own, to change
  as a gem's are. Its name is its own among its boss's workers only, whatever its case.
- **It is not told the Darbar text**
  ([`instructions.py`](../app/entities/instructions.py)): only its own instructions.
- **It may use exactly the connections its boss may use**, with the same narrowings for
  one tool, looked up through its boss for every turn. Its own id cannot be named on a
  connection.
- **Deleting a gem deletes its workers.**

## The boss's tools

Every gem that is not a worker is offered two tools for its workers, in a call and in
writing, after its tools to watch with:

- **`send_worker(worker, task, context)`** sends a task. `worker` is a short name the
  boss picks (a new one makes the worker), `task` the brief in plain words, and
  `context` `continue` or `fresh`. It returns at once: "Sent to reader. Its answer comes
  back to you as an event." It is refused, as its result, while that worker is working
  ("reader is still working on its last task: stop it, or wait for its answer"), and
  while four of the gem's workers are (`MOST_WORKING`). What is decided (which worker,
  whether it works, how many do) is decided under one lock for each boss, so tool calls
  made in one round cannot make the same worker twice or pass the four.
- **`stop_worker(worker)`** stops one. Its result says it stopped, once its task's turn
  is stored. Nothing else tells the boss.

## How a task runs

A task runs as a turn of the worker's own conversation, the way a reply an event wakes
runs: chat runs it ([`chat_ent.py`](../app/entities/chat_ent.py)), sent to every socket
open when it begins, and made and stored even with none. It begins with `chat.task`.

1. With `fresh`, the worker is reset first, as the user resets a gem.
2. The turn takes the worker as a reply does: a reset or compaction that holds it is
   waited for.
3. The worker's next request is built as any gem's is, and its turn's number is taken.
   The boss's log gets `worker.sent`, naming that turn, and the turn opens `by` `boss`,
   naming that entry (see [Observability](observability.md#who-caused-what)).
4. The task is the message the turn answers: a user message whose source is `boss`. It
   is given the time first, when one is due, in the time zone the app last sent the boss.
   That zone is kept in memory only: after a restart, until the app sends it again, the
   time is given in UTC.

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
| Its boss stopped it, or its boss was reset | Nothing |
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
- **Deleting a boss** deletes its workers, each as a gem is deleted. Deleting a worker
  that is working stops its task.
- **A restart.** A task runs in the backend's memory, so a restart loses it. At startup
  ([`main.py`](../app/main.py)), after the events waiting, each worker whose last turn
  was opened by its boss and never closed has the boss told `worker.failed` first, and
  the turn then closed as `failed` with the same words. One told and not closed (the
  backend stopped in between) is told no second time.

## What the app is told

The link sends `worker.changed` `{gem, worker}` to every socket when one of a gem's
workers is made, starts a task, ends one, is compacted, reset, saved or deleted. The app
then reads `GET /v1/gems/{gem}/workers` again.

## Not in this version

- `context: "compact"`, and compacting a worker by itself past 150,000 tokens: the next
  step, at the seam in `_work`. A worker is compacted only when the user asks, as a gem
  is.
- The `workers()` and `worker_activity()` tools.
- `context_tokens` in the workers route: null.
- A worker's answer that is stored when the backend stops before its boss's `event.came`
  is written is not told: its turn is closed, so a restart does not count it lost.
