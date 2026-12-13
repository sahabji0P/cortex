# Observability: a gem's log

Every gem has a log: everything that happens with it, written down in one list, in the
order it happens. Every message and every turn, every request to the model with what it
was sent, its tokens, its cost and how long it took, every tool call from start to end,
and every change of model, instructions, tools or thinking level. Nothing is sampled, and nothing is
summed up and lost.

The app draws it as the gem's **trajectory**, a channel beside its chat, and adds it up
for Home's figures. This page says what the log holds, what it promises, and how to read
it. Every kind of entry and its fields are in
[the contract](chat-contract.md#a-gems-log).

## What it answers

- **What exactly was this request sent?** Every item, the instructions layer by layer,
  and every tool as the model was told of it: `GET /v1/gems/{id}/log/{seq}/sent`.
- **What did it cost?** The tokens each request was charged for (read in full, read from
  a cache, written to a cache, output, and thinking), and their cost in US dollars.
- **Where did the time go?** When each request was sent, when its first token came, when
  it ended, and how long each tool ran.
- **What did the model say, and what did the user get?** A request's end holds all the
  model produced. The turn's `gem.said` holds what was delivered: what the user heard in
  a call, or was sent in writing. They differ when a reply was cut.
- **What did the model reason?** A request's end holds its reasoning as readable text
  (`reasoning`), or null when the provider gave none that can be read. Its tokens are in
  `usage.thinking`, null on Anthropic, which folds thinking into output and reports no
  separate count.
- **How did a reply end?** `finished`, `cut` or `failed`, with the error.
- **What became of a tool call?** Started, then done; or sent to the background when its
  reply was cut, then done, then delivered to the gem, cancelled, or lost to a restart.
  The turn a delivered result opens names the call in `cause`.
- **Who ran a web search?** Each try is a `search.ran`, written as it ends: the service
  (`openai`, OpenAI's own built-in search, or `parallel`), the model that ran OpenAI's,
  how it went and why it failed, how long it took, and how many sources it gave. A
  fallback is two: the failed `openai` try, then the `parallel` one.
- **What did a web search cost?** Each `search.ran` that is done says what it was
  charged for: how many searches (`calls`), OpenAI's tokens (`usage`), and their cost,
  with `via`, the way OpenAI's request went. A try that failed or was stopped has no
  cost: it may have been charged or not. A search's cost is the sum of its tries', and
  no request's includes it.
- **What woke the gem?** An event a watch caught, or a sign-in to a connection that
  refused one of the gem's calls, is written down as it comes in
  (`event.came`), with all that is known of it, and again when the gem is told it
  (`event.received`, which names the first by its `seq`). The turn it woke opens `by`
  `event`, and names it by that `seq` in `cause`. One written down and never told is
  still waiting.
- **Who caused what, across a gem and its workers?** See below.
- **When was the conversation summed up, and what did that cost?** A compaction is no
  turn: it runs from `compaction.started`, whose `seq` is its id, to `compaction.ended`
  (`done`, `failed` or `cut`), and every entry between that is its own names it
  (`compaction`). Those are its request, with its tokens and cost, then
  `context.compacted` with the summary, its line (`through`, the `seq` of its own
  `request.sent`). Both `compaction.started` and `context.compacted` say who asked
  (`by`): the `user`, a worker's `boss`, or `auto` for a worker past its line (see
  [Workers](workers.md#compacting-a-worker)). It takes no turn number. An older log
  may hold one as a turn opened `by` `compaction`, and is still read. The request's `request.done` `text` is
  the JSON the model wrote; the summary is what the backend wrote from it. Its `/sent`
  shows our instructions, not the gem's. The next request starts cold for it (its
  reasons are in [the contract](chat-contract.md#a-cold-start)).
- **How big is the gem's next request?** The size the app is shown
  ([`/context`](chat-contract.md#get-v1gemsgem_idcontext)) is read from the log: what the
  latest `request.done` was billed, and what was remembered after its `request.sent`.
  When that request says nothing of the next one, it is estimated from the text instead.
- **What changed, and when?** A new model, an edited instruction, a connection whose
  tools changed, a switch from the API key to the ChatGPT proxy: each is written down
  before the first request it applies to.

## Who caused what

A gem's task for one of its workers is written down in both logs, each naming the
other, so it can be followed from the gem's call to the reply its answer woke:

1. the gem's `tool.called` `send_worker`, with its `call_id`;
2. the gem's `worker.sent`, naming the worker, that `call_id`, and the worker's turn
   (`worker_turn`);
3. the worker's `turn.opened` `by` `boss`, whose `cause` names the gem, that `call_id`,
   and the `seq` of the gem's `worker.sent` (`sent`);
4. the worker's requests and tool calls, each costed in its own log, and its
   `turn.closed`;
5. the gem's `event.came` from source `worker`, naming the worker and its turn
   (`worker`, `worker_turn`);
6. the gem's `turn.opened` `by` `event`, naming that event in `cause.events`, and the
   reply it woke.

A worker compacted before the task has its compaction in its own log, from
`compaction.started` (`by` `boss` or `auto`) to `compaction.ended`, before its
`turn.opened` and the gem's `worker.sent`. A
task its gem stopped ends at 4, as `cut`, and a lost one is closed as `failed` after a
restart. Every entry of a worker's log is the worker's own: a gem's figures that include
its workers' are added up from their logs.

## An example

A written message asks about the weather. The gem starts a search and is cut off by a
second message, which it answers while the search runs. When the search comes back, the
gem tells the user what it found, unasked. This is the log that run leaves, as the code
writes it (from the test suite's stand-in model and search):

```text
seq turn kind               of note
  0  -   settings.changed   model 6 Luna via api; 3 layers of instructions; 2 tools
  1  -   note.written       "It is Sunday, 22 November 2026, 4:47 pm UTC. ..."   (time-line)
  2  1   turn.opened        by user
  3  1   user.said          "weather?"
  4  1   request.sent       request 1, sent 2 items
  5  1   request.done       "Let me look." and web_search {"query": "Pune weather"}
  6  1   tool.started       call_1, web_search
  7  1   search.ran         call_1, attempt 1, openai (6 Luna): failed, with why
  8  1   tool.backgrounded  call_1: the reply was cut, the search carries on
  9  1   gem.said           "Let me look."
 10  1   tool.called        call_1
 11  1   tool.result        call_1: the placeholder, "Still running in the background ..."
 12  1   turn.closed        cut
 13  2   turn.opened        by user
 14  2   user.said          "and the time?"
 15  2   request.sent       request 2, sent 6 items, think true: a search is still running
 16  2   request.done       "Noon."
 17  2   gem.said           "Noon."
 18  2   turn.closed        finished
 19  1   search.ran         call_1, attempt 2, parallel: done, 1 source
 20  1   tool.done          call_1, done in the background, with its result
 21  -   tool.called        a stub that delivers call_1's result
 22  -   tool.result        the result
 23  3   turn.opened        by background_result, cause call_1
 24  3   request.sent       request 3, sent 9 items
 25  3   request.done       "It is sunny in Pune."
 26  3   gem.said           "It is sunny in Pune."
 27  3   turn.closed        finished
```

The search can be read from start to end by its `call_id`, though its entries are spread
over three turns, and each still names the turn that made it. It fell back: OpenAI's own
search failed (the stand-in has none), and Parallel's ran. A request on a real
model ends like this. The tokens here are made up; the cost is what
[`prices.py`](../app/entities/prices.py) works out for them on 6 Luna:

```json
{
  "seq": 25, "at": "2026-11-22T16:47:26.912Z", "kind": "request.done", "turn": 3,
  "request": 3, "attempt": 1, "outcome": "done",
  "text": "It is sunny in Pune.", "reasoning": null, "calls": [],
  "first_token_at": "2026-11-22T16:47:25.804Z",
  "usage": {"input": 412, "cache_read": 3072, "cache_write": 0, "output": 58, "thinking": 0},
  "cost_usd": 0.00010092, "priced": "2026-11-30", "error": null
}
```

## Two kinds of entry

Every entry has one shape: its number (`seq`), when it was written (`at`), its `kind`,
the `turn` it belongs to, and its own fields. Each thing is written once, as the kind of
entry it is, at the moment it is final.

| | Kinds | Sent to a model? |
| --- | --- | --- |
| **What the gem remembers** | `user.said`, `note.written`, `gem.said`, `tool.called`, `tool.result`, `event.received` | Yes. The gem's conversation is these entries since the latest reset, in order, and nothing else |
| **What happened** | `call.opened`, `call.closed`, `gem.reset`, `turn.opened`, `turn.closed`, `settings.changed`, `cache.cold`, `compaction.started`, `context.compacted`, `compaction.ended`, `request.sent`, `request.done`, `tool.started`, `tool.backgrounded`, `search.ran`, `tool.done`, `event.came`, `watch.added`, `watch.removed` | Never, but the `summary` of the `context.compacted` in force (the latest since the latest reset), which is sent in place of what it sums up |

So the log is not a copy kept beside the conversation: it *is* the conversation, with
everything else that happened written in between. A `gem.reset` is where the user reset
the gem: the conversation is what the gem remembers after the latest one, and
what came before stays in the log. A `cache.cold` is where the conversation started
cold: from there on, long tool results before its `before` are sent expired (see
[the contract](chat-contract.md#a-cold-start)). A `context.compacted` is where the
conversation was summed up: from there on, everything the gem remembered before its
`through` is sent as its `summary`, and only what came after it whole (see [the contract](chat-contract.md#a-compaction)). An `event.came` is an event that came in;
the gem knows of it only from the `event.received` that tells it, and an `event.came`
that none tells is waiting (see [the contract](chat-contract.md#an-event)).

## What it promises

- **Order is the truth.** Entries are numbered in one place for each gem, in the order
  things happened. Everything the gem remembers is added before the request that carries
  it, so the log's order is the order the model was sent things in. Order by `seq`,
  never by `at`.
- **A request holds a count, not a copy.** It was sent every remembered entry before it,
  since the latest reset, and `count` says how many, each as stored or, before the line
  of the latest `cache.cold`, expired; with a `context.compacted` before it, its summary
  in place of everything before its `through`; and for a compaction's own request, the
  line of ours that marks where the conversation ends last. `count` counts those too. That is how
  `/sent` rebuilds it, and how a lost entry shows: the numbers do not add up, and
  `exact` is false. A `cache.cold` is kept like what the gem remembers, since what was
  sent depends on it.
- **Reasoning is not remembered.** A request's `reasoning` is what the model reasoned,
  as readable text, and it stays there: it is not a remembered entry, `/sent` does not
  rebuild it, and it is not carried into the next turn.
- **A change comes before what it applies to.** What a reply or a call is made with (the
  model and the way to its provider, each layer of the instructions, every tool, the
  thinking level) is
  compared with what was last written down, and only the part that differs is written,
  in full. The way to the provider is compared again at each request, since it can
  change in the middle of a call. Comparing what is used, not when a setting is edited,
  also catches what nobody edited, such as a connection whose tools were read again.
- **Unknown is never zero.** A request cut while the model was still producing has no
  token count, and a model with no price has no cost. Both are null.
- **Writing it costs a reply nothing.** Each entry is told at once to any socket that
  watches the gem, and written to the database behind the reply's back. A write of what
  happened that fails is logged and dropped: it fails no reply. What the gem remembers is
  held and written again, in order, and a reply's last frame and a call's end wait until
  it is stored. If it cannot be, the reply or the call fails. So does a `cache.cold`, and
  a reply in writing waits for it to be stored before its first request. An `event.came`
  is written at once, on its own, like a `gem.reset`: the event counts as come in only
  once it is stored, and a reply that fails never takes it down with it. So is a
  `context.compacted`: a compaction counts only once it is stored, and fails otherwise.
- **It changes nothing.** With a log or without one, the model is sent the same: a test
  sends a scripted reply both ways and compares the requests.
- **Nothing takes it away.** A reset is an entry, and a deleted gem keeps its log whole,
  with what was under way when it was deleted written to its end. It is read as any
  gem's is (see [the contract](chat-contract.md#a-deleted-gem)), so what a deleted gem
  did and cost stays in Home's figures.

## Reading it

| Route or frame | Gives |
| --- | --- |
| `GET /v1/gems/{id}/log` | A page of entries, oldest first: the latest 200, or `limit` (up to 500) before a `seq`. With the settings in force before the page's first entry |
| `GET /v1/gems/{id}/log/{seq}` | One entry, in full |
| `GET /v1/gems/{id}/log/{seq}/sent` | Everything that request was sent |
| `log.watch` on `/v1/link` | Each entry of a gem (or of every gem) as it is written, in `log.entry` frames. `log.unwatch` stops it |

```bash
curl -s localhost:8000/v1/gems/$GEM/log | jq '.entries[] | {seq, kind, turn}'
curl -s localhost:8000/v1/gems/$GEM/log/24/sent | jq '.items | length'
```

Each [fallback attempt](models.md#fallback-models) has its own `request.sent` and
`request.done`, with the same request number and a higher attempt number. The model
and route in force at each attempt are read from `settings.changed`. The send entry's
`seq` selects that attempt in `/sent`, which rebuilds Cortex's conversation items and
settings before provider-specific formatting. A failed attempt with no usage report
has unknown cost.

## What it does not show yet

- **Retries inside a provider SDK.** Each Cortex attempt includes the SDK's own
  retries and wait time. The log records the attempt's final outcome.
- **Speech.** Speech-to-text and text-to-speech have their own times and their own cost,
  and are not written down yet.
- **The tokens of a reply cut while the model was still producing.**
- **Thinking a provider does not hand over in readable form**: a redacted or encrypted
  block shows its tokens, not its text; and whatever the ChatGPT proxy does on its own
  side.
- **Totals.** The backend keeps none yet: the app adds up what it has read.

These are in the [notes](darbar-notes.md) as what comes next.

## Adding to it

The log is the base for anything that looks at what a gem did. A new thing a gem does (a
new step of the loop, a new paid service) is a new kind of entry, written through
[`gem_log.py`](../app/entities/gem_log.py), never a store of its own. The loop offers
hooks to whoever records a reply ([`loop.py`](../app/entities/loop.py)). A new kind, or
a new field of one, is a change to the contract: add it to
[the contract](chat-contract.md#a-gems-log), and the app follows.

The entries are kept in the `GemLog` collection by
[`conversation_store.py`](../app/entities/conversation_store.py). The tests that pin it
down are `tests/test_gem_log.py` and `tests/test_log_traces.py`.
