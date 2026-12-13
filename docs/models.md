# Models and providers

Which models a gem can answer with, how the providers differ, how OpenAI can be
reached through a ChatGPT login, and how a request's cost is worked out.

## The models

A conversation is always held with its gem's model. A gem that names none gets
`VOICE_MODEL`. The model does not change in the middle of a call.

| Model | Provider | Thinks before it speaks | Needs |
| --- | --- | --- | --- |
| `6 Luna` (the default) | OpenAI | no | `OPENAI_API_KEY`, or the proxy |
| `6.1 Terra` | OpenAI | no | `OPENAI_API_KEY`, or the proxy |
| `6.1 Sol` | OpenAI | a little: it cannot be turned off | `OPENAI_API_KEY`, or the proxy |
| `Haiku 5.5` | Anthropic | no | `ANTHROPIC_API_KEY` |
| `Sonnet 5.5` | Anthropic | as little as it allows | `ANTHROPIC_API_KEY` |
| `Opus 5.5` | Anthropic | a little: it cannot be turned off | `ANTHROPIC_API_KEY` |
| `Savant 1.4` | SubQ | always: it cannot be turned off | `SUBQ_API_KEY` |
| `Gemini 3.6 Flash` | Vercel | the least it allows | `VERCEL_GATEWAY_API_KEY` |
| `Kimi K2.5` | Vercel | the least it allows | `VERCEL_GATEWAY_API_KEY` |
| `DeepSeek V4 Pro` | Vercel | the least it allows | `VERCEL_GATEWAY_API_KEY` |
| `Savant 1.4 (Vercel)` | Vercel | always: it cannot be turned off | `VERCEL_GATEWAY_API_KEY` |

`GET /v1/voice/models` lists them, one object each: `name` (what to send), `provider`,
`label` (what to show), `available` (its key is set), `default` (used when none is
named) and `listed` (whether a picker should offer it). A call with a gem
whose model has no key gets `call.refused`, and a message gets `chat.error`, with the
reason in words.

