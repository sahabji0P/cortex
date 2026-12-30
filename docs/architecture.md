# Architecture

How the backend is built: its layers, the loop every reply runs, the one conversation a
gem has, and what it remembers. For what the app sends and receives, see
[the contract](chat-contract.md). For a call in full detail, see
[the voice spec](voice-spec.md).

## Layers

Imports only go one way:

```text
config ← core ← adapters ← entities ← routers ← main
```

- **`config`** reads the settings from the environment.
- **`core`** holds what every layer may use.
- **`adapters`** are one file per outside service, and the only place an SDK is called.
  Every call to the outside is async.
- **`entities`** hold the logic. They reach the outside only through adapters.
- **`routers`** are the HTTP and WebSocket endpoints, one folder each, with a
  `controller.py` (the routes), `models.py` (what goes in and out) and `service.py`.
- **`main`** builds the app, includes every router, and puts the MCP endpoint of
  [the gateway](gateway.md) at `/v1/gateway/mcp`, which is no router's.

## Where the code is

### Core

| File | What it holds |
| --- | --- |
| `errors.py` | the errors a route answers with: not found, conflict, invalid, and an outside service that failed |
| `times.py` | how a time is kept and sent: in UTC, and given its zone back when read from the database |
| `webhooks.py` | Standard Webhooks: a `whsec_` secret written and read, and a post's signature checked |

### Adapters

| File | Service |
| --- | --- |
| `openai_adp.py` | OpenAI, with the API key or through the proxy |
| `anthropic_adp.py` | Anthropic's Claude API |
| `subq_adp.py` | SubQ, through its OpenAI-compatible Chat Completions API |
| `vercel_adp.py` | Vercel's AI Gateway, through its OpenAI-compatible Chat Completions API |
| `cartesia_stt_adp.py` | Cartesia speech-to-text, which also detects turns, and the base both Cartesia adapters build their client from |
| `cartesia_tts_adp.py` | Cartesia text-to-speech, with each word's timing |
| `parallel_adp.py` | Parallel web search |
| `mcp_adp.py` | MCP tool servers, over Streamable HTTP, with their sign-in, their icons and their events |
| `mcp_gateway_adp.py` | this backend as an MCP server, over Streamable HTTP, for agents outside it ([the gateway](gateway.md)) |
| `cliproxy_adp.py` | CLIProxyAPI's management API: the proxy's ChatGPT logins |
| `docdb_adp.py` | MongoDB |

### Entities

