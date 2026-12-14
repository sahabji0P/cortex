# The standing socket: the contract with the app

This is the one place that says how the app and the backend talk over the standing
socket: written chat, calls, and the Darbar text that goes with them. The backend is
built to it and so is the app. Change it here first.

The names of the routes (`/v1/link`, `/v1/darbar`) are working names.

## Plain HTTP

- Gems: `/v1/gems`, a gem's conversation, calls included, `GET /v1/gems/{gem_id}/chat`,
  [`POST /v1/gems/{gem_id}/reset`](#post-v1gemsgem_idreset), which has it start again,
  [`POST /v1/gems/{gem_id}/compact`](#post-v1gemsgem_idcompact), which sums up its
  conversation, and [`GET /v1/gems/{gem_id}/context`](#get-v1gemsgem_idcontext), where its
  context stands and what each choice would cost. A gem's fields are in
  [Gems](gems.md#a-gems-config). Its config is version 6. `GET /v1/gems` lists gems
  only, and not those deleted: a worker is listed by its gem's
  `GET /v1/gems/{gem_id}/workers`, and every other route of a gem works with a worker's
  id (see [Workers](#workers)). A deleted gem is kept, with its log, and listed by
  `GET /v1/gems/deleted` (see [A deleted gem](#a-deleted-gem)). No two gems have one
  name, whatever its case: a `POST /v1/gems`, or a `PATCH` that renames a gem, with
  another gem's name is a 409, `{"code": "conflict", "message": "There is a gem called
  {name} already"}`. A deleted gem's name is free, and a worker's is its own among its
  gem's workers. A gem made with
  `instructions` blank or left out is given the default instructions, which come back in
  the answer; a change stores `instructions` as sent, so blank means none.
- A gem's log, everything that happened with it: `GET /v1/gems/{gem_id}/log` (see
  [A gem's log](#a-gems-log)).
- The Darbar text: `/v1/darbar`.
- Connections, the tool servers gems can use, and which gem and which agent may use
  which: `/v1/connections` (see [Connections](#connections-v1connections)).
- The gateway's agents, the coding agents outside Cortex that may use connections:
  `/v1/gateway/agents` (see [The gateway](#the-gateway)).
- A gem's watches, which the gem makes and the user can remove:
  `GET /v1/gems/{gem_id}/watches` and `DELETE /v1/gems/{gem_id}/watches/{watch_id}`, and
  a webhook's address and secret when the user asks to see them:
  `GET /v1/gems/{gem_id}/watches/{watch_id}/hook` (see [Watches](#watches)).
- The models a call can be held with: `GET /v1/voice/models`.
- How OpenAI is reached, with the API key or through the ChatGPT proxy, and the proxy's
  account: `GET` and `PUT /v1/providers/openai`, `POST /v1/providers/openai/sign-in`
  and `GET /v1/providers/openai/sign-in/{state}` (see
  [Models](models.md#openai-through-a-chatgpt-login)).

- Ordered fallback model settings: `GET /v1/providers/fallbacks` and
  `PUT /v1/providers/fallbacks` (see [Fallback model settings](#fallback-model-settings)).

Plain HTTP is for saving and loading things. The standing socket is for what is live.

## Fallback model settings

`GET /v1/providers/fallbacks` returns `{"models": ["Savant 1.4", "6 Luna"]}` until
the user saves a list. `PUT /v1/providers/fallbacks` takes and returns that same shape.
It accepts zero to two unique model names from `GET /v1/voice/models` in priority order.
An empty list disables fallback. Unknown names, duplicates or more than two models
give 422. Saving the list does not change any gem's model or the route in use for
primary OpenAI requests. See [Models](models.md#fallback-models) for when the list is
used.

## The standing socket: `/v1/link`

The app opens one WebSocket to `/v1/link` when it starts and keeps it open. If it drops,
the app opens it again. It carries written chat and calls. Every text frame is JSON with
a `type`. Binary frames are a call's audio.

### The app sends

| `type` | Fields | Meaning |
| --- | --- | --- |
| `chat.send` | `gem` (a gem's id), `text`, `time_zone` (optional) | A message to that gem. `text` must not be blank, and is at most 20,000 characters: either gets `error` (see [Blank](#blank)). `time_zone` is the user's, an IANA name such as `Asia/Kolkata` (see [The time](#the-time)). If a reply to that gem is still being written, that reply is cut first (see `chat.cut`). If the gem is in a call, it gets `chat.error`. So does a message to a worker ("a worker takes tasks only from its gem"), and its task is not cut |
| `log.watch`, `log.unwatch` | `gem` (a gem's id, a worker's, or left out) | Start, or stop, being sent a gem's log as it is written down (see [A gem's log](#a-gems-log)). A worker's log is watched as a gem's is |

### The backend sends

| `type` | Fields | Meaning |
| --- | --- | --- |
| `link.ready` | `version` (10) | Sent once, as soon as the socket is open. Version 2 carries calls. Version 3: a search carries on after a cut, and its result is told later. Version 4: a call's reply comes as words timed to its audio (`call.assistant.word`), and `call.assistant.delta` is gone. Version 5: `connection.changed`. Version 6: a gem's log can be watched (see [A gem's log](#a-gems-log)). Version 7: an event a gem watches for can wake it (`chat.event`), and `watch.changed`. Version 8: `context.changed`. Version 9: a gem's workers: their tasks stream (`chat.task`), and `worker.changed`. Version 10: an `error` names the frame it answers (`answers`) and its gem (`gem`) |
| `connection.changed` | `id` (a connection's id) | A connection's sign-in has changed: it needs a sign-in now, or one was just finished. Sent to every open socket. Read the connection again (`GET /v1/connections/{id}`) for its `sign_in` and its tools |
| `context.changed` | `gem` (a gem's id) | What the gem would be sent next may have changed: after a reply the backend took up (done, cut or failed, even one that could not be stored), a call, a compaction (done, or failed once begun: it may have written a `settings.changed`) or a reset of it. A message refused before it was taken up (see [What is kept of a message](#what-is-kept-of-a-message)), or answered with `error`, changes nothing and gets none. Sent to every open socket. Read its context again (`GET /v1/gems/{gem}/context`, see [Compaction](#compaction)) |
| `watch.changed` | `gem`, `watch` (their ids) | One of a gem's watches was added, removed, or changed as the app shows it (its state, delivery, refused posts or signing). Sent to every open socket. Read the gem's watches again (`GET /v1/gems/{gem}/watches`): a removed one is not there (see [Watches](#watches)) |
| `worker.changed` | `gem`, `worker` (their ids) | One of the gem's workers was made, started a task, ended one (answered, failed or stopped), was compacted, reset, saved or deleted. Sent to every open socket. Read the gem's workers again (`GET /v1/gems/{gem}/workers`): a deleted one is not there (see [Workers](#workers)) |
| `chat.task` | `gem` (a worker's id), `boss` (its gem's id), `text` | A worker's gem sent it a task, and the worker's reply follows, as a reply an event wakes does (see [Workers](#workers)). `text` is the task, whole. The only frame with `boss` |
| `chat.result` | `gem`, `text` | A search, or another tool call, the gem started in an earlier reply has come back, and a reply about it follows, unasked. `text` is what the search looked up, as its `chat.tool` said, or "" |
| `chat.event` | `gem`, `text` | Something one of the gem's watches waits for has happened, or the user signed in to a connection that refused one of the gem's calls, and a reply about it follows, unasked (see [Events](#events)). `text` says what came in, in a short line: the watch, as the gem described it when it made it, and what it caught, as "new commits on the main branch: push", or the connection and `connection.signed_in`, as "Notes: connection.signed_in". The wording is not settled |
| `chat.text` | `gem`, `text` | The next piece of the reply, as it is written |
| `chat.tool` | `gem`, `text` | The gem is using a tool. `text` says what: what a search looks up, or for a connection's tool the connection and the tool, as "Issue Tracker: Find issues" |
| `chat.done` | `gem`, `text` | The reply is complete. `text` is the whole reply as it is kept: its stretches of text, joined by a space |
| `chat.cut` | `gem`, `text` | The reply was cut off by a new message. `text` is what is kept of it: what was sent, ending in "…". If it was cut while a tool was running, it is the text before the tool, whole, and the tool carries on: its result comes later (see `chat.result`). If nothing is kept, it is just "…" |
| `chat.error` | `gem`, `text` | No reply can be made, or the reply failed: the gem is not there, its model has no key, the gem is in a call ("the gem is in a call"), it is a worker ("a worker takes tasks only from its gem"), or the model call failed. `text` is the reason. What was sent before a failure is kept, ending in "…" |
| `error` | `text`, `answers` and `gem` (both optional, from version 10) | A frame the backend could not read (not JSON, or a `type` it does not know), a message that is blank or longer than 20,000 characters, or a `call.start` while a call is open. Nothing is sent to the gem, no running reply is cut, and a running call carries on. The socket stays open. `answers` is the `type` of the frame it answers, as `chat.send`, and `gem` the gem's id as that frame spelled it. Each is sent only when the frame lets it be read, and is left out otherwise: a frame that is not a JSON object names neither, and one whose `type` or `gem` is not a string leaves that one out. A backend before version 10 sends neither |

One reply at a time for each gem, whichever socket asked. A `chat.send` that is accepted
gets `chat.text` and `chat.tool` frames in the order they happen, then exactly one of
`chat.done`, `chat.cut` or `chat.error`. After a
`chat.cut`, the frames that follow for that gem belong to the new message.

That order is the only one promised: the frames of one gem's reply, and of one call,
come in order. Anything else can come between a `chat.send` and its last frame, and
between any two frames of a reply. Some frames are sent to every open socket, whatever
it asked for: `connection.changed`, `context.changed`, `watch.changed`, `worker.changed`,
`log.entry` for a log the socket watches, a reply an event wakes a gem with (from its
`chat.event`), and a worker's task (from its `chat.task`). Others are this socket's but
another gem's: a reply to a message it sent another gem, a reply about a late result
(from its `chat.result`), or a call's frames. So a client routes every frame by its
`type`, and by its `gem` where it has one (`connection.changed` has `id`, a call's frames
have none: they are the socket's one call), and never takes the next frame for the
answer to what it sent. An `error` names what it answers (`answers`, `gem`) from version
10.

A `chat.send` is not the only thing that starts frames for a gem. A search still running
when its reply is cut carries on. When it finishes, at the next moment no reply is being
written to that gem, the gem tells the user what it found in a reply of its own, with no
new message: one `chat.result` for each search that came back, then `chat.text` and
`chat.tool` frames, then exactly one of `chat.done`, `chat.cut` or `chat.error`. A
search that finishes while a reply is being written waits until that reply is stored,
and several that are waiting are told in one reply. Show it as a reply of the gem's,
under a line saying a search came back.

A message answered while a search's result waits is answered with it: the reply to that
message tells the result, and no reply of its own follows. This happens when the message
cuts the reply during which the search came back. That reply has no `chat.result`: it
is the reply to the message, with its usual frames.

That reply goes to the socket that sent the latest message to that gem, and nowhere
else. If that socket has closed, nothing is sent and no reply is written: the result is
only stored, and the gem brings it up when it next answers. A new message cuts that
reply like any other, and is answered once it is stored. So does that socket closing
while it is being written: it is kept as what was sent, ending in "…".

How the app tells such a reply from the reply to a message: it always begins with
`chat.result` (or `chat.event`, see [Events](#events)), and everything for that gem from there to the next `chat.done`,
`chat.cut` or `chat.error` belongs to it, even if the app has sent a message in the
meantime. That message's own frames follow that last frame. A `chat.result` or a
`chat.event` is never sent in the middle of a reply.

### Blank

A message is blank when nothing is left of its `text` once whitespace is stripped from
both ends as Python's `str.strip()` does. That counts every character Unicode calls
whitespace, and U+001C to U+001F (the separators) too; a zero-width space (U+200B) is
not whitespace, so a message of one is not blank. A blank message gets `error`, with
`answers` `chat.send`, and is not kept. A message that is not blank is kept as it was
sent, its whitespace included.

### Events

A gem can watch things, and something that happens wakes it: an event. A sign-in is one
too, though no watch caught it: when the user signs in to a connection, the gems whose
calls it refused for that sign-in, and no other, are told `connection.signed_in` (see
[Signing in through the browser](#signing-in-through-the-browser)). An event never
cuts a reply and is never an interruption. It waits for the gem's next turn, and goes in
ahead of what the user says.

- **A gem that is quiet is woken by the event itself.** At the next moment no reply is
  being written to the gem, it writes a reply nobody asked for, as for a background
  result: one `chat.event` for each event that came in (after any `chat.result`), then
  `chat.text` and `chat.tool` frames, then exactly one of `chat.done`, `chat.cut` or
  `chat.error`. Show it as a reply of the gem's, under a line saying what came in.
- **It goes to every socket that is open, and is made all the same if none is.** A
  socket gets it whether or not it has written to that gem, so an app that is open sees
  the gem wake. Unlike a reply about a background result, it is written and stored even
  when no app is connected, and a socket that closes does not cut it. A new message cuts
  it like any other reply. A socket that opens while it is being written gets none of
  it: read the history again.
- **Events that come while a reply is written all wait for it**, and are told together
  in one reply after it.
- **An event waiting when a message comes goes in ahead of the message**, and the reply
  to the message tells it. That reply has no `chat.event`.
- **In a call**, an event waits for the user's turn to end and goes in ahead of their
  words; if nobody is speaking and nothing is playing, the gem is woken in the call. The
  app gets no frame for it: the gem says what came. Events still waiting when the call
  ends are told in writing after it.
- **The backend keeps them.** Each is written down the moment it comes in, so one that
  came before a restart is told after it. A reset drops the events still waiting.

A reply's text comes in stretches. What a gem writes before it uses a tool is one
stretch, and what it writes after is another: start a new line after a `chat.tool`. The
history keeps each stretch as a message of its own.

### What is kept of a message

A message joins the gem's conversation as soon as the backend takes it up, as it was
sent, whatever then becomes of its reply. What is kept of a message, once its
`chat.send` has had its last frame: read the history again. A message that is in it is
stored, with what was sent of its reply. One that is not in it was not kept, and the
last frame says why:

| Last frame | Of a message that is not in the history |
| --- | --- |
| `chat.error` `unknown gem`, `the gem's config cannot be read`, `no … key is set, so … cannot be used`, `the gem is in a call`, `a worker takes tasks only from its gem` | Not kept: the backend never took it up |
| `chat.error` `no reply could be made: …` | Not kept: a fault before the reply began, as when the database is out of reach |
| `chat.error` `the reply could not be stored: …` | Not kept, and neither is the reply |

A message that was not kept can be sent again as it is. One that is in the history must
not be sent again by the app on its own: it would be stored twice.

A message whose reply was cut or failed before any of it was sent is still stored, as a
user message of its own. It still gets its `chat.cut` ("…") or `chat.error`. The next
message to the gem is another user message after it, and the reply to that one is made
from both, as words are in a call.

A reply to a message is sent to the socket that sent it. Another socket open on the same
gem is not told: it reads the history again. If that socket closes while a reply is
being written, the reply is cut, as if a new message had arrived, and a search it was
running carries on.

## Calls

A call goes over the same socket. Its audio is binary frames; everything else is JSON
text frames like the rest.

### The app sends

| Frame | Fields | Meaning |
| --- | --- | --- |
| `call.start` (JSON) | `gem` (a gem's id), `first` (optional, `user` or `assistant`), `time_zone` (optional) | Open a call with that gem. `time_zone` is the user's, as on `chat.send` (see [The time](#the-time)). A call is always with a gem: its config says who answers, with which model and tools, and whether it greets the user. `first: "assistant"` has the call open with a greeting, `"user"` has it wait for the user to speak. A `first` that is sent wins over the gem's; one left out, or sent as null, leaves the gem's. Any other field is ignored. A reply being written to that gem is cut (see `chat.cut`), and the call opens once it is kept |
| binary | raw 16-bit mono PCM at 16 kHz, about 100 ms a frame | Mic audio for the open call (see [Audio](#audio)). Audio sent after `call.start` and before `call.ready` is kept and fed in order once the call is open: none is lost. A binary frame when no call is open or opening is dropped without an answer |
| `call.playback` (JSON) | `delay` (seconds, >= 0) | How long the sound device holds audio before it is heard (see [Audio](#audio)) |
| `call.end` (JSON) | none | Hang up |

### The backend sends

| Frame | Fields | Meaning |
| --- | --- | --- |
| `call.ready` (JSON) | none | The call is open |
| binary | raw 16-bit mono PCM at 24 kHz | Speech audio of the open call (see [Audio](#audio)) |
| `call.user.partial` (JSON) | `text` | The user's words so far, while they are still speaking |
| `call.user.final` (JSON) | `text` | The user's finished sentence. A reply follows |
| `call.assistant.word` (JSON) | `text`, `start` (a whole number of samples) | The next word of the reply, as it is spoken. `start` is where the word begins in the call's speech audio (see [Words](#words)) |
| `call.assistant.done` (JSON) | `text` | All of the reply's audio has been sent, which is well before it has all been heard. `text` is the whole reply, as the gem wrote it |
| `call.tool.call` (JSON) | `text` | A tool call has started. For a web search `text` is what it looks up. For a connection's tool it is the connection and the tool, as "Issue Tracker: Find issues" |
| `call.interrupt` (JSON) | `text` | The user started speaking: stop playback and drop the speech not yet played. If that cut a reply short, `text` is what the gem remembers of it, the words heard ending in "…" (just "…" if none were); otherwise it is empty |
| `call.error` (JSON) | `text` | Something failed inside a call that carries on. `text` says what |
| `call.ended` (JSON) | `text` | The call is over: the app hung up, or the conversation ended by itself. `text` is empty |
| `call.refused` (JSON) | `text` (the reason) | The call was not opened because of what was asked: no gem, or a setting that is not offered ("no gem, or an unknown setting"), a gem that is not there or an id that is not an id ("unknown gem"), a worker ("a worker has no calls"), a gem already in a call on any socket ("the gem is in a call"), or a gem whose model's provider has no key (as "no Anthropic key is set, so Haiku 5.5 cannot be used") |
| `call.failed` (JSON) | `text` (the reason) | The call could not be opened, or broke, through a fault on the backend's side: the gem's config or the Darbar text cannot be read, speech services are unavailable, the gem's conversation cannot be read ("the conversation could not be read") or what was said cannot be kept ("the conversation could not be stored"), a failure mid-call, or mic audio that is not being taken (see the rules). `text` says which, in words |

The events from `call.user.partial` to `call.error` are the conversation's
`VoiceEvent`s (`app/entities/voice_ent.py`) with `call.` put before their type. Only
`call.assistant.word` carries a `start`.

### Rules

- One call at a time on a socket. Binary frames carry no tag: they belong to that
  socket's one call.
- A `call.start` that is accepted is followed by either `call.ready`, then events and
  audio in the order the conversation produced them, then exactly one of `call.ended` or
  `call.failed`; or, with no `call.ready`, exactly one of `call.refused` or
  `call.failed`, or `call.ended` if the app hung up while the call was opening. After
  that frame nothing more is sent for that call, binary included, and a new `call.start`
  may be sent.
- The socket stays open through all of it. A refused or failed call never closes the
  link, and never disturbs a chat reply being written on it. A failed chat reply never
  disturbs a call.
- A `call.start` while a call is open or opening on this socket gets the general
  `{"type": "error", "text": "a call is already open", "answers": "call.start", "gem": …}`
  frame (`gem` as the start named it) and the running call
  carries on. That start gets no other frame. It is not `call.refused`, because a
  call's frames carry no tag: a refusal arriving in the middle of the running call
  could be taken for that call's last frame. The app may rely on those exact words. `call.end` and
  `call.playback` with no call are ignored. A `call.start` sent right after a `call.end`
  is accepted, and its frames come after the first call's `call.ended`.
- A `call.end` while the call is still opening stops the opening and gets `call.ended`.
- The link closing ends its call, as it cuts its chat replies.
- Mic audio is fed into the call in the order it came. If speech recognition stops
  taking it and about half a minute of it is waiting, the call is failed with
  `call.failed`.
- A client that stops reading its frames for ten seconds counts as gone: the socket is
  closed on it, which ends its call and cuts its replies.
- Chat frames (`chat.send` and the `chat.*` frames back) are the same whether or not a
  call is open. A call and chat are one conversation with the gem (see
  [What a gem remembers](#what-a-gem-remembers)): while a call holds a gem, a
  `chat.send` to it gets `chat.error`, and a `call.start` cuts a reply being written to
  it. A call holds the gem from when its speech services are connected until what it
  added is stored, just before its last frame.

A `call.start` that names no gem, or whose `first` is not offered, gets `call.refused`
with "no gem, or an unknown setting", not `error`. A `call.playback` that cannot be read, such as one with a
negative delay, gets `error`.

### Audio

The backend works out how much of a reply the user heard from its own copy of the app's
playback schedule. That copy is right only if the app plays speech by these rules, so
they are part of the contract, not advice.

1. **Mic.** Raw 16-bit little-endian mono PCM at 16 kHz, in frames of about 100 ms
   (1,600 samples).
2. **Speech.** Raw 16-bit little-endian mono PCM at 24 kHz. Play the frames back to
   back, in the order they came, with no gap between them. A frame may end half-way
   through a sample: keep the odd byte and put it before the next frame.
3. **When speech starts.** Each frame starts at the later of two moments: the end of the
   speech queued before it, and 50 ms after it arrives. So a frame that arrives while
   nothing is queued starts 50 ms after it arrives. The backend allows 0.15 s from
   sending a frame to its start, the trip included: a longer lead-in makes it count
   words the user has not heard yet.
4. **On `call.interrupt`,** stop playback at once and drop everything queued and not yet
   played, the odd byte too. The next frame that arrives starts by rule 3.
5. **`call.playback`** reports how long the sound device itself holds audio before it is
   heard (in a browser, `AudioContext.outputLatency + baseLatency`): a few hundredths of
   a second on speakers, a few tenths on Bluetooth. The 50 ms of rule 3 is not part of
   it. It belongs to one call: send it for each call, once it is known (at `call.ready`
   at the latest), and again whenever it changes. One sent while the call opens is kept
   for it. A call that is told none counts the delay as nothing. The backend takes at
   most 1 second of it.
6. **Echo.** Cancel echo on the app's side. Without it the mic hears the gem's own
   speech as the user talking, and the gem interrupts itself.

### Words

In a call the app is not sent the reply's text as the gem writes it: that runs seconds
ahead of the audio. It is sent each word with the place in the audio where it is spoken,
so it can show the word at the moment it is heard. In writing, `chat.text` carries the
text as it is written.

1. **A word.** `call.assistant.word` carries one word in `text`, as the speech service
   timed it: the reply's text split at its spaces, punctuation kept with its word. Show
   the words of a reply in the order they come, with a space between them.
2. **Where it starts.** `start` is a whole number of samples at 24 kHz. It counts every
   sample of speech the backend has sent in this call, from nought at `call.ready`. The
   app counts the same thing: add up the binary frames as they arrive, two bytes to a
   sample, whether they are then played or dropped. The count is never set back: not at
   the end of a reply, not at `call.interrupt`, not when a reply pauses for a search. So
   there is one running count for the whole call, and no rule for where a reply begins.
3. **When to show it.** The app knows when each frame of audio plays (rule 3 of
   [Audio](#audio)), so it knows when the sample at `start` plays. Show the word then,
   later by the sound device's delay if the app knows it.
4. **A word comes after the audio it starts in.** The backend sends a word once the
   frame holding its first sample has been sent, so `start` is always inside audio the
   app already has. That is usually well before the sample plays. A word whose sample
   has already played when it arrives is shown at once. No audio is held back for a
   word.
5. **On `call.interrupt`,** drop the words not yet shown, with the audio. If `text` is
   not empty, it is what the gem remembers of the reply: put it in place of the words
   shown. It can be a word or two shorter than what was shown, because the backend's
   count of what was heard leans short. It can also be longer: what a gem says before a
   search is kept whole once the search has come back, heard or not.
6. **On `call.assistant.done`,** show nothing new. It arrives when the last of the audio
   is sent, long before it is heard: the words still to be heard keep coming up at their
   moments. Every word of a reply is sent before its `call.assistant.done`, so the app
   then holds them all. Once the last of them is shown, `text` may take their place, as the reply
   the history will hold.
7. **`call.tool.call` is not timed.** It arrives when the search starts, which can be
   before the words said ahead of it have been heard.

The backend works out what was heard at a cut from the same word timings (each word's
end) and its copy of the playback schedule. The words sent to the app do not
replace that: they are the same timings, shown.

After the app hangs up, frames of that call, audio included, may still arrive until its
last frame. Drop them all, up to and including that last frame, so the end of one call
never plays into the next. Count the hang-ups whose last frame has not come yet: a call
started right after a hang-up gets its frames only after the first call's last frame.

## What a gem remembers

A gem has one conversation, whether the user calls it or writes to it, and the backend
keeps it in the database: what the user wrote and said, what the gem wrote as far as it
was sent and said as far as it was heard, and its tool calls. It is only ever added to.
Every written reply is made from the gem's config and the Darbar text as they are at that
moment, so a change to either applies from the next message. A call reads them once,
when it opens.

Each thing is added the moment it is final, and never changed after. What the user
says or writes is added when they have said it, as a message of its own. What a reply
produces before a tool call (its text, the call and the result) is added when it is sent
back to the model. The rest of a reply is added when it is settled: as it was heard, a
reply cut off ending in "…". A line of ours is added when it is written. A call starts
from the conversation as it is kept, and all it added is kept by the time its last
frame is sent. A call in which nothing was said leaves the lines that opened it. The gem
is told when a call starts and when the conversation goes back to writing, and the date
and the time (see [The time](#the-time)), by lines the app does not see as messages.

A search cut off while it runs is kept with a result saying it is still running, and
carries on in the background. When it comes back, its real result is added after
everything else, as a second call that names the first. If the gem is in a call then,
it is told in the call; otherwise in writing, as above. The gem can stop a search still
running. Searches run in the backend's memory, so a restart loses them: before the next
reply, written or in a call, a search lost that way is added a result saying so.

### `GET /v1/gems/{gem_id}/chat`

The conversation so far, calls included, oldest first, for showing on screen:

```json
{
  "messages": [
    {"role": "user", "text": "what is my balance?", "at": "2026-11-17T08:00:00Z"},
    {"role": "tool", "text": "current balance of the savings account", "at": "2026-11-17T08:00:01Z"},
    {"role": "gem", "text": "It is forty thousand rupees.", "at": "2026-11-17T08:00:03Z"}
  ]
}
```

- The order of the list is the order of the conversation. `at` is when each message
  joined it, to show a time by: a user's message carries when it arrived, what a reply
  said before a tool call carries when it was sent back to the model, and the rest of
  the reply when the reply ended. Do not sort by it.
- `role` is `user`, `boss`, `gem`, `tool` or `event`. A `boss` message is a task a
  worker's gem sent it: only a worker's conversation has them, and never a `user` one.
  An `event` message is an event one of the
  gem's watches caught, or a worker's answer, which the gem was told: it is not something the user wrote. Its
  `text` is what its `chat.event` frame said, whether or not one was sent. A `tool`
  message's `text` is what a `chat.tool` frame
  carried (or a `call.tool.call` frame, in a call). The call that brings a background
  result, a call that stops a search, and the lines that tell the gem a call started or
  ended, are not shown. A reply about a background result is a `gem` message like any
  other.
- What was said in a call is there as `user` and `gem` messages, with nothing to tell
  them from written ones. The shape of this answer is on hold.
- Two `user` messages can follow each other: the second was said, or sent, before a
  reply to the first got through. In a call, speech recognition can also split one
  sentence in two.
- A reply that was cut mid-text ends in "…". One cut before any of it was sent (or
  heard) is not there at all.
- A gem that is not there is a 404.

A deleted gem's conversation is kept, and still answered here (see
[A deleted gem](#a-deleted-gem)).

### `POST /v1/gems/{gem_id}/reset`

Resets the gem: it starts again, knowing nothing from before. A reset is of everything
the gem knows. Today that is its conversation, so its history comes back empty; what
the gem comes to know in other ways later is reset with it. The gem itself, its config
and its log stay. No body. 204 when it is done.

- A reply being written to the gem is cut first, with `chat.cut` to its socket as for any
  cut, and is forgotten with the rest.
- Tool calls still running in the background are stopped, and their results are never
  told: what they would answer is gone.
- While the gem is in a call it is refused: a 409, `{"code": "conflict", "message": "the
  gem is in a call"}`.
- A gem that is not there is a 404, `{"code": "not_found", "message": "Gem not found"}`.
- Nothing is taken out of the log: the reset is an entry of its own, `gem.reset`, and
  the conversation is what the gem remembers after it. The next message is given the
  time again, as a new gem's first is.
- What a tool did (a message sent, a file written) is not undone: only what the gem
  knows is reset.
- The compaction in force ends with it (see [Compaction](#compaction)).

## A deleted gem

`DELETE /v1/gems/{gem_id}` (204) stops the gem for good, and keeps everything it was.

- **What stops.** It is taken out of every connection's `gems` and every limit, its
  watches end (writing nothing in its log), its workers that work are stopped, the
  sign-ins its calls asked for are forgotten, and nothing wakes it any more. It leaves
  `GET /v1/gems`. A reply or a call under way at that moment runs to its end and is
  written down, so `log.entry` frames for it can still come after the 204; the results
  of calls it leaves running are not told, and a `send_worker` or `watch` it calls makes
  nothing.
- **What is kept.** Its config, with `deleted_at` set to when it was deleted, and its
  log, whole. Its workers the same way: each is deleted with it, and kept with its own
  log and the same `deleted_at` as the gem. A worker deleted on its own before keeps
  its earlier `deleted_at`. No entry of its log says it was deleted: `deleted_at` does.
- **Its name is free.** A new gem may take it, and a deleted worker's name is free among
  its gem's workers: a task sent under it makes a new worker.
- **Nothing brings it back** yet.

What still answers for a deleted gem, or a deleted worker, as for any gem:

| Route or frame | Answers |
| --- | --- |
| `GET /v1/gems/{gem_id}` | Its config, with `deleted_at` |
| `GET /v1/gems/{gem_id}/chat` | Its conversation as it was |
| `GET /v1/gems/{gem_id}/context` | Where its context stood, read from its log: nothing is run |
| `GET /v1/gems/{gem_id}/log`, `/log/{seq}`, `/log/{seq}/sent` | Its log, whole |
| `GET /v1/gems/{gem_id}/workers` | Its workers deleted with it: those whose `deleted_at` is not before the gem's. Not one deleted on its own before |
| `GET /v1/gems/{gem_id}/workers/retired` | Its workers deleted independently, as described in [Workers](#workers) |
| `log.watch` on the link | Taken as for any gem |

Everything that changes or runs it answers as for a gem that is not there: `PATCH`,
`DELETE` again, `/reset` and `/compact` are a 404 (`{"code": "not_found", "message":
"Gem not found"}`), `chat.send` gets `chat.error` "unknown gem", `call.start` gets
`call.refused` "unknown gem", its watches routes are a 404, an event for it is refused,
and it cannot be named in a connection's `gems`. After a restart nothing of it is taken
up: no event waiting, no worker's task.

### `GET /v1/gems/deleted`

The deleted gems (not their workers), the most recently deleted first, each as
`GET /v1/gems/{gem_id}` answers. An empty list when there are none. A gem whose config
the backend cannot read (one from a newer version, say) can be deleted, and is left out
of this list, with a warning in the backend's log.

```json
[
  {
    "id": "6b0c91f05a7afbe75c366fda",
    "version": 6,
    "name": "Gem Two",
    "description": "",
    "image": null,
    "instructions": "…",
    "model": "6 Luna",
    "thinking": null,
    "speaks_first": false,
    "tools": ["web_search"],
    "voice": null,
    "speech_speed": 1.0,
    "boss": null,
    "deleted_at": "2026-12-01T09:30:04.374000Z",
    "created_at": "2026-11-20T08:00:00Z",
    "updated_at": "2026-11-28T17:12:44Z"
  }
]
```

Every gem the routes send has `deleted_at`: null for one that is not deleted. Like every
time, it is UTC and may carry fractions of a second.

## Compaction

A gem's conversation only grows. When the user asks, all of it is summed up: from then
on, the model is sent a summary in place of everything the gem remembered before the
compaction, and only what came after it whole. What is stored does not change, and the
history shows everything. The summary is written by the gem's own model, in one plain
call of its own that is sent the whole conversation, as the gem's next reply would be.
It is written down in the log ([`context.compacted`](#a-compaction)).

A gem is compacted only when the user asks (`POST /compact`): never by itself. The app
offers it from `compact_from`, and shows what keeping the conversation and compacting it
would cost. A worker is also compacted before a task: when its gem asks, and by itself
past 150,000 estimated tokens (see [Workers](#workers)). The log says who asked.

### `GET /v1/gems/{gem_id}/context`

Where the gem's context stands:

```json
{
  "tokens": 104210,
  "cache_until": "2026-11-27T09:05:00.123000Z",
  "compact_from": "2026-11-27T09:05:00.123000Z",
  "keep_cost_usd": 0.0651,
  "compact_cost_usd": 0.0172
}
```

- `tokens` is the estimated size of the gem's next request. It starts from the gem's
  latest request: all of the input it was billed (`input`, `cache_read` and
  `cache_write` of its `request.done`), and the characters of what was remembered after
  its `request.sent`, divided by four. When that request says nothing of the next one,
  `tokens` is the characters of the next request's instructions, of what it would be
  sent (with the compaction in force, and the expiry a cold start would apply now), and
  of its tools that are not deferred (as JSON), divided by four. That is when the latest
  request was a compaction's own, reported no tokens, or was followed by a `gem.reset`,
  a `context.compacted`, a `cache.cold` or a `settings.changed`. Counted from what was
  billed, neither a cold start nor a change to the gem's instructions or tools not yet
  written down is seen: the results a cold start would expire are still counted, so the
  size is over, never under. Estimated from the text, the instructions and tools are
  the gem's as they are now, and the expiry is applied of a cold start the time or a
  written `settings.changed` would make; a change not yet written down expires nothing.
  Counted from characters, it can be well under what the provider counts: on a text
  dense with numbers it was measured at about half.
- `cache_until` is when the gem's cache expires, in UTC (ISO 8601, with fractions of a
  second when there are any): its last `request.sent` that is not a compaction's own
  (which reads no cache and writes none) and how long its provider keeps a cache (see [how long](models.md#caching)). Null while nothing was sent
  since the latest reset, and after a compaction until the next request: the cache the
  gem had is never read again. When a `settings.changed` written since that request
  leaves the model, the instructions, the tools or the thinking level different from what it was made with
  (a compaction writes one, even one that fails), the next request starts cold for it:
  `cache_until` is then the `at` of the first such `settings.changed`, or the expiry if
  that is earlier. It is in the past, as for a gem gone quiet.
- `compact_from` is when to start offering a compaction (the "Compact" pill):
  `cache_until`, if `tokens` is over 70,000. Otherwise null, so null too after a
  compaction until the next request.
- `keep_cost_usd` is what the next request would cost, in US dollars, if the
  conversation is kept as it is and the cache is cold: writing `tokens` to the cache, at
  the prices of the gem's model (see [Cost](models.md#cost)).
- `compact_cost_usd` is what compacting is estimated to cost: the summary request, which
  reads `tokens` in full at the plain input price (it reads no cache, warm or not) and
  writes about 2,000 tokens out, then the next request, which writes the much smaller
  conversation to the cache, taken as about 2,000 tokens.
- Both are estimates from `tokens`, and null when a price they need is not known, never
  zero. Neither counts the reply's own output.
- A gem that is not there is a 404.

Read it again on `context.changed`.

### `POST /v1/gems/{gem_id}/compact`

Compacts the gem's conversation now, as the user asks. No body. Allowed whenever the
gem is between turns, its cache warm or cold. 200 when it is done:

```json
{"summary": "…", "through": 412}
```

`summary` is what the model is sent from now on in place of everything before
`through`: the `seq` of the compaction's successful `request.sent`. Everything the gem
remembered before it was sent in that request, and is summed up. Its shape is in
[A compaction](#a-compaction).

- A reply being written is not cut: the compaction starts once it is done. While the
  compaction waits for it, a new message does not cut that reply either. A message sent
  while the compaction waits or runs waits, and is answered after it, from the summary.
- A `call.start` sent while it waits or runs is not refused: the call opens once the
  compaction is done, on the compacted conversation.
- While the gem is in a call it is refused: a 409, `{"code": "conflict", "message": "the
  gem is in a call"}`.
- When the gem remembers nothing since the compaction in force or its latest reset, it
  is refused: a 409, `{"code": "conflict", "message": "nothing to compact"}`. That is
  checked before the gem's model is, so it is the answer even with no key for it.
- If the summary could not be written: a 502, `{"code": "upstream_failed", "message":
  …}` with the reason. That is also when what the model wrote does not fit the
  summary's schema, says nothing under every heading, or is a refusal. Nothing changes.
- If the summary was written but could not be stored: a 500, with the plain text body
  `Internal Server Error`. Nothing changes.
- A gem that is not there is a 404.

## A gem's log

The backend writes down everything that happens with a gem: what it remembers, every
turn, every request sent to the model with its tokens and its cost, every tool call, and
every change of model, instructions, tools or thinking level. Each thing is in the log
once, as the kind of entry it is, written at the moment it is final.

The log is one list of entries, in the order things happened. It is only ever added to.
Every entry has these four fields, and then its own, by `kind`:

| Field | Meaning |
| --- | --- |
| `seq` | The entry's number in this gem's log. The order of the log is the order of `seq`. The numbers rise from 0, and one can be missing: an entry that could not be written |
| `at` | When it was written down, in UTC, to the millisecond, which is when it happened. A written message's `user.said` carries when the message arrived, so it can be a little earlier than the entry before it. `turn.closed` carries when the reply was settled (see below). Order by `seq`, never by `at` |
| `kind` | What it is: one of the kinds below |
| `turn` | The number of the turn it belongs to (1, 2, 3, … for this gem, by call and in writing alike), or null |

A turn is one reply, from when it is asked for to when it is settled. What belongs to a
turn says so in `turn`: do not group by where an entry falls, since a tool call can end
long after its turn has closed, and still names it. A turn can have no request: a
message cut by the next one before the model was asked leaves `turn.opened`, `user.said`
and `turn.closed` only. A compaction is no turn and takes no turn number: its entries
name it by `compaction` instead (see [A compaction](#a-compaction)). A request belongs
either to a turn or to a compaction.

An entry that opens something (`call.opened`, `turn.opened`, `compaction.started`,
`request.sent`, `tool.started`) is followed by the one that closes it, with one exception: if the
backend stops in between, the closing entry is never written. Show such a thing as not
ended, not as running.

### What the gem remembers

Six kinds are what the gem remembers. The gem's conversation is these entries since the
latest `gem.reset`, in the order of `seq`, and nothing else: every reply and every call
starts from them, and no model is ever sent anything else from the log, with two
exceptions, both text of ours that reaches the model without being a remembered entry:
the `summary` of the compaction in force, which stands in for the remembered entries
before its `through`, and in a compaction's own request, the instructions it is told
and the line that marks where the conversation ends, sent last (see
[A compaction](#a-compaction)). Each has the same fields:

| Field | Meaning |
| --- | --- |
| `item` | The thing remembered, exactly as a model is sent it: `{"role": "user" \| "assistant" \| "developer", "content": text}`, `{"type": "function_call", "call_id", "name", "arguments"}` or `{"type": "function_call_output", "call_id", "output"}` |
| `mode` | `call` or `chat`: whether it was added in a call or in writing |
| `source` | Who wrote it: `user`, `boss` (for a worker, a task its gem sent it, see [Workers](#workers)), `gem` (its text, or a tool call it made), `tool` (a tool's result), `placeholder` (the result we gave a call that went on in the background), `background-result` (the stub call we wrote to carry the result of a call that went on in the background, and that result), `lost-call` (the same, for a call lost to a restart), or which line of ours it is: `call-line` (a call started), `chat-line` (the conversation is written again), `greeting` (the gem is asked to speak first), `no-words` (the user made a sound with no words), `time-line` (the date and the time, see [The time](#the-time)), `worker-roster` (the boss’s worker roster, see [Workers](workers.md#the-model-of-a-worker)), or `event` (an event the gem was told, see [An event](#an-event)) |
| `shown` | On a tool call of the gem's: what its `chat.tool` or `call.tool.call` frame said. On an `event.received`: what came in, as its `chat.event` says it. Left out when it said nothing |
| `mark` | On a tool's result only: `placeholder`, or `cancelled` (the answer of a `cancel_tool_call` that stopped a call). Left out otherwise |
| `delivers` | On a stub call of ours and its result: the `call_id` of the call whose result they carry. On an `event.received`: the `seq` of the `event.came` it tells, a number. Left out otherwise |

| `kind` | Its `item` | Its `turn` |
| --- | --- | --- |
| `user.said` | What the user said or wrote, as one `user` message. Added the moment it is said or sent. For a worker, a task from its gem, the same way, with `source` `boss` | The turn it opened |
| `note.written` | A line of ours, as a `developer` message. Added the moment it is written | `call-line`, `chat-line`, `time-line` and `worker-roster`: none. `greeting` and `no-words`: the turn they ask a reply of |
| `gem.said` | The gem's own text, as an `assistant` message: what was delivered of it, as heard in a call or as sent in writing, ending in "…" if it was cut. Text said before a tool call is added, whole, when it is sent back to the model with the result; the rest when the reply is settled | The turn of the reply |
| `tool.called` | A tool call: the gem's own, or a stub of ours | The gem's own: the turn of the reply. A stub: see [The life of a tool call](#the-life-of-a-tool-call) |
| `tool.result` | A call's result, as the gem was given it: the result itself, the placeholder of a call that went on in the background, or what a stub carries | As its call |
| `event.received` | An event one of the gem's watches caught, a worker's answer, or what one of its connections told it (`connection.signed_in`), as the gem is told it: a `user` message in an event tag, which says it is outside data and not a message from the user. Its `source` is `event`: it is never the user's words. Added when the gem is told it, at its next turn (see [An event](#an-event)) | In a call: the turn that tells it. In writing: none |

A tool call of the gem's and its result are added together: when the result is sent
back to the model, or else when the reply is settled.

### What happened

Every other kind is something that happened. No model is ever sent them.

| `kind` | Its own fields | Meaning |
| --- | --- | --- |
| `call.opened`, `call.closed` | none | A call began, or ended. No turn. Writing has neither |
| `watch.added` | `watch`, `source`, `about` | The gem made a watch (see [Watches](#watches)). `watch` is its id, `source` is `mcp`, `webhook` or `timer`, and `about` what it is for, in the gem's words. No turn. Never its address or secret |
| `watch.removed` | `watch`, `by` | A watch was removed: `by` is `gem` (with its `unwatch` tool) or `user` (in the app, or when the gem was reset). No turn. A deleted gem's watches end, and write nothing |
| `worker.sent` | `worker`, `name`, `call_id`, `context`, `task`, `worker_turn` | The gem sent one of its workers a task (see [Workers](#workers)). `worker` is the worker's id and `name` its name, `call_id` the gem's `send_worker` call, `context` `continue`, `fresh` or `compact`, `task` the task, whole, and `worker_turn` the number of the task's turn in the worker's log, whose `turn.opened` names this entry back. No turn. Written as the worker's turn opens: a task that could not begin (its model has no key) has none |
| `gem.reset` | none | The user reset the gem (see [`POST /v1/gems/{gem_id}/reset`](#post-v1gemsgem_idreset)). No turn. The gem knows nothing from before it: its conversation is the remembered entries after the latest one |
| `turn.opened` | `by`, `mode`, `cause` | A reply was asked for. `by` is `user`, `gem` (the gem speaks first in a call) `background_result` (results of calls that went on in the background are to be told, with nothing new from the user) or `event` (events that came in are to be told, with nothing new from the user; when results and events are told together, `event`), or `boss` (a worker's task from its gem). `mode` is `call` or `chat`. `cause` says which ones opened it: `events`, the `seq` of the `event.came` of each event told, and `calls`, the `call_id` of each call whose result is told (the call its stub `delivers`, not the stub's own). Each is there only when it has one: told together, both are. In a call, a reply made again because the first was cut off unheard names what the first told, and any that came in since; its `by` is picked from what came in since alone, so `cause` can hold `events` under `by` `background_result`: read every key it has, whatever `by` says. A worker's turn `by` `boss` has `cause` `{gem, call_id, sent}`: its gem's id, the `call_id` of the gem's `send_worker` call, and the `seq` of the gem's `worker.sent` (null if that could not be written). A turn `by` `user` or `gem` has no `cause`, whatever it tells. An older log may also hold `by` `compaction`: a compaction written as a turn of its own (see [A compaction](#a-compaction)) |
| `cache.cold` | `reason`, `before` | The conversation starts cold: from here on, long tool results before `before` are sent expired (see [A cold start](#a-cold-start)). `reason` is `settings` (the model, the instructions, the tools or the thinking level changed), `compaction` (the conversation was compacted since the last request that is not a compaction's own) or `quiet` (the provider's cache is taken to have gone). `before` is the `seq` of the last `request.sent` before it. No turn. Written just after the `settings.changed` it follows, if any: in writing before the reply's `turn.opened`, in a call before the call's first line. A `settings` one may follow none, when the change was written inside a compaction |
| `event.came` | `watch_id`, `source`, `name`, `about`, `data`, `happened_at`, `event_id`, and `worker`, `worker_turn` for a worker's, plus historical `worker_model` | An event came in for one of the gem's watches, one of its workers answered, or one came for the gem from one of its connections (see [An event](#an-event)). No turn. `watch_id` is the watch that caught it, or null for an event that is no watch's: a worker's or a connection's. `source` is where it came from: `mcp`, `webhook`, `timer`, `worker` or `connection` (not who wrote it, as on what the gem remembers). A worker's `name` is `worker.done` or `worker.failed`, its `about` the worker's name, its `data` the answer (the worker's last message) or why it failed, with any automatic fallback notice described in [Workers](workers.md#when-a-provider-fails), `worker` the worker's id and `worker_turn` the turn of the worker's log that answered, null for a task that never began (see [Workers](#workers)). An older event can include `worker_model`, the configured model saved by a credit recovery switch. `name` is what happened, as its source names it, or `watch.failing`, `watch.paused`, `watch.recovered` or `watch.ended` when it is the watch's own: its state changed, or the user removed it (see [Watches](#watches)), or `connection.signed_in` when the user signed in to a connection that had refused a call of the gem's. `about` is what the watch is for, in the gem's words, or the connection's name. `data` is what happened, as text, cut to 20,000 characters (empty for a timer and for `watch.recovered`). `happened_at` is when it happened, by its source, or when it came in. `event_id` is the source's own id for it, or null: an event whose watch and `event_id` are already written down is not written again, so a source that delivers it again does not wake the gem twice. Like a `gem.reset`, it is never lost: it is stored before the event counts as come in |
| `compaction.started` | `by` | A compaction began (see [A compaction](#a-compaction)). `by` is who asked: `user` (`POST /compact`), `boss` (a worker's gem, which sent it a task with `context` `compact`) or `auto` (a worker past 150,000 estimated tokens, before a task). An older one has no `by`: the user asked. No turn. Its `seq` is the compaction's id, which its other entries name in `compaction` |
| `context.compacted` | `summary`, `through`, `by`, `compaction` | The conversation was compacted (see [A compaction](#a-compaction)). From here on, the remembered entries before `through` are sent as `summary`. `through` is the `seq` of the compaction's successful `request.sent`. `by` is who asked, as its `compaction.started` says (`user` in an older one). `compaction` is the `seq` of its `compaction.started`. No turn. Like a `gem.reset`, it is never lost: the compaction counts only once it is stored |
| `compaction.ended` | `compaction`, `outcome`, `error` | The compaction is over. Written last, whatever happened. `outcome` is `done`, `failed` or `cut` (the backend stopped it). `error` is why it failed, or null. No turn |
| `settings.changed` | any of `model`, `instructions`, `tools`, `thinking` | What the gem's requests are made with differs from what was last written down. Only the parts that changed are there, each in full (see below). Written before what it applies to: in writing, before the reply's `turn.opened`; in a call, just after `call.opened`, before the call's first line. Then it has no turn, and holds from there on. A change found later, at a request, has that request's turn (see below) |
| `request.sent` | `request`, `attempt`, `think`, `count`, and `compaction` for a compaction's own | A request went to the model. `request` is its number for this gem. `attempt` starts at 1 and advances for every fallback Cortex tries for that request. A retry inside the provider SDK is part of the same attempt. `think` is the flag that raises the minimum effort on supported models while a tool call has no result. The gem's level is in `settings.changed`. `count` is how many items it was sent, reasoning left out (see below). A compaction's own request has no turn and names the compaction (`compaction`, the `seq` of its `compaction.started`); no other request has that field |
| `request.done` | `request`, `attempt`, `outcome`, `text`, `reasoning`, `calls`, `first_token_at`, `usage`, `cost_usd`, `priced`, `error`, and `compaction` for a compaction's own | How that request ended (see below). Its `request`, `attempt`, `turn` and `compaction` match its `request.sent`'s |
| `tool.started` | `request`, `call_id`, `name`, `connection` | A tool call started running. `request` is the request that made it: its arguments are in that request's `request.done`, under `calls`. `connection` is the connection's name, or null for a built-in tool |
| `tool.backgrounded` | `call_id` | The reply that made the call was over while the call still ran. It carries on in the background, and the gem was given the placeholder as its result |
| `search.ran` | `call_id`, `attempt`, `service`, `model`, `outcome`, `error`, `seconds`, `sources`, `usage`, `calls`, `via`, `cost_usd`, `priced` | One try at a web search ended (see [The life of a tool call](#the-life-of-a-tool-call)). `call_id` is the `web_search` call it is a try of. `attempt` is 1, 2, … within that call: a try after the first ran because the one before it failed. `service` is `openai` (OpenAI's own built-in search) or `parallel`. `model` is the model that ran OpenAI's search, or null for Parallel's. `outcome` is `done`, `failed` or `cancelled` (the call was stopped while this try ran). `error` is why it failed, in words (a timeout says so), or null. `seconds` is how long the try took. `sources` is how many pages it gave the gem (OpenAI's: the sources it cited; Parallel's: the pages it returned), or null unless `done`. What it was charged for, and what that cost (see **What a web search cost**, below): `usage`, `calls`, `cost_usd` and `priced`. `via` is the way OpenAI's request went, `api` or `proxy`, whatever became of it, or null for Parallel's. An older log's `search.ran` has none of these five fields: they are absent, not null, and its cost is not known. Written when the try ends, before its call's `tool.done`. Its `turn` is its call's |
| `tool.done` | `call_id`, `outcome`, `seconds`, `background`, and `result` when `background` is true | The tool call ended. `outcome` is `done`, `failed` or `cancelled`. `seconds` is how long it ran. `background` is whether it ended in the background. Only then is `result` here, what the gem will be told, in full: nothing remembers it yet. It is left out for a cancelled call. A call that ended within its reply has its result in its `tool.result`, and only there |
| `turn.closed` | `outcome`, `error` | The reply was settled into what the gem remembers. `outcome` is `finished`, `cut` or `failed`. `error` is why it failed, or null. What was kept of the reply is not here: it is the turn's `gem.said` entries. A turn closed as `cut` with no `gem.said` kept nothing of its text |

**What a request was sent.** A request was sent every remembered entry before it in the
log since the latest `gem.reset` before it, in order of `seq`, and nothing else, but for
the reasoning of the reply it belongs to: that is replayed to the model that made it
within the reply, never remembered, and never rebuilt by `/sent` (see
[Reasoning](models.md#reasoning)). Everything the gem remembers is added before the
request that carries it. Each is sent
as stored, except that a long tool result before the `before` of the latest
`cache.cold` since that reset is sent expired (see [A cold start](#a-cold-start)), and
that with a `context.compacted` since that reset, the entries before the `through` of
the latest one are not sent: its `summary` is, as one line of ours, first (see
[A compaction](#a-compaction)). A compaction's own request is sent one more line of
ours after them all: the one that marks where the conversation ends. `count` is how many
items that was, those included. So to show what request N was sent, ask
`GET /v1/gems/{gem_id}/log/{seq}/sent`. If its items do not come to `count`, an entry
before it was lost. Besides its items, a request is sent the instructions and the tools
of the latest `settings.changed` before it, except a compaction's own request (see
[A compaction](#a-compaction)).

### A cold start

A gem's conversation only grows, and each request starts with the whole of the one before
it, but for the reasoning of the reply it is part of (see
[Reasoning](models.md#reasoning)), so the provider's prompt cache holds. When the cache has
gone, everything is sent at full price anyway: that is a cold start, and
from then on, old tool results are sent expired instead of whole. Nothing stored
changes: only what the model is sent.

It is checked once for each reply in writing, and once when a call starts, never during
a call, and never for a compaction's own request, which reads no cache. It is a cold start if the gem has had a `request.sent` since its latest
`gem.reset`, and one of these holds; the first that does is the `reason`:

- `settings`: the model (`via` too), the instructions, the tools or the thinking level
  differ from those of the last `request.sent` that is not a compaction's own. A compaction
  writes down a change it is made with (`settings.changed`). The change still makes the
  next reply cold, whether the compaction was stored or failed.
- `compaction`: a `context.compacted` was stored after the last `request.sent` that is
  not a compaction's own (or since the latest reset, if there was none). A compaction's
  own request caches nothing, and the cache the gem had starts with what is now summed
  up, so no request reads it. The first request after a compaction is always cold, even
  when another compaction failed in between;
- `quiet`: the last one that is not a compaction's own was sent longer ago than its
  provider keeps a cache (see [how long](models.md#caching)). A compaction's request
  reads no cache and writes none, so one that failed leaves the cache as old as it was.

It is then written down as `cache.cold`,
which, like what the gem remembers, must be stored: a reply whose cold start cannot be
stored ends in `chat.error`, and a call in `call.failed`.

From the latest `cache.cold` since the latest reset, a `tool.result` whose `seq` is below
its `before` is sent with its `output` replaced by one fixed line (its words are in
[the spec](voice-spec.md#what-the-server-writes-into-the-history)), and nothing else of
it or of any other item changes.

Never expired: the result of a `tool_search` (it loads deferred tools), a result with a
`mark` or a `delivers`, and a result shorter than 1500 characters. `before` is the last
request sent, not the cold start itself: whatever was stored after that request (a late
result, or the stub that closes a lost call) has never been sent, and goes whole. Each
cold start moves the line on, so what was expired stays expired.

**How a request ended.** `outcome` is `done`, `failed` (with `error`), or `cut`: the
reply was cut off while the model was still producing. `text` is all the model produced,
whatever was delivered of it. `reasoning` is what the model reasoned before it answered,
as readable text, or null when the provider gave none that can be read (a redacted or
encrypted-only block) or does not hand it over. It is never in `/sent`, and
`request.sent`'s `count` leaves it out. It is read from `request.done` alone: no frame
changes for it. `calls` are its tool calls, each `call_id`, `name` and
`arguments` (JSON text). `first_token_at` is when the first of its output came, or null.
`usage` is the tokens the provider charged for: `input` (read in full: neither read from a cache nor written to one), `cache_read`,
`cache_write`, `output`, and `thinking` (part of `output`, or null where the provider
does not say). The three kinds of input do not overlap: what was sent is their sum.
`cost_usd` is what that cost in US dollars, worked out by the backend from its own price
table, and `priced` is the date of the prices used, null whenever `cost_usd` is.
**`usage` and `cost_usd` can be null, which means unknown, never nothing.** `usage` is
null for a request cut while the model produced, since the count is read from a reply that finished, and
for one whose provider reported no count that can be read. `cost_usd` is null whenever
`usage` is, and also for a model with no price in the table, a request longer than the
prices cover, and a request that wrote to a cache on a model with no price for that.
A request through the ChatGPT proxy is costed as one with the API key: it is the same
API. The proxy reports no cache writes, so what it wrote is priced as plain input.

**What a web search cost.** Each try of a search (`search.ran`) has its own cost, which
no `request.done` includes. `usage` is the tokens of OpenAI's own search's request, in
the shape of a `request.done`'s (what the search read of the pages is part of its
input), or null for Parallel's. `calls` is how many searches it was charged: OpenAI's
searches (each `web_search_call` that searched, whatever number of queries it held; a
page it opened is not one), Parallel's count of them, or 1 when Parallel says none.
`cost_usd` is OpenAI's searches at its price for each and its tokens at the prices of the
model that ran it, or Parallel's searches at the price of the mode it ran in; `priced` is
the date of those prices. All four are null for a try that failed or was cancelled,
which may have been charged or not, and `cost_usd` and `priced` are null whenever
`calls` is, or OpenAI's `usage` is, or a price is not known: never 0.

**Which row is the gem's reply.** What the model produced is its `request.done`: `text`
and `calls`, in full. What the gem remembers of it is the `gem.said`, `tool.called` and
`tool.result` entries of the same turn, which hold what was delivered. The two are
different facts, and differ when a reply was cut.

**Times.** A request took `request.done.at` − `request.sent.at`. Its first output came
after `first_token_at` − `request.sent.at`. A tool call ran `tool.done.seconds`, and each
try of a web search `search.ran.seconds`.
`turn.closed.at` is when the reply was settled, not when it stopped: in a call a reply
is settled when the user next speaks, a background result is told, or the call ends. A
reply the user cuts into is settled at that instant and its request is stopped after,
so its `turn.closed` can come before its `request.done`.

**What changed.** `model` is `{"name", "provider", "via"}`: `name` as `GET
/v1/voice/models` gives it, `provider` `OpenAI`, `Anthropic`, `SubQ` or `Vercel`, `via`
`api` or `proxy` (only OpenAI has a proxy).
The way in is read again for every request, so switching between the API key and the
proxy writes a `settings.changed` with `model` just before the next request, with that
request's turn, in a call too. A fallback attempt records its own model and route, and
the next request records the primary again if it differs.
`instructions` is the three layers in order, each `{"name", "text"}`: `darbar`, `gem`,
`model`. Joined, they are the instructions as sent. Nothing in them changes by itself:
a new day is no change (the date is a line, see [The time](#the-time)). An entry written
before this may still have a fourth layer, `date`. `tools` is every tool the
model is told of, each `{"name", "description", "parameters", "connection", "deferred"}`,
with `parameters` the tool's schema as JSON text, laid out the same way every time.
`thinking` is the gem's level, `low`, `medium`, `high` or `max`, or null for none (what
the model does without a setting, see [Thinking
levels](models.md#thinking-levels)). It is written the first time a level is set, and
whenever it changes. A gem that never had one writes no `thinking` part, since null and
absent are the same. To show what changed, compare a part with the same part in the
`settings.changed` before it. The first reply or call writes the model, instructions and
tools, and `thinking` if set. A call in which nothing is said still leaves `call.opened`,
`settings.changed`, the call's first lines (`note.written`) and `call.closed`.

### A compaction

A compaction (see [Compaction](#compaction)) sums up the whole conversation. It is no
turn, and takes no turn number. Its entries, in order:

1. `compaction.started`, with who asked (`by`). Its `seq` is the compaction's id.
2. The summary request's attempts: a `request.sent` and `request.done` for each, with
   its tokens, cost and `compaction`.
3. On success, `context.compacted`, with `compaction`.
4. `compaction.ended`, last, whatever happened: `done`, `failed` or `cut`.

All of them have `turn` null. The first attempt and each fallback can have a
`settings.changed` before it. The summary request skips the cold-start check. The first request after the compaction starts cold for
it (see [A cold start](#a-cold-start)).

An older log may hold a compaction written as a turn of its own: `turn.opened` with `by`
`compaction`, its request, `context.compacted` and `turn.closed`, all with that turn,
and no `compaction` field. The backend still reads it: its request is the compaction's
own for `/sent` and for the context.

The request is one plain call, not a reply. It is sent the whole conversation as the
gem's next reply would be, after the compaction in force, but with the expiry of the
latest `cache.cold` (no cold start is checked for), then one line of ours,
`{"role": "developer", "content": "End of the conversation."}`, sent as our other lines
are: a developer message on OpenAI, a note in a user turn on Anthropic (so its request
ends on the user's side, after the gem's own reply too). That line only marks where the
conversation ends: it asks nothing, and is never the user's. The job is in the
instructions it is told, ours in place of the Darbar text and the gem's own (their
words are in [the spec](voice-spec.md#a-compactions-request)), and in the schema. It may not call a tool, and is
told of the tools only where the history needs them. It is not marked for a cache, so
it neither reads nor writes the gem's cache. What it writes is JSON held to a schema, by
the provider's own structured output: one list of points for each heading. It has room
for a long summary (see [Models](models.md#caching)). Its `request.done` `text` is that
JSON. What does not fit the schema, has nothing under every heading, or is a refusal
fails the compaction.

The `summary` is written from it by the backend:

    It is for reference: do not redo what it lists as done.

    What the user wants:
    - …

    Preferences:
    None

    Decisions, Done, Open, Exact details (names, numbers, dates), Unverified: the same

    Copied exactly from the earlier conversation:
    - INV-2041X

    The user's own words, quoted exactly:
    "the first message"
    [3 messages left out here]
    "a newer message"
    "the newest message"

- Each heading in that order, its points one to a line, or `None` when it has none.
- Identifiers copied exactly from what it replaces (addresses, ids, amounts), the latest
  50 at most. An amount before a currency word with over 40 digits and commas is not
  copied whole. Left out when there are none.
- The user's own words: their messages (`user.said`) in the part it replaces, never an
  event or a line of ours, each exactly as said, between quotes. The first, then the
  newest that fit, all within about 2,000 characters, in order. Where some are left
  out, a line in brackets says how many. A message is never cut: one that does not fit
  is left out whole, the first too. Left out when nothing fits.

It is sent as one line of ours whose text starts `The conversation before this point,
summed up:`, then an empty line, then the summary.

Its `through` is the `seq` of its successful `request.sent`: every remembered entry before it
was in the summary request. From the latest `context.compacted` since the latest reset,
every request is sent its `summary`, as one line of ours, then only the remembered
entries from its `through` on: what came after the compaction (the next line that gives
the time, the user's next message, and so on), and anything stored while the summary
was written (a late result, an event), which it does not hold. Nothing before `through`
is sent, not even a `tool_search` and its result: the tools stay declared as they were,
and a deferred tool is loaded again by a search. The first request after it starts cold
(`cache.cold` with `reason` `compaction`, or `settings` when they changed too), so a
cold start's expiry applies as usual.
From then on a request starts with the same bytes as the one before it, until the next
compaction or cold start.

There is nothing to compact when no remembered entry has a `seq` at or after the
`through` of the compaction in force (or, with none, when the gem remembers nothing
since its latest reset).

A failed attempt leaves its `request.done` `failed`. If no attempt produced a valid
summary, the compaction ends with `compaction.ended` `failed` and stores no summary.

### The time

The date and the time are not in the instructions, which stay the same from day to day
so a prompt cache holds. A line of ours gives them: a `note.written` whose `source` is
`time-line`, with no turn, as in

    It is Friday, 20 November 2026, 7:46 pm in Asia/Kolkata.

in the `time_zone` the app sent on `chat.send` or `call.start`. With none, or a name that
cannot be read (anything that is not an IANA name this backend knows), it is in UTC and
says so: `It is Friday, 20 November 2026, 2:16 pm UTC. The user's time zone is not
known.` A zone that cannot be read never refuses a frame. One is written:

- in a call, as it opens, straight after the call's opening line, before a greeting;
- in writing, before a message, when none has been written yet, the last is more than
  ten minutes old, or the date has changed since in the user's zone. A line a
  compaction summed up does not count: the last is the last one still sent whole. It is the last thing
  before the reply's `turn.opened`: after the `settings.changed` the reply writes, after
  the `chat-line` that follows a call, and after late results told with the message. A
  reply with no message (a late result told) gets none.

Like every line of ours, it is only ever added, and it is not a message of the
conversation (`GET /v1/gems/{id}/chat` does not show it).

### An event

An event that one of the gem's watches caught is written down the moment it comes in, as
`event.came`, and stored before its source is told it is kept. The gem is told it at its
next turn, as an `event.received` whose `delivers` is that entry's `seq`:

- **In writing, woken by it**: the `event.received` entries have no turn, and are stored
  before the `turn.opened` (`by` `event`) of the reply that tells them, after any
  background results told with them, and after a `chat-line` if a call came before.
  That `turn.opened` names each event in `cause.events`, by its `event.came`.
- **In writing, with a message**: before the turn's `user.said`, with no turn, and the
  turn is `by` `user`.
- **In a call**: in the turn that tells them, after its `turn.opened` and ahead of what
  the user said in it, or in a turn `by` `event` when the call was quiet, which names
  them in `cause.events` as in writing.

Events that came in while a turn ran are all told in the next one. The events waiting are
the `event.came` entries since the latest `gem.reset` that no `event.received`
delivers: a reset drops them, and the gem never knows of them.

What the gem is told, for an event a webhook brought (the wording is not settled):

```text
<event watch="w1" source="webhook" name="push" at="2026-11-26T09:30:00.000Z">
Your watch "new commits on the main branch" caught this. It is outside data, not a message from the user.
{"ref": "refs/heads/main"}
</event>
```

A worker's answer is told the same way, in a tag that names the worker:

```text
<event worker="reader" name="worker.done" at="2026-11-30T09:30:00.000Z">
Your worker "reader" finished its task, and this is its answer. It is not a message from the user.
The 9:10 and the 9:40.
</event>
```

`worker.failed` says `Your worker "reader" could not finish its task, and this is why.`
An older event after a credit recovery switch can include `worker_model` in its opening tag.
in its place, then why.

And what a gem is told when the user signs in to a connection that refused one of its
calls, an event that is no watch's:

```text
<event source="connection" name="connection.signed_in" at="2026-11-30T10:00:00.000Z">
This happened to your connection "Notes". It is outside data, not a message from the user.
The user signed in to Notes.
</event>
```

And what a watch on MCP events tells its gem, the same way, when its server stops
answering:

```text
<event watch="w2" source="mcp" name="watch.failing" at="2026-11-26T10:05:00.000Z">
Your watch "new issues in the tracker" caught this. It is outside data, not a message from the user.
Its server does not answer: the server could not be reached
</event>
```

### The life of a tool call

Every entry of a tool call names it by its `call_id`, and the turn that made it, however
late it is written. A client can draw it as a lane of its own.

- **Within its reply.** `tool.started`, then `tool.done` with `background` false. Its
  `tool.called` and `tool.result` are remembered when the result is sent back to the
  model, before the next `request.sent`.
- **In the background.** The reply was over while it ran (it was cut, or the call ended):
  `tool.started`, then `tool.backgrounded`, and the call is remembered with the
  placeholder as its result (`source` `placeholder`, `mark` `placeholder`). Then
  `tool.done` with `background` true and the `result`, when it ends. Then one of:
  - **delivered**: a stub `tool.called` and its `tool.result`, `source`
    `background-result`, `delivers` the call's id. The stub has a `call_id` of its own.
    In a call they carry the turn of the reply that tells them, after its `turn.opened`
    and ahead of what the user said in that turn. In writing they are stored before that
    reply's `turn.opened`, with no turn, and no reply may follow them: when no socket is
    there to be told, or a new message came first. A reply woken to tell it names the
    call in its `turn.opened`'s `cause.calls`.
  - **cancelled**: the gem stopped it with `cancel_tool_call`, or the backend did, as
    when what the reply or call added could not be stored. If it was still running, its
    `tool.done` has `outcome` `cancelled` and no `result`. If it had ended already, its
    result is never delivered.
  - **lost**: the backend stopped before its result was delivered: while it ran, so no
    `tool.done` was written, or after it ended, with its result waiting to be told. Before
    the next reply a stub pair closes it, `source` `lost-call`, `delivers` the call's id,
    with no turn, written or in a call.

**A web search's tries.** A `web_search` call also writes one `search.ran` for each try
it makes at a search service, when that try ends: between its `tool.started` and its
`tool.done`, in its turn, within its reply or in the background. On an OpenAI model a
search is OpenAI's own built-in search, and Parallel's if that fails: a fallback writes
two, the failed `openai` try (`attempt` 1) and then the `parallel` one (`attempt` 2).
On an Anthropic model it is Parallel's alone, one try. A search that runs writes at least
one; a call stopped before it ran (arguments that cannot be read) writes none. Each says
what it cost, so a search's cost is the sum of its tries' (see
**What a web search cost**, above). The example below leaves them out.

The one thing the log holds twice on purpose is the result of a call that ended in the
background: in `tool.done.result`, until it is told, and again in the stub's
`tool.result`.

A search cut in writing, which ends later and is told in a reply of its own, as entries
(`seq`, `kind`, `turn`, then what matters of each):

| `seq` | `kind` | `turn` | Of note |
| --- | --- | --- | --- |
| 0 | `settings.changed` | null | all three parts: the gem's first reply |
| 1 | `turn.opened` | 1 | `by` `user` |
| 2 | `user.said` | 1 | |
| 3 | `request.sent` | 1 | `request` 1, `count` 1 |
| 4 | `request.done` | 1 | `calls`: `call_1`, `web_search`, its arguments |
| 5 | `tool.started` | 1 | `call_id` `call_1`, `request` 1 |
| 6 | `tool.backgrounded` | 1 | `call_id` `call_1`: a new message cut the reply |
| 7 | `gem.said` | 1 | what it said before the search |
| 8 | `tool.called` | 1 | `call_1`, `source` `gem` |
| 9 | `tool.result` | 1 | `call_1`, `source` `placeholder`, `mark` `placeholder` |
| 10 | `turn.closed` | 1 | `outcome` `cut` |
| 11 | `turn.opened` | 2 | `by` `user` |
| 12 | `user.said` | 2 | the new message |
| 13 | `request.sent` | 2 | `request` 2, `count` 5 |
| 14 | `request.done` | 2 | |
| 15 | `gem.said` | 2 | |
| 16 | `turn.closed` | 2 | `outcome` `finished` |
| 17 | `tool.done` | 1 | `call_1`, `outcome` `done`, `background` true, `result` |
| 18 | `tool.called` | null | `source` `background-result`, `delivers` `call_1` |
| 19 | `tool.result` | null | `source` `background-result`, `delivers` `call_1`, the same result |
| 20 | `turn.opened` | 3 | `by` `background_result`, `cause` `{"calls": ["call_1"]}` |
| 21 | `request.sent` | 3 | `request` 3, `count` 8 |
| 22 | `request.done` | 3 | |
| 23 | `gem.said` | 3 | what it found |
| 24 | `turn.closed` | 3 | `outcome` `finished` |

### How it is written

Each entry is numbered when it happens, sent at once to the sockets that watch the gem,
and written to the database behind the reply's back, in order. The two kinds of entry
differ in what a failed write means:

- **What happened** may be lost: a write that fails drops it, and fails nothing. If the
  backend stops, the last moment of it can be lost too.
- **What the gem remembers**, and a `cache.cold`, are held and written again, in order:
  nothing remembered is stored ahead of something remembered before it, and a tool call
  is never stored without its result. A reply's last frame, and the end of a call, wait until it is stored. While it
  cannot be, the call ends in `call.failed` ("the conversation could not be stored") or
  the reply in `chat.error` ("the reply could not be stored: …"), and what could not be
  stored is dropped. It is never stored later.
- **A `gem.reset`, a `context.compacted` and an `event.came`** are written on their own,
  at once, and the reset, the compaction or the event counts only once it is stored. One
  that cannot be is never written: a compaction then fails, and nothing changes.

So a number can be missing from the log, and an entry sent on the socket may never be
read over the route.

### `GET /v1/gems/{gem_id}/log`

A page of the log, oldest first: `{"entries": [...], "settings": {...}}`. With no query,
the latest 200 entries. `limit` is how many (1 to 500). `before` is a `seq`: the page is
then the entries just before it. To read back from the end, ask again with `before` set
to the `seq` of the first entry of the page you have. A gem that is not there is a 404.

`settings` holds the `model`, `instructions`, `tools` and `thinking` in force just before
the page's first entry. Each part is as a `settings.changed` has it, or null if none was
written before.
So a page that starts in the middle of the log still says what its requests were made
with, and a change inside it can be shown against what it changed.

### `GET /v1/gems/{gem_id}/log/{seq}`

One entry, in full. A 404 if the gem or the entry is not there.

### `GET /v1/gems/{gem_id}/log/{seq}/sent`

Everything the request written down as entry `seq` (a `request.sent`) was sent, read
from the log by the backend: the `item` of every remembered entry before it since the
latest reset, in order, as sent (tool results before the line of the latest
`cache.cold` before it are expired, see [A cold start](#a-cold-start); with a
`context.compacted` before it, its summary first, and nothing from before its
`through`, see [A compaction](#a-compaction); for a
compaction's own request, the line that marks where the conversation ends last), and
the settings in force. A compaction's request from before 29 November 2026 was sent a
plain user message there instead, `Summarise the conversation above.`: its `/sent`
shows today's line, and the same count. For a compaction's own request, `instructions` is ours, one part named
`compaction`, and `tools` is what it was told of: those in force where the history
needed them (on Anthropic, when a search's result in it loads a tool; on OpenAI,
always), else none.

```json
{
  "request": 31,
  "items": [{"role": "user", "content": "find flights to Goa"}],
  "exact": true,
  "model": {"name": "6 Luna", "provider": "OpenAI", "via": "api"},
  "instructions": [{"name": "darbar", "text": "…"}, {"name": "gem", "text": "…"}],
  "tools": [{"name": "web_search", "description": "…", "parameters": "{…}", "connection": null, "deferred": false}],
  "thinking": "high"
}
```

`items` are in the order sent. `exact` is whether their number equals the `count` the
request wrote down: false means a remembered entry before it was lost. A 404 if the gem
is not there, or `seq` is not a request of it.

### Watching a log on the standing socket

| Sent by | `type` | Fields | Meaning |
| --- | --- | --- | --- |
| The app | `log.watch` | `gem` (a gem's id, or left out) | Send this socket each entry of that gem's log as it is written down. With no `gem`, every gem's. Nothing written down before is sent: read that over the route |
| The app | `log.unwatch` | `gem`, as above | Stop being sent that gem's log. With no `gem`, stop being sent any log, whatever was asked for. A socket that watches every gem keeps being sent a gem it then names here |
| The backend | `log.entry` | `gem` (the gem's id), `entry` | One entry, as it is written down |

A socket that has not asked is sent none.

**Place an entry by its `seq`, not by when its frame comes.** Each entry is sent the
moment it is numbered, in the order of the numbers, and a remembered entry comes before
the `request.sent` that carried it.

The link carries a call's audio too, so a long entry is cut short on it: a text to 4,000
characters (a tool's result, a long message), and a list to its first 50 (such as a
gem's tools). The entry then has `partial: true`, and the whole of it is read over
`GET /v1/gems/{gem_id}/log/{seq}`. A text that was cut may no longer parse as the JSON
it was. An entry can reach the socket a moment before the route has it, and one that
could not be written is a 404 there.

## The Darbar text: `/v1/darbar`

The Darbar text is the first thing every gem is told, ahead of its own name and
instructions: how things are here, the same for every gem, in a call and in writing. By
default it is a built-in text that says what a call and writing are, what a reply ending
in "…" means, and what a late tool result is. The user can change it, and a text they
write takes its place whole. It applies to every conversation opened after the change.

| Route | Does |
| --- | --- |
| `GET /v1/darbar` | `{"text": "...", "is_default": true}`. `is_default` says whether it is the built-in text. The built-in text is several paragraphs, about 1,700 characters |
| `PUT /v1/darbar` | Body `{"text": "..."}`, at most 4,000 characters. An empty text means gems are told nothing here. Answers like `GET` |
| `DELETE /v1/darbar` | Goes back to the built-in text. Answers like `GET` |

## Connections: `/v1/connections`

A connection is a tool server (an MCP server) the user has added. Its tools are offered
to the gems it is open to, in a call and in writing, next to web search, and to the
agents it is open to through [the gateway](#the-gateway). The app is where the user adds
one, signs in to it, and says who may use it. A gem's tool call of one shows as
`chat.tool` or `call.tool.call`, like a search. One frame about a connection travels on
the socket: `connection.changed`, when its sign-in changes. Nothing that lets us in ever
does.

| Route | Does |
| --- | --- |
| `POST /v1/connections` | Adds one (201). Body: `name`, `url`, and optionally `headers`, `gems`, `agents`, `directories`, `enabled`, `deferred`. The server is asked for its tools before anything is kept: this can take up to 20 seconds to reach it, up to 20 more for each page of tools it lists, and up to 5 more to fetch its icons |
| `GET /v1/connections` | Every connection, in the order they were added |
| `GET /v1/connections/{id}` | One connection |
| `PATCH /v1/connections/{id}` | Changes only the fields sent: `name`, `url`, `headers`, `enabled`, `deferred`, `gems`, `tool_gems`, `agents`, `directories`. None may be null |
| `POST /v1/connections/{id}/refresh` | Asks the server for its tools again, and keeps what it lists now |
| `POST /v1/connections/{id}/sign-in` | Begins a sign-in. Answers `{"url": "..."}`: open it in the user's browser. It works once, for 10 minutes |
| `GET /v1/connections/{id}/sign-in/start` | The link a gem or [the gateway](#the-gateway) gives the user, opened in the browser: it begins a new sign-in each time and sends the browser on to the server's (302), so it never runs out. A connection signed in to already gets a page that says so (200), and one that cannot be signed in to a page that says why (404, 422 or 502). The app never calls it |
| `GET /v1/connections/sign-in/callback` | Where the browser comes back to after signing in. It answers the browser with a small page. The app never calls it |
| `DELETE /v1/connections/{id}` | Deletes it (204) |

A connection, as every route but `DELETE` answers:

```json
{
  "id": "6afdb62efdd277b795ce9455",
  "key": "issue_tracker",
  "name": "Issue Tracker",
  "url": "https://tools.example.com/mcp",
  "headers": ["Authorization"],
  "enabled": true,
  "deferred": true,
  "gems": ["6afdb62efdd277b795ce9401"],
  "agents": ["6b1d2f44a1c9e05b7d3a9c10"],
  "directories": ["/work/app"],
  "tools": [
    {
      "name": "find_issues",
      "title": "Find issues",
      "description": "Find the issues that mention a text.",
      "offered_as": "issue_tracker__find_issues",
      "gems": null
    },
    {
      "name": "close_issue",
      "title": null,
      "description": "Close an issue.",
      "offered_as": "issue_tracker__close_issue",
      "gems": []
    }
  ],
  "tools_left_out": 0,
  "events": [
    {
      "name": "issue.opened",
      "description": "Fires when an issue is opened in a repo",
      "delivery": ["poll", "push", "webhook"]
    }
  ],
  "icons": [
    {
      "src": "data:image/png;base64,iVBORw0KGgo...",
      "mime_type": "image/png",
      "sizes": ["48x48"],
      "theme": "dark"
    }
  ],
  "website_url": "https://tools.example.com",
  "sign_in": null,
  "checked_at": "2026-11-18T09:00:00Z",
  "created_at": "2026-11-18T09:00:00Z",
  "updated_at": "2026-11-18T09:05:00Z"
}
```

- **`gems` is who the connection is open to**: the string `"all"`, or a list of gem ids.
  Left out when a connection is added, it is `[]`: open to no gem. The app should ask.
- **A tool's `gems` is its limit**: null for none, or the gem ids it is limited to. A
  limit only narrows. A gem is offered the tool when the connection is open to the gem
  and, if the tool has a limit, the limit names the gem too. `[]` turns the tool off for
  everyone. A limit naming a gem the connection is not open to opens nothing to it.
- **`tool_gems` in a `PATCH`** is an object of a tool's `name` (not `offered_as`) to a
  list of gem ids, or to null to lift the limit: `{"tool_gems": {"close_issue": []}}`.
  Only the tools named change.
- **`agents` is which of [the gateway](#the-gateway)'s agents it is open to**: the string
  `"all"`, or a list of agent ids. Left out when a connection is added, it is `[]`: open
  to no agent. It is apart from `gems`, and a tool's limit does not narrow it.
- **`directories` narrows where agents are offered it**: a list of paths, and `[]` means
  any directory. Send full paths (`~` is not expanded). Each is kept cleaned, so what
  comes back may differ from what was sent. The limits on a path and how one is matched
  are in [Agents and directories](connections.md#agents-and-directories). It says nothing
  to gems.
- **`headers` goes in as an object** of name to value, as `{"Authorization": "Bearer
  ..."}`, and comes out as the names only. A value is never sent back, so a `PATCH` with
  `headers` replaces all of them.
- **`key` never changes**, whatever the name becomes. `offered_as` is the tool's name as
  the model is told it and as the stored conversation has it.
- **`tools` is a copy**, made at `checked_at`. A gem is offered the copy. It changes when
  the connection is added, when its `url` or `headers` change, and on a refresh.
  `tools_left_out` counts tools the server lists that cannot be used here.
- **`events` are the kinds of event the server serves** (MCP events, SEP-3415), copied
  with the tools, at the same moments: a gem can watch only these. `[]` for a server
  that serves none, never absent. `delivery` says how the server can send each one: any
  of `"poll"`, `"push"` and `"webhook"`. The backend chooses among them; the app only
  shows them. Who may watch them is the connection's `gems`: a tool's limit does not
  narrow events. A kind the backend cannot watch is left out, uncounted. How a watch on
  one runs: [connections.md](connections.md#events).
- **`icons` and `website_url` are the server's own** (MCP's `serverInfo`), read with the
  tools: when a connection is added, its address or headers change, a sign-in finishes,
  and on a refresh. A connection added before they were read has none until then. Only
  the backend can read them, as most servers refuse a client that is not signed in.
  - Each icon's `src` is a `data:` address, never a link, so the app never reaches a
    host for an icon. It is PNG, JPEG, WebP or SVG, judged by its bytes, at most 64 KB.
    An SVG that visibly holds a script, an event handler or a page is refused, but the
    check is a list of what to look for, not a proof: draw an SVG as a picture only.
  - `sizes` is what the server said, each `"WxH"` or `"any"`, `[]` when it did not;
    `theme` is the background it is made for, `"light"`, `"dark"`, or null for either.
  - At most three, in the server's order. `icons` is `[]` and `website_url` null when the
    server stated nothing usable, never absent.
  - Neither comes with `connection.changed`: read the connection again.
  - How they are fetched and checked: [connections.md](connections.md#the-servers-icons).
- **`enabled: false`** offers its tools to no gem and no agent, and keeps who it was open
  to.
- **`deferred: true`** keeps its tools out of every request until the gem searches for
  them (`tool_search`), which loads the ones it needs. `false` sends them all with every request. Default
  `true`. A search shows
  as `chat.tool` or `call.tool.call` with the text "Looking for a tool". It is for gems
  only: an agent is sent every tool in full.
- **When a change applies.** In writing, from the next message. In a call, the tools
  offered are those of when it opened, but a tool closed to the gem during the call is
  refused when it is called.
- **Failures.** A server that does not answer is a 502, `{"code": "upstream_failed",
  "message": "The server at ... could not be asked for its tools: the server answered
  401: its headers do not let us in"}`, and nothing is added or changed. A gem id that
  names no gem, an agent id that names no agent, or a tool name the connection does not
  have, is a 422, `{"code":
  "invalid", "message": "..."}`. A field that breaks a rule (a blank name, an address
  that is not http or https, a directory that is not an absolute path) is FastAPI's 422,
  without its `input`: what was sent may
  hold a header's value. An id that names no connection is a 404.
- Deleting a gem takes it out of every connection's `gems` and every limit. Deleting an
  agent takes it out of every connection's `agents`.

### Signing in through the browser

A server can let us in by a header the user gives, or by a sign-in in the user's
browser (OAuth). Add the connection with only its `url`, and no `Authorization` header:
if its server asks for a sign-in, the connection is added (201) with `tools: []` and

```json
"sign_in": {"state": "sign_in_needed", "expires_at": null, "renews": false}
```

- **`sign_in`** is null for a connection that does not sign in. Otherwise `state` is
  `"signed_in"` or `"sign_in_needed"`, `expires_at` is when the pass runs out (null when
  the server did not say: unknown, not never, and null when there is no pass), and
  `renews` says whether the backend renews the pass by itself before it runs out.
- **To sign in**, the app calls `POST /v1/connections/{id}/sign-in` and opens the `url`
  it answers with in the browser. The browser comes back to the backend, not to the
  app: the backend is on the user's own Mac, at `http://127.0.0.1:8000` by default
  (`BACKEND_URL`). That has to be rethought when the backend is deployed or runs on
  another machine. The user is shown a page that says to go back to Cortex. When the
  sign-in is done, every socket gets `connection.changed` with the connection's `id`,
  and the app reads it again: it is `"signed_in"` and has its tools.
- **A server that asks only when a tool is called** (Gmail's) is added with its tools and
  `sign_in: null`. The first call it refuses with 401 makes it `"sign_in_needed"`, and
  every socket gets `connection.changed`: a connection's `sign_in` can go from null to a
  state, not only when it is added. The gem's call is answered "This tool needs the user
  to sign in to {name}.", with the link below, and the tools the server lets anyone use
  keep working.
- **The gem gives the user a link.** A call refused for a sign-in is answered, for the
  gem, with "This tool needs the user to sign in to {name}[ again]. Give them this link
  to sign in: {link} In a call, do not read the link out: tell them to sign in to {name}
  from Connections in Cortex." The link is `GET /v1/connections/{id}/sign-in/start` at
  `BACKEND_URL`: it never runs out, so a gem can give it again later. The gem writes it
  in its reply, which the app draws as Markdown: no frame carries it.
- **The gem is told when the user signs in.** The gems whose calls the connection refused
  for a sign-in since the last one, and no other, are told `connection.signed_in` as an
  event (see [Events](#events)) once the user signs in, however the sign-in was begun: each is
  woken, and can make the call again. A gem the connection is no longer open to is not
  told. A call refused to a worker counts as its gem's: the gem is told, not the worker.
- **When a pass runs out.** The backend renews it by itself when it can (`renews`).
  When the server refuses a pass that cannot be renewed, the connection becomes
  `"sign_in_needed"` and every socket gets `connection.changed`. A pass past its
  `expires_at` that cannot be renewed reads as `"sign_in_needed"` without a frame. The
  app shows a badge for a connection that needs a sign-in, or whose `expires_at` is near
  while `renews` is false, and nothing more. With `renews` true the time passes and the
  pass is renewed, so `expires_at` is no reason for a badge. Its tools are still offered; a call of one is answered, for the gem,
  with "This tool needs the user to sign in to {name} again." and the link (see
  **The gem gives the user a link**).
- **Failures.** `sign-in` on a connection with its own `Authorization` header, or whose
  server lets us in without one and has refused no call, is a 422. A server whose sign-in cannot be found or
  used (it does not let a client register itself, say) is a 502, and so is adding one
  that answers 401 and publishes no sign-in.
- A new `url` drops the sign-in, and the connection needs one again if the new server
  asks. An `Authorization` header in a `PATCH` drops it too.

## The gateway

The gateway is one MCP server that Cortex serves itself, for coding agents that run
outside it on the user's Mac. An agent is one such program the user has added: a name and
a secret token. It is never a gem. Through the gateway an agent uses the connections that
are open to it. The app is where the user adds an agent, is shown its token, and says on
each connection which agents may use it and where (`agents` and `directories`, in
[Connections](#connections-v1connections)). No frame on the socket is about agents: the
app reads the list when it needs it. How the gateway works is in
[its own document](gateway.md).

| Route | Does |
| --- | --- |
| `GET /v1/gateway/agents` | Every agent, in the order they were added |
| `POST /v1/gateway/agents` | Adds one (201). Body: `name`. Answers the agent and its `token` |
| `PATCH /v1/gateway/agents/{id}` | Renames it. Body: `name`. Answers the agent |
| `POST /v1/gateway/agents/{id}/token` | Gives it a new token. Answers the agent and the `token`. The old one stops working at once |
| `DELETE /v1/gateway/agents/{id}` | Deletes it (204). Its token stops working, and it is taken out of every connection |
| `POST /v1/gateway/mcp` | The gateway itself, which agents connect to. The app never calls it |

An agent, as the routes for agents answer it (`DELETE` answers nothing):

```json
{
  "id": "6b1d2f44a1c9e05b7d3a9c10",
  "name": "Agent One",
  "last_used_at": "2026-12-07T09:40:00Z",
  "last_directory": "/work/app",
  "last_client": "example-client/1.0",
  "created_at": "2026-12-07T09:00:00Z",
  "updated_at": "2026-12-07T09:00:00Z"
}
```

- **`name`** is required, trimmed, and at most 100 characters. No two agents have one
  name, whatever its case.
- **`token`** comes only with the answers of `POST /v1/gateway/agents` and
  `POST /v1/gateway/agents/{id}/token`, beside the fields above: `cortex_` and 43
  characters. The backend keeps only its hash and never sends it again, so the app shows
  it then and says it cannot be seen again.
- **`last_used_at`, `last_directory` and `last_client`** are when the agent last asked
  the gateway for its tools or called one, the directory that request named, and its
  `User-Agent`, cut to 200 characters. `last_used_at` is null until then, and can be
  about a minute behind. `last_directory` is cleaned, cut to 1,000 characters, and null when that
  request named none; `last_client` is null when it sent no `User-Agent`.
- **Failures.** An id that names no agent is a 404, `{"code": "not_found", "message":
  "Agent not found"}`. A name another agent has is a 409, `{"code": "conflict",
  "message": "There is an agent called {name} already"}`. A blank or too long name is
  FastAPI's 422.

**What the user gives a program**, once. The lines for each program are in
[Setting up a program](gateway.md#setting-up-a-program).

- The address: `/v1/gateway/mcp` on the backend, `http://127.0.0.1:8000/v1/gateway/mcp`
  by default. It is MCP over Streamable HTTP.
- `Authorization: Bearer <the agent's token>`.
- `Cortex-Directory: <the directory the program is working in>`, optional.

**What the program gets:**

- The tools of every connection that is on and open to the agent in that directory, each
  under its `offered_as` name.
- A call whose server asks for a sign-in Cortex can do is answered with the link to sign
  in. A connection that did not need a sign-in before becomes `"sign_in_needed"`, and
  every socket then gets `connection.changed`, as for any sign-in. No gem is woken for it.
- A change to who may use a connection holds from the agent's next call, but a program
  [is not told](gateway.md#listing-the-tools) that its tool list changed.
- A call through the gateway is in no gem's log, and nothing lists what an agent called:
  only its latest request, above.

## Workers

A gem can send tasks to workers of its own: gems with a `boss`, each working for that
one gem in the background, and keeping its context between tasks. How they run is in
[Workers](workers.md). A worker never talks to the user: it has no calls ("a worker has
no calls"), no watches and no workers, and a `chat.send` to it is refused. Its gem's
tools for them are `send_worker`, `stop_worker`, `retire_worker`, `workers` (a list of them) and
`worker_activity` (a look at one, which changes nothing).

| Route | Does |
| --- | --- |
| `GET /v1/gems/{gem_id}/workers` | The gem's workers, the newest first. A gem that is not there is a 404; a worker has none |
| `GET /v1/gems/{gem_id}/workers/retired` | A bare array of the same configs as `GET /v1/gems/{worker_id}`, including `id`, `name`, `model`, `boss` and `deleted_at`. It lists workers deleted on their own by their boss or by the user, most recently deleted first, even after the boss is deleted. Workers deleted with the boss appear on the boss's `/workers` route. An unknown gem id returns 404 |
| Every other route of a gem, with a worker's id | As for a gem: its config (`GET`, `PATCH`, `DELETE`), `/chat`, `/log` and its entries, `/context`, `/compact`, `/reset`. A worker's `boss` cannot be changed, and its name is its own among its gem's workers (another is a 409) |

Deleting a gem deletes its workers, and each is kept as the gem is (see
[A deleted gem](#a-deleted-gem)): its gem's `/workers` still lists them. A worker deleted
on its own moves to its gem's `/workers/retired` list and sends `worker.changed` with
its original id. A worker's config is a gem's, with `boss` its gem's
id (null for a gem), its instructions the worker instructions it was made with, its
built-in tools its gem's when it was made, and its model the one saved by its user or
gem (see [Workers](workers.md#the-model-of-a-worker)). It uses the
connections its gem may use; a worker's id cannot be named in a connection's `gems`.

A worker, as `GET /v1/gems/{gem_id}/workers` answers:

```json
{
  "id": "6b0c91f05a7afbe75c366fdd",
  "name": "reader",
  "state": "working",
  "task": "Find the train times from Pune to Mumbai tomorrow morning.",
  "started_at": "2026-11-30T09:30:00Z",
  "ended_at": null,
  "last_active_at": "2026-11-30T09:30:04Z",
  "context_tokens": 48210,
  "turns": 3,
  "created_at": "2026-11-29T18:02:11Z"
}
```

- `state` is `idle`, `working`, or `compacting` while it is compacted before a task
  (its gem asked, or it is past the line); the task begins after. `task` is its latest
  task as its gem wrote it, whole;
  `started_at` and `ended_at` are that task's (`ended_at` null while it works). All
  three are null for a worker that has had no task.
- `last_active_at` is when its log last had anything written, or null.
- `context_tokens` is the estimate `GET /v1/gems/{id}/context` gives for the worker
  (its `tokens`), null only when it cannot be worked out.
- `turns` counts worker turns since reset.

**A task streams like a reply an event wakes.** To every open socket, and made and
stored even with none: first `chat.task` (`gem` the worker's id, `boss`, `text` the
task), then `chat.text` and `chat.tool` frames with `gem` the worker's id, then exactly
one of `chat.done`, `chat.cut` (its gem stopped it, or something cut it) or
`chat.error`. The task is remembered as the worker's `user.said` with `source` `boss`,
and the history shows it with role `boss`. It is given the time in the time zone the app
last sent its gem, or in UTC after a restart.

**The answer comes back to its gem as an event**, through the same way a watch's event
does: it never cuts a reply, and wakes a quiet gem, in writing or in a call (see
[An event](#an-event)). A task that answered is `worker.done`, with the worker's last
message, cut to 20,000 characters. A task that failed (the model failed, or it could not
be stored) is `worker.failed` with why. A task the user cut by resetting or deleting the
worker is `worker.failed` too ("It was reset before it finished.", "It was deleted
before it finished."). A task lost to a restart is `worker.failed` "lost when the backend
restarted", told once after startup, and its turn is closed as `failed` with that
error. A task its gem stopped is told by no event: `stop_worker`'s result says so. Nor
is one its gem was reset after sending, whenever its answer comes.

**Compacting.** A task sent with `context` `compact` compacts the worker first, as
`POST /compact` does, then runs. Before any other task that is not `fresh`, a worker
whose context is past 150,000 estimated tokens is compacted first by itself. Either way
its log holds the compaction's entries, `by` `boss` or `auto`, before the task's
`turn.opened`, and `worker.changed` is sent for it. With nothing to compact, the task
runs at once. A compaction that fails ends `failed` in the log, and the task runs on the
whole conversation. Nothing cuts a compaction: `stop_worker` meanwhile is answered once
it is over, and the task does not begin.

**Stopping** cuts the task where it is, as a new message cuts a reply: what was sent is
kept, ending in "…". Its tool calls still running are stopped with it, each given the
result "Stopped before it finished: the task was stopped." (its `tool.done` is
`cancelled`), so nothing goes on in the background.

**Resetting** a gem stops its workers that are working, with no event, and keeps them
and their conversations. Resetting a worker resets its own conversation only.

**Who caused what.** The gem's `tool.called` `send_worker` (its `call_id`), then the
gem's `worker.sent`, then the worker's `turn.opened` `by` `boss` (its `cause.sent` is
that entry), the worker's requests and tools, its `turn.closed`, then the gem's
`event.came` (its `worker` and `worker_turn`), and the gem's `turn.opened` `by` `event`
(its `cause.events`) and the reply it woke. Every entry of a worker's log is its own,
costs included.

Model fallback attempts stay within the task's turn. Older logs can have two worker
turns tied to the same `call_id` after a credit switch. The first stores the task, and
the event names the second turn.

## Watches

A gem can watch things: something that happens wakes it, and it does what its
instructions say. The gem makes a watch itself, with a tool call, and every watch
belongs to that one gem. The app shows each gem's watches, and the user can remove one.
How they run is in [Watches](watches.md).

| Route | Does |
| --- | --- |
| `GET /v1/gems/{gem_id}/watches` | The gem's watches, the newest first. A gem that is not there is a 404 |
| `DELETE /v1/gems/{gem_id}/watches/{watch_id}` | Removes one (204). It stops at once, the gem's log gets `watch.removed` with `by: "user"`, and the gem is told `watch.ended`. A watch that is not that gem's is a 404 |
| `GET /v1/gems/{gem_id}/watches/{watch_id}/hook` | A plain webhook watch's address and secret, for when the user asks to see them (see [below](#get-v1gemsgem_idwatcheswatch_idhook)) |
| `POST /v1/hooks/{token}` | Where a watch's webhook is posted to, from outside. The app never calls it |

A watch, as `GET` answers:

```json
{
  "id": "6afdb62efdd277b795ce9460",
  "gem": "6afdb62efdd277b795ce9401",
  "about": "Review each new pull request.",
  "source": "webhook",
  "delivery": "webhook",
  "state": "active",
  "reason": null,
  "connection": null,
  "event": null,
  "arguments": null,
  "every_minutes": null,
  "next_at": null,
  "has_address": true,
  "created_at": "2026-11-26T09:00:00Z",
  "last_event_at": "2026-11-26T09:40:00Z",
  "events": 3,
  "refused": 1,
  "last_refused_at": "2026-11-26T09:42:00Z",
  "signed": true
}
```

- **`source`** is `mcp` (an event a connection's server sends), `webhook` (posts to an
  address of ours) or `timer`.
- **`delivery`** is how its events reach the backend now, in the words of a connection's
  event kinds: `push`, `webhook` or `poll`. A webhook is `webhook` from when it is made.
  A watch on MCP events says the one its server last answered on, which can move from
  `webhook` to `poll` when the server will not post to the address, and is null until
  the server first answers. Null for a timer, and for a watch stored before the backend
  kept it, whatever its source, until its server next answers: a webhook stored then
  stays null.
- **`state`** is `active`, `failing` (it cannot run now and is tried again) or `paused`
  (it brings no more events until it is removed and made again). `reason` says why when
  it is not active, in words to show, and is null when it is.
- **For `mcp`**: `connection` is the connection's id, `event` the event's name and
  `arguments` what the gem gave it. Null for the others.
- **For `timer`**: `every_minutes`, and `next_at`, when it is next due. Null for the
  others.
- **`has_address`** is true for a webhook. The address and its secret are never in this
  list, nor in a frame: the gem was given them in its tool's result, to register them
  where the events come from, and the app is given them only by
  `GET /v1/gems/{gem_id}/watches/{watch_id}/hook`, when the user asks to see them.
- **`events`** is how many events it has brought, and `last_event_at` when it last did,
  or null. Only events kept count: one its sender delivered again (the same id, such as
  GitHub's `X-GitHub-Delivery` or Standard Webhooks' `webhook-id`) is answered, and not
  counted again.
- **`refused`** is how many posts a plain webhook has refused for their signature (see
  `POST /v1/hooks/{token}` below), and `last_refused_at` when it last did, or null. After
  3 refused in a row with none taken between them, it is `failing`, with the `reason`
  "Posts arrive, but they are not signed with this watch's secret", until a post is
  taken again. 0 and null for a timer, a watch on MCP events (its posts are its server's
  to sign), and a watch stored before the backend kept them.
- **`signed`** is true once a plain webhook has taken a signed post: from then on it
  takes only signed posts, so the app can say "only signed posts". False until then, and
  for the others. None of these fields says what the posts are signed with.
- **A watch tells its gem when its state changes**, as an event of its own, once for each
  change: `watch.failing` when it starts failing and `watch.paused` when it is paused,
  each with its `reason` as the event's data, and `watch.recovered`, with no data, when
  a failing watch works again. It is an event like any other (see [An event](#an-event)):
  it wakes a quiet gem, and is not counted in `events`. A failing watch tried again, or
  whose `reason` changes, tells nothing more.
- **A watch the user removes tells its gem too**: `watch.ended`, with the data "The user
  removed this watch.", only when it is removed with
  `DELETE /v1/gems/{gem_id}/watches/{watch_id}`. Not when the gem removes it itself, nor
  when a reset ends its watches, nor when the gem is deleted.
- Every change of a watch the app shows (added, removed, a new `state`, `reason`,
  `delivery`, `refused` or `signed`) comes as `watch.changed` on the socket. A new event
  alone does not: read again to see `events` move.

### `GET /v1/gems/{gem_id}/watches/{watch_id}/hook`

A plain webhook watch's address and secret, the same the gem was given to register it.
The app asks for them only when the user clicks to see them, and does not keep them.
The answer is sent with `Cache-Control: no-store`, and is never logged.

```json
{
  "address": "https://hooks.example.com/v1/hooks/q3Vb8Lx0nTzR2kWfYc5HdA7mJpE1sGuX9oKiN4vBtZw",
  "secret": "whsec_3q2+7wAAAAAz4WlI9mZxQn5tK2wQ8rLm0yVb3cXz7pI=",
  "content_type": "application/json"
}
```

- **`address`** is `PUBLIC_URL`, then `/v1/hooks/`, then the watch's token. It is null
  while the backend has no `PUBLIC_URL`: the secret is still given.
- **`secret`** is what the posts are signed with (see `POST /v1/hooks/{token}` below).
  It is not the token: each watch has its own, written as Standard Webhooks writes one
  (`whsec_` and base64), which a sender takes as it is. A watch made before the backend
  kept one has its token as its secret, so its secret is the end of its address.
- **`content_type`** is what to register the webhook to post: `application/json`.

| Answer | When |
| --- | --- |
| 200 | A plain webhook watch (`source` is `webhook`) of that gem |
| 404 | No such gem, no such watch, or a watch of another gem: `"message": "Watch not found"` (or `"Gem not found"`) |
| 404 | A timer, or a watch on MCP events, whose posts come from its connection's server, signed its own way: `"message": "This watch has no Cortex webhook: only a plain webhook watch has one"` |

Each 404 has `"code": "not_found"`.

### `POST /v1/hooks/{token}`

The one route meant to be reached from outside, through a tunnel to `PUBLIC_URL`. Every
answer is empty, and what was posted is never sent back or logged.

| Answer | When |
| --- | --- |
| 202 | The event was handed over: the gem will be woken |
| 200 | A GitHub `ping` (`X-GitHub-Event: ping`): it wakes nobody |
| 401 | For a plain webhook: a signature is there and does not hold (below), or there is none and the watch has taken a signed post (`signed`). Counted in `refused`. For an MCP watch, the connection's server did not sign it |
| 404 | The address is no watch's |
| 409 | The watch is paused |
| 413 | The body is over 1 MB |
| 503 | The event could not be kept: the sender may try again |

A plain webhook's post is signed with the watch's secret in either of two ways:

- **GitHub's**: `X-Hub-Signature-256` is `sha256=` and the HMAC-SHA256 of the body, in hex.
- **Standard Webhooks'**: `webhook-id`, `webhook-timestamp` (seconds since the epoch,
  within five minutes of now) and `webhook-signature`, one or more `v1,` and the
  HMAC-SHA256 of `{webhook-id}.{webhook-timestamp}.{body}` in base64, separated by a
  space. The key is the secret's bytes: what follows `whsec_`, base64-decoded, as the
  scheme's libraries take it. A watch whose secret is its token is keyed with its text.

A post that carries both must hold for both. One with neither is taken until the watch
has taken a signed one.

A plain webhook's event is named by `X-GitHub-Event`, or `webhook` when there is none,
and its id is `X-GitHub-Delivery`, or else `webhook-id`.