The table says what each model does by itself. A gem can ask for more: see
[Thinking levels](#thinking-levels).

Vercel's models are kept but not offered for now (`listed` false): its gateway needs an
account set up first. Asked for by name, they still answer.

Fable 5.2 is not offered: its thinking cannot be turned off, which is a wait before
every reply. Opus 5.5 has the same limit and is offered anyway, for comparing.

The Anthropic models are reached through the Claude API directly, with a key from
platform.claude.com, never through a cloud provider.

The SubQ model is reached through SubQ's OpenAI-compatible API at `api.subq.ai`, with a
key from docs.subq.ai.

Vercel's models are reached through Vercel's AI Gateway at `ai-gateway.vercel.sh`, with
one key from vercel.com. The gateway serves many makers' models, each named
`maker/model`: Cortex offers Gemini 3.6 Flash, Kimi K2.5 and DeepSeek V4 Pro, and the
adapter maps each to its gateway id. It serves SubQ's model too, listed as
`Savant 1.4 (Vercel)`: the same model as SubQ's `Savant 1.4` by another way, so a
fallback list can hold both, since a route is a model and its way. A model the gateway
serves but Cortex does not list is not offered.

The models are in [`app/entities/model.py`](../app/entities/model.py), and each
provider's SDK is called only from its adapter
([`openai_adp.py`](../app/adapters/openai_adp.py),
[`anthropic_adp.py`](../app/adapters/anthropic_adp.py),
[`subq_adp.py`](../app/adapters/subq_adp.py),
[`vercel_adp.py`](../app/adapters/vercel_adp.py)).

## One history, four providers

A conversation keeps one history, and only the last step differs. OpenAI's Responses API
is sent it as it stands. For Anthropic's Messages API it is translated on every request
into alternating user and assistant messages
([the spec](voice-spec.md#the-same-history-for-either-provider) has the table). SubQ's
Chat Completions API takes messages too: calls that came together go in one assistant
message, each result follows as a tool message, and our notes are system messages. The
Vercel AI Gateway takes them the same way. Nothing is stored at the provider.

These things differ on an Anthropic model:

- **Thinking is set per request.** With no level, it is off on Haiku 5.5, as near to off
  as Sonnet 5.5 allows, and as little as Opus 5.5 will do. A level above the lowest
  gives Haiku and Sonnet a budget of thinking tokens, and asks Opus for more effort.
  What a model writes as thinking
  is read apart from its answer, and replayed to it within the reply, unchanged and with
  its signature (see [Reasoning](#reasoning)).
- **No thinking while a search runs.** On OpenAI the model is asked to think a little
  while a search has no result yet, so it does not start the same search again. On
  Anthropic this is not done, and live runs showed it is not needed
  ([measured](voice-spec.md#measured-in-live-runs)).
- **Our lines travel in a user message**, wrapped in `<note>` tags that the instructions
  explain. The Messages API has no place for them where they fall, which is after a
  reply of the model's own.
- **Caching is asked for on every request** (see [Caching](#caching)).
- **Two searches made in one round** are sent back as two rounds, one after the other.

These things differ on a SubQ model:

- **It always reasons**, at its least effort for a reply and a rung higher when it is
  asked to think (while a search has no result, and by a gem's level: `low` is its
  least, then `high`, and `max` at the top). The reasoning is billed as output and
  shares
  the ceiling with the answer. It is read apart from the answer and recorded, but never
  replayed: this API has no reasoning input field (see [Reasoning](#reasoning)).
- **No tool is deferred.** Chat Completions has no way to load a tool into the middle of
  a request, so every tool is declared at the start, deferred ones included. A search
  still works: what it finds is already callable.
- **A search is always Parallel's**: this API has no built-in web search.
- **It is cached by session** (see [Caching](#caching)).

These things differ on a Vercel model:

- **It is a gateway.** The same request is served by whichever maker's model is named,
  so nothing may rely on one maker's own fields beyond what Chat Completions promises.
  Reasoning comes back apart from the answer, as on SubQ, and is recorded but never
  replayed: this surface has no reasoning input field either.
- **How much it thinks is the gateway's to map.** Cortex asks with OpenAI's
  `reasoning_effort`, from the least each model allows to `xhigh`, and the gem's level
  picks where on that range: the gateway translates it to each maker's own setting, and
  refuses one the model does not offer.
- **No tool is deferred**, as on SubQ: every tool is declared at the start.
- **A search is always Parallel's**: the gateway's own search tools are not used.

## Thinking levels

A gem asks its model to think as much as its `thinking` says: `low`, `medium`, `high` or
`max`, or nothing (null) for what the model does without a setting. The app sets it per
gem, from the message box's slider. Null is what every gem had before the setting: the
least each model allows, and a little more while a search has no result yet, so the
model does not start the same search again. A level is the base, and a pending search
still asks for at least that little more.

A level is not a provider's value. Each model maps it onto its own scale, from the least
it can do to the most it offers, and never does less than it must:

- **OpenAI** is sent `reasoning.effort`. Its scale is `none`, `minimal`, `low`, `medium`,
  `high` and `xhigh`, from the model's own least (`none` for 6 Luna and 6.1 Terra, `low`
  for 6.1 Sol, which cannot run without thinking): a level spreads over that range, so
  `low` is the least and `max` is `xhigh`.
- **Anthropic** is directed per request. At `low` each model gets its least (thinking
  off on Haiku 5.5, `between_tools` on Sonnet 5.5, effort `low` on Opus 5.5). Above it,
  Haiku and Sonnet are sent a budget of thinking tokens (1,024 at `medium`, 2,048 at
  `high`, 4,096 at `max`), and Opus an effort named as the level is.
- **SubQ** takes `low`, `high` and `max`: the `low` level is its least, `medium` and
  `high` are `high`, and `max` is `max`.
- **Vercel** is sent `reasoning_effort` on the same scale as OpenAI, from each model's
  least: the gateway maps it to the maker's setting, and refuses one the model does not
  offer.

A level changes what a model does, not what it is told. A change of level changes what
its requests are made with, so it is written down as a `settings.changed` (see
[Observability](observability.md)) and makes the next request a cold start
([the contract](chat-contract.md#a-cold-start)): on OpenAI a provider keeps a cache per
effort, so the first request after a change is read in full.

## Reasoning

A model may reason before it answers, apart from the answer. Cortex keeps that reasoning
for the reply that made it, and sends it back to the provider unchanged, with the
signature or encrypted content the provider needs: on Anthropic at the head of the
assistant message it belongs to, on OpenAI as separate input items.

- **Only to the model that produced it.** Each block is kept with the name of the model
  that wrote it. A request built for another model, because the model changed, drops
  them: the reasoning means nothing to it, and Anthropic refuses thinking that is not
  its own.
- **Never across turns.** Reasoning is not conversation: it is not remembered, and not
  rebuilt when a turn starts. It lives for its reply only, and is never in `/sent` (see
  [the contract](chat-contract.md#a-gems-log)).
- **Never into a structured call.** A compaction's summary request is a new chain, and
  no reasoning from the conversation is replayed into it.
- **What goes back differs by provider.** Anthropic's thinking and redacted thinking
  blocks go back as given, the thinking with its signature. When one round calls
  several tools, Cortex splits the calls across messages, so it logs the readable
  thinking but skips replay for that round. OpenAI's reasoning items go
  back with their encrypted content, which a reply request asks for
  (`reasoning.encrypted_content`), since nothing is stored at the provider. SubQ's
  reasoning is recorded in the log, but it cannot be sent back: Chat Completions has no
  reasoning input field. Vercel's is the same: recorded, never sent back.

## Caching

Each request starts with the whole of the one before it, but for the reasoning of the
reply it belongs to, which is pruned when the next starts (see [Reasoning](#reasoning)),
so it can read what that one cached. A cache read costs a tenth of the input price or
less, and writing one a quarter more than input (see [Cost](#cost)).

- **OpenAI caches by itself.** It writes up to the end of the request's last message
  that it takes as a stopping place: a user message or a tool's result, not a note of
  ours after the start. Nothing is asked for. A request shorter than 1,024 tokens is not cached.
- **OpenAI's explicit marks are not used.** With them, a request reads only up to a mark
  it carries itself, so one mark at the end of each request would never be read. Through
  the proxy they have no effect: even a lifetime OpenAI does not offer is taken.
- **Through the proxy** reads come in steps of 128 tokens and not on every request, and
  no write is reported.
- **Anthropic caches only what is marked.** Every request is marked at its end. The
  provider looks for what was cached in at most 20 blocks from a mark, and each call and
  each result of a round is a message of its own, so a request more than 18 blocks long
  has a second mark 18 blocks before its end. A round of up to some 18 calls still reads
  the cache ([measured](voice-spec.md#measured-in-live-runs)). A request shorter than 512
  tokens is not cached.
- **SubQ caches by itself, for a session.** Every request sends the gem's id as
  `prompt_cache_key`, so all its turns are one session and a shared start is more likely
  to be read from the cache. `cached_tokens` says how much was read, and no write is
  reported. A live check: a prefix of about 8,400 tokens was read (8,320 of it) when the
  same request was sent ten seconds later, while an immediate repeat read none; a long
  prefix of about 57,000 tokens was read on its repeat; and a prompt of about 100 tokens
  read none. So the cache needs a long enough prefix and a moment before it is read.
  The least size and the lifetime are not published.
- **Vercel is a gateway, and each maker behind it caches its own way.** It sends no
  cache key and asks for no cache marks: whatever the named model's provider does by
  itself is what happens, and `cached_tokens` says how much was read. No cache write is
  reported.
- **How long a cache lasts** is taken to be 5 minutes from its last use on Anthropic
  (ours ask for no longer), 30 minutes on OpenAI (its default from GPT-5.6 on; through
  the proxy it is not known), and 30 minutes on SubQ, which does not publish it. On
  Vercel it is taken to be 5 minutes, the shortest any maker behind it keeps one. When a
  conversation starts cold is the contract's (see
  [A cold start](chat-contract.md#a-cold-start)).
- **A compaction reads no cache.** Its summary request is told our instructions, not
  the gem's, so it does not start as the gem's requests do. It is not marked for a cache
  on Anthropic, and is read in full: measured on Haiku 5.5 and Sonnet 5.5, it read and
  wrote nothing. So it is not checked for a cold start, and is not counted for when the
  cache expires. The request after a compaction starts with the summary, so it writes
  the cache again: it is a cold start (see [the contract](chat-contract.md#a-cold-start)).
- **A summary request is one structured call.** Tool use is off (`tool_choice` none),
  and it writes JSON held to a schema: on Anthropic by `output_config.format`
  (`json_schema`), on OpenAI by `text.format` (`json_schema`, strict), on SubQ and Vercel
  by `response_format` (`json_schema`, strict). A refusal raises on all. Anthropic takes
  a history of tool calls and results with no tools declared, but refuses a search's
  result that loads a tool not declared (measured on Haiku 5.5 and Sonnet 5.5), so it is
  told of the tools only when the history holds such a result. OpenAI, SubQ and Vercel
  are always told of them: what they take without them is not measured.
- **A summary has more room than a reply.** On Anthropic a reply may write at most 8,192
  tokens, thinking included, and one that reaches it fails. The summary request may write
  32,000, which every model a gem can use allows. OpenAI is sent no ceiling, and SubQ and
  Vercel none for a reply, their own for a summary.

## OpenAI through a ChatGPT login

OpenAI can also be reached through a proxy that speaks its API, such as
[CLIProxyAPI](https://github.com/router-for-me/CLIProxyAPI) signed in with a ChatGPT
account, instead of the API key. It is the same API, and its requests are costed the
same (see [Cost](#cost)).

- **Set it up** with `OPENAI_PROXY_URL` (for CLIProxyAPI on this Mac,
  `http://127.0.0.1:8317/v1`) and `OPENAI_PROXY_KEY` (one of the proxy's own keys).
- **Choose between them.** With the proxy and `OPENAI_API_KEY` both set, the user picks
  one in the app. `GET /v1/providers/openai` says which is in use and which are set up,
  and `PUT` with `{"via": "api"}` or `{"via": "proxy"}` switches it from the next
  request on, for calls in progress too. The choice is kept across restarts. Until one
  is made, the API key is used. A way that is not set up gets 409.
- **The plan's limits apply.** Its models must include the gem's, and its usage limits
  apply to calls. A reply through the proxy was measured to start much later than one
  with the API key, which is why the key is the default (see the
  [notes](darbar-notes.md)).

### Changing the proxy's account

With `OPENAI_PROXY_MANAGEMENT_KEY` set to CLIProxyAPI's management key
(`remote-management.secret-key` in its config), the app can change the proxy's ChatGPT
account:

1. `GET /v1/providers/openai` lists the proxy's accounts, each with its plan and whether
   the proxy can still use it.
2. `POST /v1/providers/openai/sign-in` starts a sign-in and gives the address to open in
   the browser. The browser comes back to the proxy, not to this backend.
3. `GET /v1/providers/openai/sign-in/{state}` says `wait`, `ok` or `error`. When it is
   `ok`, the account just signed in replaces the proxy's other ChatGPT logins, so every
   request uses it.

No login ever reaches this backend's database or the app. The way in is in
[`app/entities/providers_ent.py`](../app/entities/providers_ent.py), and the proxy's
management API in [`app/adapters/cliproxy_adp.py`](../app/adapters/cliproxy_adp.py).

## Fallback models

Cortex starts each model request on the gem's configured model, or its default. If the
provider still reports a temporary failure or a definite billing refusal after any SDK
retries, Cortex tries the saved fallback models in order. The default order is Savant
1.4 on SubQ, then 6 Luna through CLIProxy. Each OpenAI fallback goes through CLIProxy.
Cortex skips a tier whose route is unconfigured or whose model and route already ran
for that request. An OpenAI model on the API key and the same model on CLIProxy are
different routes.

Fallback applies to chat, calls, worker tasks, event turns and structured compaction.
Each attempt gets the same conversation items and permitted tools, formatted for its
provider. Earlier tool results stay in the request. The tools themselves run through
the services chosen when the reply or call was set up.

A validation error, ordinary bad request, cancellation or text handed off for delivery
ends recovery. Compaction keeps its JSON private until the attempt finishes, so it can
discard a partial summary and try the next tier. A fallback applies to that request
only. The gem's configured model and the global OpenAI route are preserved.

Use [the providers API](chat-contract.md#fallback-model-settings) to read or change the
ordered list. An empty list disables fallback.

## Web search

A gem searches with one tool, `web_search`, whatever its model. The model is told the
same tool either way, and what a search returns never names the service behind it
([`tools.py`](../app/entities/tools.py)).

- **On an OpenAI model** a search is OpenAI's own built-in web search first: one request
  of its own, by 6 Luna with no thinking whatever the gem's model is, the same way the
  gem's requests go (the API key or the proxy). It must search, is told today's date, and writes what it
  found as plain text. Each link it writes into the text becomes the page's number, as
  "[1]", and the pages are listed below the text under the same numbers. The result goes
  to the gem only: what the user hears or reads is the gem's own reply. It is slower than Parallel's
  ([measured](voice-spec.md#measured-in-live-runs)).
- **If that fails** (an error, no answer, or 20 seconds gone), Parallel's search is used,
  and the failure is written to the backend's log as a warning. Each try is written to
  the gem's log as it ends (`search.ran`, see [Observability](observability.md)): which
  service ran it, how it went, why it failed, and what it cost ([Cost](#cost)), so a
  fallback shows as two.
- **On an Anthropic, SubQ or Vercel model** a search is always Parallel's.
- **When it is offered:** on an OpenAI model whenever OpenAI is set up, on an Anthropic,
  SubQ or Vercel model only with `PARALLEL_API_KEY`. A search runs as a tool call of ours
  either way, so it carries on in the background when a reply is cut, like any other.

## Cost

No provider reports a cost. Each reports the tokens it charged for with every reply:
read in full, read from a cache, written to a cache, and output (SubQ reports no cache
writes). The backend works the cost out from its own price table,
[`app/entities/prices.py`](../app/entities/prices.py), which is kept by hand and dated.

- **Unknown is never nothing.** A model with no price has no cost, and a request cut
  while the model was still producing has no token count (it is read from a reply that
  finished). Both are kept as unknown.
- **SubQ** is $0.10 for input, $0.01 for cached input (a tenth) and $0.50 for output,
  for a million tokens. It reports no cache writes, and charges the same at any prompt
  length.
- **Vercel** is each model's maker's price, which the gateway publishes and adds nothing
  to: Gemini 3.6 Flash $0.75 for input, $0.075 cached and $3.75 for output; Kimi K2.5
  $0.60, $0.06 and $3.00; DeepSeek V4 Pro $1.32, $0.132 and $3.96, for a million tokens.
  It reports no cache writes, so what was written is priced as plain input, and none of
  these charges more at a long prompt.
- **Long requests.** Where a provider charges a long request more (OpenAI above 272K
  tokens sent, Haiku 5.5 above 100,000), the whole request is costed at the higher
  prices.
- **Through the proxy** a request is costed as one with the API key: it is the same API.
  The proxy reports no cache writes, so what was written is priced as plain input.
- **To change a price**, change it in the table and move `PRICED` on.

A request's tokens and cost are written to the gem's log
([Observability](observability.md)). Speech is not costed yet.

A web search is costed by each try (`search.ran`), from the same table, dated the same:

- **OpenAI's own search** is $10 for a thousand searches, plus its request's tokens at
  the prices of 6 Luna, which runs it: what it read of the pages is part of the input.
  A search is each `web_search_call` that searched, whatever number of queries it held;
  a page it opened is not one.
- **Parallel's** is $1 for a thousand searches in `turbo`, the mode used ($5 in `basic`
  and `advanced`), and $1 for a thousand results beyond 10 a search: it is asked for 5.
  It says how many searches it charged, and is taken as one when it does not.
- **A try that failed or was stopped** has no cost, not a cost of nothing: it may have
  been charged or not.

From the same table, a gem's context estimates what is to come
([`/context`](chat-contract.md#get-v1gemsgem_idcontext)): what its next request would
cost with the conversation kept and the cache gone (writing all of it to the cache), and
what compacting it would cost (the summary request read in full at the plain input
price, about 2,000 tokens written out, then about 2,000 written to the cache by the
next request). Both are unknown where a price is.
