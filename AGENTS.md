# Notes for agents working on Cortex

Read `README.md` first: what Cortex is, how to run it, and where each document is. Then
`docs/architecture.md`, for how the code is layered, the loop, the one conversation a gem
has, and the rules for what it remembers, and `docs/observability.md` for its log.

## This backend has a front end

The desktop app for this backend lives in its own repository:

- Code: `../cortex-desktop` on this machine, <https://github.com/sahabji0P/cortex-desktop>
- What it is: a native macOS app written in Rust with GPUI. It shows a set of "gems"
  (the user's name for their assistants), and holds calls and written chats with them.

The app talks to this backend in these places. Each is mirrored by hand in the app, so
a change here needs a matching change there:

| Here | In the app | What it carries |
| --- | --- | --- |
| The standing socket `/v1/link` (`app/routers/link`; its frames in `docs/chat-contract.md`) | `src/link.rs`, `src/chat.rs`, `src/voice.rs`, `src/audio.rs` | Written chat, and calls: `call.start` and its settings, the call's audio and how it is played, `call.playback`, and the frames a call ends with |
| `VoiceEvent` in `app/entities/voice_ent.py` | `src/protocol.rs` | A call's events, sent on the link with `call.` put before their type |
| `/v1/gems` (`app/routers/gems`, `GemConfig` in `app/entities/gem_ent.py`) | `src/gem_routes.rs` | The gems and their configs, and the deleted gems (`GET /v1/gems/deleted`, `deleted_at`), which are kept with their logs |
| `GET /v1/gems/{id}/chat`, `POST /v1/gems/{id}/reset` | `src/chat.rs` | A gem's conversation so far, a call's turns and the events it was told included, and resetting the gem so it starts again |
| `POST /v1/gems/{id}/compact`, `GET /v1/gems/{id}/context` (`app/entities/compaction_ent.py`), and the frame `context.changed` on the link | Its "Compact" pill (the app's pull request follows this one) | Compacting a gem's conversation, only when the user asks (a worker's also when its gem asks, or past 150,000 estimated tokens, and the log says who asked), and where its context stands: its estimated size, when its cache expires, when to offer a compaction, and what keeping the conversation and compacting it would cost |
| `GET /v1/gems/{id}/log`, `GET /v1/gems/{id}/log/{seq}`, `GET /v1/gems/{id}/log/{seq}/sent`, and the frames `log.watch`, `log.unwatch` and `log.entry` on the link (the entries are written down in `app/entities/gem_log.py`) | `src/trajectory.rs`, `src/log_store.rs`, and Home's figures in `src/ui/stats.rs` | A gem's log: every turn, every request to the model with its tokens and cost, every tool call, each try of a web search with the service that ran it (so every fallback) and its cost, every change of model, instructions or tools, and what the gem remembers, as entries of one shape in the order they happened |
| `GET /v1/gems/{id}/workers` (`app/routers/gems`, `WorkerEntityClass` in `app/entities/worker_ent.py`), `GemConfig.boss`, and the frames `chat.task` and `worker.changed` on the link | The app's pull request for workers follows this one | A gem's workers: each one's state, latest task and when, its turns, and the estimated size of its context; a worker's task as it streams, under the worker's id, with its gem as `boss`; and a frame when one of a gem's workers is made, starts or ends a task, is compacted, reset, saved or deleted. A worker's id works with every route of a gem. `/v1/gems` lists gems only |
| `GET /v1/gems/{id}/workers/retired` | Desktop follow-up | Workers retired independently, as gem configs, including after their boss is deleted |
| `/v1/darbar` | `src/darbar.rs` | The Darbar text every gem is told first |
| `/v1/connections` (`app/routers/connections`, `Connection` in `app/entities/connection_ent.py`), and the frame `connection.changed` on the link | `src/connections.rs`, `src/ui/connections_view.rs` | The tool servers gems can use, their tools, which gem may use which, which agents may use which and in which directories (`agents`, `directories`), whether a gem finds its tools by searching (`deferred`), the kinds of event each server serves (`events`), each server's own icons and website, and each one's sign-in: its state and when its pass runs out, a route that gives the address to open in the browser, and a frame when a sign-in changes |
| `/v1/gateway/agents` (`app/routers/gateway`, `Agent` in `app/entities/agent_ent.py`), and the address `/v1/gateway/mcp` the user gives a coding agent (`docs/chat-contract.md`, "The gateway") | The app's pull request follows this one | The coding agents outside Cortex that may use the connections: each one's name and its latest request, adding, renaming and removing one, and its token, which comes only when it is made |
| `/v1/providers/openai` | `src/providers.rs` | How OpenAI is reached, with the API key or through a proxy on a ChatGPT login: the way in use, which ways are set up, and the user's switch. Also the proxy's ChatGPT accounts (email, plan, whether usable), and a sign-in that replaces them: a route that gives the address to open in the browser, and one the app asks until it says `ok` or `error` |
| `GET /v1/providers/fallbacks`, `PUT /v1/providers/fallbacks` | Desktop provider settings | The ordered fallback model list. OpenAI fallbacks use CLIProxy, and each model attempt uses the same conversation items |
| `GET /v1/voice/models` | `src/models.rs` | The models a call can be held with |
| `GET /v1/gems/{id}/watches`, `DELETE /v1/gems/{id}/watches/{watch_id}`, `GET /v1/gems/{id}/watches/{watch_id}/hook` (`app/routers/watches`, `Watch` in `app/entities/watch_ent.py`), and the frame `watch.changed` on the link | `src/watches.rs`, `src/ui/watches_view.rs` | A gem's watches: what each is for, its source, how its events reach the backend (`delivery`), its state and why, how many events it brought (only those kept), and for a plain webhook how many posts it refused for their signature (`refused`, `last_refused_at`) and whether it takes only signed posts now (`signed`). The user can remove one. A plain webhook's address and secret (not the same: the address ends in a token) come only from the `hook` route, when the user asks to see them: never in the list or a frame |

What that means in practice:

- **Adding or renaming a frame, a field of a frame, a route, or a field of a gem or a
  model** is a change to the contract. Say so in the pull request, and link the app's
  pull request that follows it.
- **`docs/chat-contract.md` is the reference for a client.** It holds every frame of the
  standing socket, and the rules a client plays a call's audio by: mic frames of about
  100 ms at 16 kHz, speech at 24 kHz played back to back, everything queued dropped on
  `call.interrupt`, and the sound device's delay reported in `call.playback`. The backend
  keeps its own copy of the app's playback schedule and judges interruptions by it, so
  if those rules change, `src/audio.rs` must too.
- **A gem's config lives here.** The app shows and saves all of it: name, description,
  picture, instructions, model, thinking level, whether it speaks first, and its tools.
  Its voice and speed are kept but no call uses them yet, so the app shows them as "coming soon".
  A gem made with blank instructions is given the default ones (how to talk in a call
  and how to write), and the app shows what comes back. No two gems have one name,
  whatever its case: making or renaming a gem with another's name is a 409, which the
  app shows.
- **A gem's `tools` are the built-in ones only.** A connection's tools are not named
  on the gem. Who may use them is said on the connection: the gems it is open to, and
  for one tool a narrower list. A new connection is open to no gem. The app's connections page is the only place
  this is changed.
  A header's value is never sent to the app, only its name.
- **A connection can sign in through the browser.** Added with only an address, to a
  server that asks for a sign-in, it is kept with no tools and `sign_in.state`
  `"sign_in_needed"`. A server that asks only when a tool is called (Gmail's) is kept
  with its tools and becomes so at the first call it refuses. The gem whose call was
  refused is given a link that never runs out (`GET /v1/connections/{id}/sign-in/start`),
  writes it in the chat, and is woken by an event when the user has signed in.
  The app asks `POST /v1/connections/{id}/sign-in` for an address,
  opens it in the browser, and the browser comes back to this backend, not to the app
  (on localhost: the backend runs on the user's Mac). The link then says
  `connection.changed` with the connection's `id`, and the app reads it again. The same
  frame comes when a pass is refused and cannot be renewed. When a pass is expired or
  close to it, the app shows a badge only: when `sign_in.state` is `"sign_in_needed"`, or
  when `sign_in.expires_at` (null when unknown) is near and `sign_in.renews` is false. A
  pass that renews by itself gets no badge for its time. The pass never reaches the app.
- **A coding agent outside Cortex can use the connections, through the gateway.** An
  agent is a program the user adds in the app: a name and a token, shown once and never
  again. It is never a gem. Who may use a connection through the gateway is said on the
  connection, apart from its gems: `agents`, and `directories` to narrow it to where the
  program is working. A new connection is open to no agent. A call through the gateway is
  in no gem's log. `docs/gateway.md` says how it works.
- **What a gem is told is two parts, the same in a call and in writing.** The Darbar
  text, which by default says how things are here (calls, writing, a cut reply, a late
  tool result), and the gem's own instructions. Both are the user's to change.
  Nothing in them changes by itself: the date and the time are a line of ours in the
  conversation, in the time zone the app sends on `chat.send` and `call.start`.
- **A call is always with a gem.** `call.start` names the gem, and may say who speaks
  first. The gem's config says which model answers: a call cannot choose another primary model.
- **An event wakes a gem.** A watch's event is handed to the sink
  (`app/entities/events_ent.py`), written down as `event.came`, and told to the gem at
  its next turn as a user message in an event tag (`event.received`): never as the
  user's words, and never as a tool call. It never cuts a reply. A quiet gem is woken by
  it, in a call or in writing, and its reply is stored even with no app connected. The
  app is sent `chat.event` before such a reply, and shows an event in the history as
  role `event`. A watch that starts failing, is paused or works again is told to its gem
  the same way, once, as an event named `watch.failing`, `watch.paused` or
  `watch.recovered`, and one the user removes in the app as `watch.ended`. A sign-in is
  told the same way, as `connection.signed_in`, though no watch caught it: only to the
  gems whose calls the connection refused for it.
- **A gem has one conversation, called or written to.** A call starts from what is
  stored and stores what it adds as it goes; the history route shows them as `user`
  and `gem` messages. One writer at a time: while a call holds a gem, a `chat.send` to it
  gets `chat.error` and another `call.start` gets `call.refused`, both with "the gem is in
  a call", and a `call.start` cuts a reply being written to it. A call whose turns cannot
  be stored ends in `call.failed`. Everything is stored the moment it is final: a
  message when it is sent, whatever becomes of its reply, so one whose reply never got
  through is a user message of its own, and the next one follows it.
- **A gem has a log, and it is the base for anything that looks at what a gem did.**
  Six kinds of entry are what the gem remembers, and its conversation is those entries
  since the latest `gem.reset`: `docs/chat-contract.md` says every kind and its fields.
  A new thing a gem does (a new step of the loop, a new paid service) is a new kind of
  entry there, written through `gem_log.py`, and never a store of its own. Adding a
  kind, or a field of one, is a change to the contract. Keep to what the log promises
  (`docs/observability.md`): writing what happened never fails a reply, what must be
  stored is, and nothing in the log but what the gem remembers is sent to a model,
  except the text of ours that `docs/architecture.md` (rule 4) names.
- **Cost comes from the log.** No provider reports a cost, so the backend works it out
  from the tokens, and for a web search from the searches too, and its own price table
  (`app/entities/prices.py`), which is kept by hand. A cost is null when it is not known,
  never zero. A request through the proxy is costed as one with the API key. The app's figures are sums of
  what it has read of each gem's log, a deleted gem's too: the backend keeps no totals yet. The two costs a
  gem's context gives (keeping its conversation, or compacting it) are estimates of what
  is to come, from the same table, and null in the same way.
- **A deleted gem is kept.** `DELETE /v1/gems/{id}` stops it for good and sets its
  `deleted_at`, and its workers' the same way. Its config and its log stay, and only the
  routes that read a gem see it: everything that changes or runs it answers as for a gem
  that is not there, and its name is free. `docs/chat-contract.md` ("A deleted gem")
  says which is which. Nothing brings one back yet.
- **A gem can have workers.** A worker is a gem config with `boss` set, made by its gem's
  `send_worker`, never by the app. It never talks to the user: no calls, no watches, no
  workers, and a `chat.send` to it is refused. Its task streams like a reply an event
  wakes, and its answer comes back to its gem as an event (`worker.done`,
  `worker.failed`). It is compacted when its gem asks, or by itself past 150,000
  estimated tokens: a gem only ever when the user asks. A boss can retire an idle worker
  with `retire_worker`. `docs/workers.md` says how it runs.
- **The app expects more than this backend sends.** It has a library of files per gem,
  marked "coming soon" or showing sample data in the app. When it is built here, tell
  the app.

## Where the project is going

`docs/darbar-notes.md` holds the plan in short lines: the project's own words (gem,
Darbar, Bhandar and the rest), what is decided, what comes next, what is deferred, and
what is still to be tried out. Read it before designing anything new, and use its words.
When something new comes up or is put off, add one line there. Keep it to simple lines,
no long paragraphs.

`docs/voice-spec.md` says in plain words what a call does and what the model is sent:
the pipeline, interruption, tool calls, the instructions in full, what was measured live,
and the known gaps. `docs/voice-context.excalidraw` is the same thing as a picture. When
how a call behaves changes, change both.

## Which document owns what

Each fact has one home. Write it there, and link to it from anywhere else: never copy it.

| Document | Owns |
| --- | --- |
| `README.md` | What Cortex is, how to run it, the settings, the routes in one line each, and the index of the docs. Kept short: no behaviour in detail |
| `docs/architecture.md` | The layers and what each file holds, the loop, one conversation, and what a gem remembers |
| `docs/observability.md` | A gem's log: what it records and answers, what it promises, how to read it, what it does not show yet. Its kinds and fields are the contract's |
| `docs/gems.md` | A gem's config and its versions, the instructions and how they are put together, the Darbar text, the gem routes, and backing up and moving gems |
| `docs/models.md` | The models, how the providers differ, the ChatGPT proxy, and cost |
| `docs/connections.md` | How the backend keeps, checks and runs connections, and signs in to them |
| `docs/gateway.md` | The MCP gateway for coding agents outside Cortex: an agent and its token, how a request is checked and answered, how each program is set up and what was proven, and its security |
| `docs/workers.md` | What a worker is, its gem's tools for it, how a task runs, is compacted, is stopped and is told back, and what a reset, a delete and a restart do |
| `docs/watches.md` | What a watch is, its three sources and how each runs, the webhook's address and secret, the fuse, and exposing only `/v1/hooks/` through a tunnel |
| `docs/chat-contract.md` | Every route, frame and field the app relies on. The app's code cites it by name, and its sections "Connections" and "A gem's log" by heading: keep those names |
| `docs/voice-spec.md` | A call in full, the texts the model is told, live measurements, known gaps |
| `docs/darbar-notes.md` | The plan, in short lines. The app's repo links to it by name |

When code changes what a document says, change the document in the same piece of work.
When something is removed, remove what the docs say about it, and every link to it.
Say what is, not what used to be: the history is in git. Keep what a client or stored
data can still meet, such as the `link.ready` versions, a gem config's versions, or an
old log entry's shape.

## Commits

Never commit a piece of work as one commit, and not as "the code" plus "the docs" either.
Split it into small commits, one for each step a reader would follow:

- Go from the bottom up, in the order of the layers: a setting, an adapter, an entity,
  the routes, the link's frames, then the tests, then the docs.
- A test goes with the code it tests. A test file that needs every layer at once is a
  commit of its own, after the last layer.
- The docs are split by what they are: the contract and this file, the README and the
  topic documents (architecture, observability, gems, models, connections, watches,
  workers, gateway) and the spec, the notes.
- Each commit passes `uv run pytest` and `uv run ruff check app tests` by itself. Check
  that at each commit, not only at the last one.
- A commit that changes the contract says "Contract change:" in its message, and what.
- Read the whole diff before the first commit and plan the groups. If the work is already
  in one commit and not pushed, undo it and commit it again in groups.