| File | What it holds |
| --- | --- |
| `loop.py` | the loop that makes one reply, on any surface, and the hooks a record of it uses |
| `model_recovery.py` | the ordered model attempts for a reply round or structured compaction |
| `voice_ent.py` | a call's conversation: the cascade, interruption, and when a late result is told |
| `voice_speech.py` | speaking a reply, working out how much of it was heard, and timing the words the app shows |
| `written_ent.py` | a conversation in writing: one message in, its reply streamed out |
| `call_ent.py` | opening a call, and storing what it adds |
| `chat_ent.py` | written chat with the gems, made from what is stored, and a worker's task as a turn of its conversation |
| `conversation_ent.py` | what is kept in memory of each gem's one conversation: its writer and its background calls; loading and adding to what is stored |
| `conversation_store.py` | each gem's log in the database (`GemLog`) |
| `history.py` | the rules for what joins a history and when: the user's words, the lines where the mode changes, what is kept beside an item |
| `late_results.py` | tool calls that outlive their reply, held until their results are told: one copy for a call and for chat |
| `pending_events.py` | events that came in for a gem's watches, held until they are told: one copy for a call and for chat |
| `events_ent.py` | where every watch hands its events (the `EventSink`), a worker its answers, and a connection its sign-ins, and waking gems with events waiting after a restart |
| `cold_start.py` | when a conversation starts cold, and the items as they are sent from then on, with old long tool results expired |
| `compaction.py` | what there is to compact, the summary request's instructions, ask and schema, how the summary is written from what the model wrote, the items as they are sent with a compaction in force (its summary, then what came after it), the estimated size of a request, and what keeping and compacting would cost |
| `compaction_ent.py` | compacting a gem's conversation when the user asks (a worker's also before a task), and where its context stands |
| `gem_log.py` | everything that happens with a gem, numbered and written down as it happens |
| `model.py` | every provider's model behind one interface, and the list of models |
| `prices.py` | what a model request cost, from its tokens, and what a web search cost, from its searches (and for OpenAI's own, its tokens) |
| `providers_ent.py` | how OpenAI is reached (the API key or the proxy), and the proxy's account |
| `instructions.py` | what the model is told, in layers |
| `tools.py` | the tools a model may call, each a small object, and which a gem is offered |
| `connection_ent.py` | the tool servers, which gem and which agent may use which, and signing in to them |
| `agent_ent.py` | the agents of [the gateway](gateway.md): each one's name, its token's hash and its latest request |
| `gateway_ent.py` | what the gateway answers a request with: knowing the agent by its token, noting its latest request, and asking `connection_ent.py` for its tools and its calls |
| `gem_event.py` | what wakes a gem: an event, and the shapes that cross between a watch's source and the gem |
| `watch_ent.py` | a gem's watches: kept, run (MCP events, webhooks, timers), the fuse, and the gem's tools for them ([Watches](watches.md)) |
| `mcp_events_ent.py` | the kinds of event a gem's connections serve, and running a watch on one |
| `worker_ent.py` | a gem's workers: its tools for them, which tasks are sent and refused, stopping or retiring a worker, telling the gem each answer, and tasks lost to a restart ([Workers](workers.md)) |
| `gem_ent.py` | a gem's config and its versions, a worker's among them |
| `darbar_ent.py` | the Darbar text every gem is told first |

### Routers

`link` (the standing socket, which carries chat, calls and the log), `gems`, `watches` (a
gem's watches), `hooks` (where a watch's webhook is posted, the one route meant to be
reached from outside), `darbar`, `connections`, `gateway` (the agents of
[the gateway](gateway.md)), `providers` and `voice` (the model list).

## The loop, and the surface a reply is delivered on

Making a reply is the same whether the gem was called or written to. The loop in
[`loop.py`](../app/entities/loop.py) runs one: a model round, then the tool calls it
made, then their results back to the model in the next round, until a round only says
something. There is no limit on the number of rounds. Every gem runs this one loop. What
differs is its config and the surface its reply is delivered on.

A surface takes the reply's text and can say how much of it got through by a given
moment.

- **Speech**, in a call: what got through is what was heard. The model's text goes to
  text-to-speech as it streams, and the audio to the app as it is made.
- **Writing** ([`written_ent.py`](../app/entities/written_ent.py)): what got through is
  what the reader was handed. One message in, its reply streamed out as text, one reply
  at a time; or a reply with no new message, written from the history as it stands.

The history holds what was delivered, by the rules below, on any surface.

The loop takes the next round's history once, then passes it to the shared
[model fallback](models.md#fallback-models) path. Compaction uses the same path with
its JSON schema. Tools run only after an attempt completes.


## One conversation

A gem has one conversation, whether the user calls it or writes to it. A call starts
from the gem's conversation as it is stored, as a written reply does, and a written
reply after a call is made from everything the call added. The only difference is the
speech around the same loop.

**The database is the truth, not the connection.** Every reply is made from what is
stored: the gem's config and the Darbar text as they are now (a call reads them once,
when it opens), and its conversation so far. Little is kept in memory between replies:
the reply in progress, and the tool calls still running. So a changed gem applies from
the next message, two windows on one gem cannot drift apart, and a dropped connection
loses nothing: a socket that closes cuts its replies, and they are stored as cut.

- **Everything is stored the moment it is final.** A message is stored when its reply
  begins, whatever becomes of the reply. A call stores what it adds as it goes. A reply
  that can still be cut is never stored. Everything is stored before a reply's last
  frame, or a call's. If it cannot be, the reply ends in `chat.error` and the call in
  `call.failed`, and what could not be stored is dropped, never stored later.
- **One writer at a time.** A call holds the gem from when speech is connected until
  what it added is stored. Meanwhile a message to the gem gets `chat.error` ("the gem is
  in a call"), and another `call.start` for it gets `call.refused` with the same words.
  A `call.start` while a reply is being written cuts that reply, and the call opens once
  it is stored.
- **A new message cuts the reply still being written** to that gem, like speaking over
  someone in a call. This holds across every socket of the process: one reply at a time
  for each gem.
- **One set of background calls.** A tool call left running by a written reply whose
  result comes in during a call is told in the call. One still running when a call ends
  carries on, and its result is told in writing, to the socket of the latest message,
  or only stored if there is none.
- **Events.** An event a watch of the gem's caught, or a sign-in told to it, never cuts a reply. It waits for the
  gem's next turn and goes in ahead of what the user says; events that come while a
  turn runs all go into the next one. A gem that is quiet is woken by it: in a call, at
  the next moment nobody speaks and nothing plays; in writing, by a reply nobody asked
  for, sent to every socket that is open, or to nobody, and stored either way.
  Events still waiting when a call ends are told in writing. Each is written down in the
  log as it comes, so one that came before a restart is told after it
  ([`events_ent.py`](../app/entities/events_ent.py)). A reset drops them.
- **Calls lost to a restart.** Background calls run in the process's memory, so a
  restart loses them. Before the next reply, written or in a call, each one lost is
  closed with a stub call and a result saying it was lost and will not arrive.
- **The whole conversation is sent every time, until it is compacted.** The context
  grows with every message, and quickly when tools are used. A message is at most 20,000
  characters, so one stray paste cannot ride along in every request after it. Two
  things are sent other than as stored: after a cold start (rule 3 below), old long tool
  results are sent expired; and once the conversation is compacted, everything before
  the compaction is sent as its summary (rule 4 below).
- **A compaction takes the gem as a reply does.** It is made only when the user asks,
  or for a worker before a task (see [Workers](workers.md#compacting-a-worker)). It
  waits for a reply being written, is refused in a call, and a message or a call that
  comes meanwhile waits for it. Nothing cuts it
  ([`compaction_ent.py`](../app/entities/compaction_ent.py)).
- **The user can reset the gem.** It then starts again, knowing nothing from before.
  A reset takes the gem as a reply does: one being written is cut first, a message sent
  meanwhile waits and is answered after the reset, and a call refuses it. Background
  calls are stopped, and events still waiting are dropped. Nothing is deleted: the log gets a `gem.reset` entry, and the
  conversation is what the gem remembers after the latest one (see
  [the contract](chat-contract.md#post-v1gemsgem_idreset)).
- **Deleting a gem** keeps it, marked `deleted_at`, with its conversation and its log,
  and its workers the same way. Nothing runs it any more: only the routes that read a
  gem see it ([`gem_ent.py`](../app/entities/gem_ent.py)). A reply or a call under way
  runs to its end and is stored, and a background result of a deleted gem is dropped.
- **Workers.** A worker is a gem with a boss, and has one conversation as a gem does.
  Its boss's task is a turn of it, run as a reply an event wakes is, and its answer
  reaches the boss as an event ([Workers](workers.md)).

The writer and the background calls of each gem are kept in
[`conversation_ent.py`](../app/entities/conversation_ent.py). A call is opened in
[`call_ent.py`](../app/entities/call_ent.py), and written chat is
[`chat_ent.py`](../app/entities/chat_ent.py).

## What a gem remembers

The history is what the model is sent on every request: the gem's stored conversation.
Nothing is stored at the provider. It follows four rules, the same in a call and in
writing.

1. **It holds what was delivered, not what was generated.** A reply joins the history
   once it has been heard (or read) in full or cut off. A cut reply is stored as the
   words that got through, ending in "…", and the rest is never sent back. Nothing is
   added about the unheard part: the "…" and the instructions say it. A reply cut
   before any of it got through leaves no reply. In a call, how much was heard is worked
   out on the server from the speech service's word timings and a copy of the app's
   playback schedule (see [the spec](voice-spec.md#output-path-and-interruption)).
2. **Every tool call keeps a valid result.** An interruption does not stop a tool call.
   Its call gets a placeholder result and carries on in the background. When the real
   result comes in, it is added as a stub call written by the server, naming the
   original, followed by the result, and the gem tells the user in a reply of its own.
   If the user's turn ends while a result is waiting, the result goes in ahead of their
   words and one reply does both. The model can stop a running call with
   `cancel_tool_call`. The same code does this for a call and for chat
   ([`late_results.py`](../app/entities/late_results.py)); the spec has
   [every case](voice-spec.md#tool-calls-under-interruption).
3. **Nothing the model has been sent is changed afterwards.** Everything joins the
   history the moment it is final, before the request that carries it, so each request
   starts with the whole of the one before it, except the reasoning replayed within a
   reply: it lives for that reply only and is pruned when the next starts, which changes
   what is sent next, never what was sent (see [Reasoning](models.md#reasoning)). The
   instructions and the tool list stay the same, so a prompt cache stays valid. One
   consequence: what the model said before a tool call is kept whole once it is sent
   back with the result, even if the user cut it off part-way. **One exception: a cold
   start.** Once the provider's cache has
   gone ([when](chat-contract.md#a-cold-start)), everything is sent at full price
   anyway. So then, and
   only then, long tool results that were sent before are sent expired: a fixed line in
   place of their output. Some results are never expired
   ([which](chat-contract.md#a-cold-start)). What is stored never changes, and from
   that request on each request again starts with the whole of the one before, except
   the reasoning of its reply. It is checked for each reply in writing and once when a
   call starts, and written down as
   `cache.cold` ([`cold_start.py`](../app/entities/cold_start.py), and
   [the contract](chat-contract.md#a-cold-start)).
4. **When the user asks, everything is sent summed up.** A worker is also summed up when
   its gem asks, or past its line (see [Workers](workers.md#compacting-a-worker)). A
   compaction has the gem's own model write a summary of the whole conversation, in one
   plain call of its own: our instructions, the items its next reply would be sent (with
   no check for a cold start: it reads no cache), a line of ours that marks where the
   conversation ends and asks nothing, no tool use, no cache, and JSON held to a schema.
   The backend writes the summary from that JSON, and adds the identifiers and the
   user's own words, copied exactly. From then on every request is sent that summary, as
   one line of ours, then only what was remembered after the compaction's request,
   whole. The first request after it starts cold (rule 3). The summary, and in the
   compaction's own request our instructions and the line that closes the conversation,
   are the only things sent from the log that are not something the gem remembers; a
   model's own reasoning goes back to it within the reply, and is never remembered (see
   [Reasoning](models.md#reasoning)). What is stored
   never changes, and each request again starts with the whole of the one before, except
   the reasoning (rule 3). A compaction is no turn: it is written down from
   `compaction.started` to
   `compaction.ended`, and its summary as
   `context.compacted`
   ([`compaction.py`](../app/entities/compaction.py), and
   [the contract](chat-contract.md#a-compaction)).

**What the user says is stored as it was said, as a message of its own.** Words said, or
a message sent, before a reply to the one before has got through are one more user
message after it, and the next reply answers both. The rule is one, for a call and for
writing, in [`history.py`](../app/entities/history.py).

**A boss gets its worker roster in a history note.** It joins just before the first
request of a turn that needs it. See [Workers](workers.md#the-model-of-a-worker).

**An event is told as outside data.** The gem is told it as a user message in an event
tag, which says what the watch caught, which worker answered, or which connection the
user signed in to, and that it is not the user's words. It is never
a made-up tool call, and it is stored as its own kind, not as something the user said
([the contract](chat-contract.md#an-event)).

**Stored items say what they are.** Every item says its mode (`call` or `chat`) and who
wrote it (`source`): the user, a worker's boss, the gem, a tool, an event, or one of our
own lines and stubs. A
placeholder, and the answer of a `cancel_tool_call` that stopped a call, carry a `mark`
that says so, and are found by it, never by their wording. A stub says which call it
delivers (`delivers`). The fields are in
[the contract](chat-contract.md#what-the-gem-remembers).

## The log

Everything that happens with a gem is written down in one list, in order: what it
remembers, and every turn, request, tool call and change in between. What the gem
remembers is those entries. The log is the base for anything that looks at what a gem
did, and has a page of its own: [Observability](observability.md).
