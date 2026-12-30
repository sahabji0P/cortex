# Darbar notes

Things that came up while planning. One line each, as a reminder. Started 2026-11-16.

## Words

- Gem: one of your assistants. Never "bot" or "agent".
- Darbar: the common place, where gems meet and talk. Also the part every gem is told.
- Home: a gem's own private place (its computer and files).
- Bhandar: a gem's library of files.
- Worker: a gem that does tasks for one gem in the background. That gem is its boss. Never "sub-agent".
- Samvaad (proposed): the one ongoing conversation with a gem, by call or by chat.
- Gyan Kosh (proposed): memory.
- Granth (proposed): a long document a gem writes, kept in its Bhandar.
- Vichar Dhara (proposed): the setting for keeping a gem's thinking and carrying it forward.
- Connection: a tool server (MCP) the user has added. Still "for now".
- Gateway: the one MCP server Cortex serves to agents.
- Agent: a coding agent outside Cortex that the user has added to the gateway. Never a gem, as a gem is never an "agent".
- No name yet: skills, the vault.
- Cortex: the name of the whole project, which holds one or many gems. Never an assistant.

## Decided

- A gem is one entity with one context. Call or chat, it is the same context. No sessions. Built: a call starts from the stored conversation and stores its turns.
- Every gem has both call and chat.
- Always a gem: there is no call without one. A call answers with the gem's model.
- How a call behaves is closed, until we find something that makes it better.
- One WebSocket once you are logged in. Calls, chat and events all go over it.
- Calls go over the standing socket only. The old call socket and the test page are gone: the app is the client.
- It goes both ways: a gem can call or message you.
- Call and chat are a medium between any two: you and a gem, or gem and gem.
- One agentic loop for call, chat and workers. Only the config differs.
- Global model fallbacks, saved in order. Defaults: Savant 1.4, then 6 Luna through CLIProxy. See models.md.
- No two gems have one name, whatever its case; a deleted gem's name is free. Asked by the owner 2026-12-03.
- Web search is one tool, `web_search`, on every model. OpenAI models: OpenAI's own search, Parallel if it fails. Claude models: Parallel. Built 2026-11-30.
- SubQ Savant 1.4 is a third model provider, over its Chat Completions API (OpenAI-compatible). Built 2026-12-13.
- Vercel AI Gateway is a fourth model provider, over its Chat Completions API (OpenAI-compatible): Gemini 3.6 Flash, Kimi K2.5, DeepSeek V4 Pro, and Savant 1.4 again by that way. Built 2026-12-13. Not offered for now: its gateway account is not set up.
- Reasoning is kept and passed back within a reply, only to the model that made it; a model change drops it. Built 2026-12-13.
- A gem's thinking level is its own setting (low, medium, high or max; none is Auto, what the model does by itself). The app sets it from the message box. Each model maps it to its own scale, never below its least. Built 2026-12-14.
- A gem is defined by a GemConfig: in the database, treated like a config file.
- No cap on tool rounds in one reply. No fuse either: watch first, build if it loops.
- Before a wait, the gem says a few words first. Same in chat as in a call.
- Instructions and skills are plainly written. Nothing hard-coded.
- The list of gems changes, so it is not in the fixed instructions.
- What a gem is told is two parts: the Darbar text (the environment, same for every gem) and the gem's own instructions.
- There is no other Darbar text: it is the environment instruction, and it stays editable.
- The instructions do not depend on call or chat, or on the tools offered.
- A new gem's instructions come filled in with the call and writing style rules. The user may change or remove them.
- A line says when a call starts and when it ends: before the first turn of every call, and before the first written turn after a call. Written when the next turn needs it.
- Every stored item says its mode, call or chat.
- One rule for what the user says, in a call and in writing: it is stored the moment it is said, as a message of its own. Two messages are never joined.
- One writer for a gem at a time, a call or a written reply. Chat to a gem in a call gets an error.
- One set of background calls per gem: their results told in the call if one is open, in writing otherwise.
- A late result waiting when the user's turn ends goes in ahead of their words: one reply answers and tells it. Live, it was told in 14 of 20 runs on 6 Luna, 9 of 20 on Haiku 5.5; else not in that reply.
- Product questions are settled by trying them out with proper evals, not blindly.
- Tools are the same in a call and in chat: the same tools, run the same way, by one copy of the code.
- A tool call still running at a cut carries on in both. cancel_tool_call stops one, for any tool.
- Nothing is cleared from what is stored, in a call or in chat. Keep it simple.
- Cold start: once a gem's cache is gone, old long tool results are sent expired; when, is the contract's ("A cold start"). What is stored stays whole. Built.
- Reset gem: the user resets a gem and it starts again, knowing nothing. Built for its conversation. The log keeps all of it.
- A reset is of everything a gem knows: when Gyan Kosh comes, a reset clears that too.
- Reset asks the user to confirm first. In the app: the side panel and the gem's settings.
- No branches: one line of conversation, by design.
- A stored result says what it is by a mark, never by its wording.
- In a call the app shows a reply's words as they are heard: each word is sent with where it starts in the audio. The model's text is not sent early. Chat is unchanged.
- A connection is an MCP server reached by address. Its tools are offered next to web search, in a call and in chat.
- Who may use a connection is said on the connection: all gems or some. One tool can be narrowed further. Built.
- A new connection is open to no gem until you say which.
- A gem is offered a copy of a server's tools, made when you ask. A server cannot change them behind your back.
- Closing a tool to a gem holds at once, even in an open call: every call of it reads the connection again.
- A gem's own `tools` are the built-in ones only.
- A connection can sign in through the browser (OAuth): add it by address only, and Cortex gets the pass itself. Built.
- A server that asks for a sign-in only when a tool is called (Gmail's): its sign-in is found at that call. Built.
- A sign-in a call needs: the gem gives a link in the chat, one that never runs out. Built.
- A sign-in card drawn by the app: built in the app as an experiment, not wired. Picked up only if gems skip the link.
- The gem learns of a sign-in by an event, never a note: `connection.signed_in` wakes only the gems whose calls were refused. Built.
- No `connection.sign_in_needed` event: a gem finds out from its own refused call.
- The browser comes back to a route on the backend, on localhost: the backend runs on your Mac. Rethink when it is deployed or runs on another machine.
- A pass is renewed by itself when it can. One that cannot is dropped when refused, the app is told, and the gem is told in plain words.
- A tool call never waits on a browser.
- Fixed headers stay, for servers that take a key.
- A connection carries its server's own icons and website, read with its tools. The backend fetches each icon and sends it as data: the app never fetches one. Built.
- A connection is deferred unless you turn it off: one flag, on by default. Its tools are found with our own `tool_search` and loaded by each provider's deferred loading, at the end of the context, so the cache holds. Built.
- OpenAI can go through a proxy (CLIProxyAPI on a ChatGPT login) by its own two settings. The API key stays. With both set up, the user switches between them in the app; the choice is kept.
- Measured 2026-11-19: with a real-sized request (about 3,400 tokens) a reply through the proxy on a free plan starts about 5.4 s in, against 1.6 s with the API key. Why is not known. So the API key is the default.
- The proxy's ChatGPT account is changed from the app: a sign-in in the browser, and the new account replaces the old logins on the proxy.
- Trajectory: the name for seeing everything a gem did. In the app it is a channel of each gem, beside its chat. Home shows totals.
- A gem has one log. Everything that happens with it is written there, in order, beside what it remembers. Built.
- The log is the base. A new thing a gem does is a new kind of entry in it, never a store of its own.
- Nothing is hidden in it: every request, what it was sent, its tokens, its cost, every tool call, every change of model, instructions or tools.
- One log, one shape of entry: seq, at, kind, turn, and its own fields. Each thing is written once, as the kind it is, at the moment it is final.
- What the gem remembers is six kinds of entry: user.said, note.written, gem.said, tool.called, tool.result, event.received. Its conversation is those, in order, since the latest reset.
- A request holds a count only: it was sent every remembered entry before it, since the latest reset.
- What a reply produced before a tool call joins the history when it is sent back to the model, before the request that carries it.
- A cut reply shows what was heard. Its tokens and cost are the whole of what the provider charged. Cut while the model was still producing, no count is read yet: shown as unknown.
- Cost is worked out by us from a price table kept by hand. No provider reports one. Unknown is shown as unknown, never as nothing.
- Prices: all six models, read from OpenAI's and Anthropic's price pages on 2026-11-20. A long request pays the higher prices where the page says so.
- Through the ChatGPT proxy the cost shown is what the API key would have paid.
- A gem is never told which model it runs on. A model change is in the log only.
- A tool call still running when its reply is over goes to the background. It is read start to end by its call_id: started, backgrounded, done, then delivered, cancelled or lost.
- Writing what happened never holds a reply up and never fails one. What is remembered must be stored: a reply or a call that cannot store it fails, and it is dropped, never stored later.
- No plugin system. The log is the one place to listen: the next thing that looks at a gem reads it.
- The date and time are a line of ours, not part of the instructions. The instructions change only when the user edits something. Built 2026-11-20.
- The line gives the date, the time and the user's time zone. The app sends the zone on chat.send and call.start. With no zone, or one that cannot be read, the time is in UTC and the line says so.
- When it is written: as a call opens, and in writing before a message when there is none yet, the last is over ten minutes old, or the date has changed.
- The Darbar text does not mention the time line: the line explains itself.
- To watch: a zone changed by the user may show only once the ten minutes are up.
- Compaction: only when the user asks, from the app's pill, offered past 70,000 estimated tokens. Everything before it is sent as a summary the gem's own model wrote; nothing is kept whole. Built 2026-11-27, made manual the same day.
- The first request after a compaction starts cold; its reasons are the contract's ("A cold start").
- A compaction's own request is never checked for a cold start, and keeps no cache alive: it reads none. No `cache.cold` inside a compaction. Fixed 2026-11-27.
- A cold start and the app's context judge the settings and a compaction against the last request that is not a compaction's own. Fixed 2026-11-28 (settings) and 2026-11-29 (a failed compaction after a stored one, and the context).
- To watch: whether OpenAI bills a compaction's summary request a cache write, which the estimate does not count. Not measured: the OpenAI key was refused (2026-11-29).
- A compaction is no turn: `compaction.started` (its id) to `compaction.ended`, its entries name it; turn numbers count only replies. Ruled by the owner 2026-11-27.
- The app's prompt shows what keeping the conversation and compacting it would cost, from the price table.
- A compaction's size starts from what the latest request was billed. Counted from the text alone it came to about half of what Anthropic billed.
- The summary is one plain structured call: our own instructions, JSON per heading; code adds the identifiers and the user's own words. Asked as a note it was refused 9 of 9 on Haiku 5.5; this way 4 of 4 on Haiku and 1 of 1 on Sonnet wrote it. Decided 2026-11-27.
- The summary request's job is in our instructions and the schema only. The conversation is closed by a line of ours that asks nothing ("End of the conversation."), never a user message: a closing "Summarise the conversation above." was read as the user's on gpt-6-luna. Ruled by the owner 2026-11-29.
- To watch: on OpenAI, not measured: a structured summary request, what it takes without tools declared, and whether a call of a deferred tool with no search in the history is accepted (on Haiku 5.5 it is).
- Coding agents on the Mac use your connections through one MCP server of ours, the gateway, with the sign-ins Cortex holds. Built 2026-12-07.
- Which agents may use a connection, and in which directories, is said on the connection. A new one is open to none. Built 2026-12-07.

### Watches (decided 2026-11-26)

- A gem can watch things: something that happens wakes it, and it does what its instructions say.
- Waking on an event is not memory. It does not wait for Gyan Kosh.
- Three sources: a connection's MCP events, a plain webhook, a timer.
- MCP events (SEP-3415, extension `io.modelcontextprotocol/events`): Cortex listens, the server publishes. All three deliveries: poll, stream, webhook.
- The gem never picks the delivery. Cortex does, from what the server offers: stream, then webhook, then poll.
- Webhooks work before we are hosted: a tunnel to the Mac is enough.
- A plain webhook, such as GitHub's own, is for anything with no MCP events. GitHub's MCP server sends none yet.
- The gem makes a watch itself, with a tool call. Every watch belongs to one gem: none is free.
- The app shows each gem's watches, and the user can remove one.
- A gem woken by an event keeps all its tools. No special mode.
- An event reaches the model as a user message in an event tag: outside data, not the user's words. Never as a made-up tool call.
- An event never cuts a reply and is never an interruption. It waits for the next turn and goes in ahead of what the user says.
- A gem that is quiet is woken by the event itself: a reply nobody asked for, stored even with the app closed.
- Events that come while a turn runs all go into the next one: a burst is one turn, not one each.
- "Notify me" is the gem writing in the chat. Notifications on the Mac come later.
- Cortex publishing events of its own (its own MCP server) is a separate, later piece.
- Built 2026-11-26: all three sources, the gem's tools (watch, unwatch, watches, watchable), the app's routes, and the hook route. Proven live on a real model.
- An event is written down the moment it comes (`event.came`), and joins what the gem remembers at its next turn (`event.received`). A restart loses none.
- A reply an event woke goes to every socket that is open, not only the latest one to write.
- The hook route is the only one meant to be reached from outside. Expose only `/v1/hooks/` through the tunnel.
- A watch says how its events reach us (`delivery`): push, webhook or poll, the spec's words. Optional: none until its server answers.
- A watch that breaks, is paused or works again is told to its gem as an ordinary event (`watch.failing`, `watch.paused`, `watch.recovered`), once per change. No special case.
- A watch the user removes in the app is told to its gem as `watch.ended`, an ordinary event. Not on a reset, a deleted gem, or its own unwatch.
- A watch works again only once its server answers, never by time alone: a server that hangs keeps it failing, and it does not flip.
- T3 watches a PR by polling GitHub itself every 2 minutes and waking only on a change. Cortex's way to that: "watch a tool" (next, not built).

- Decided 2026-11-27: each webhook has its own address (the token in it) and its own secret. A sender can only carry an address and a secret, and the secret never travels, so the address must say which watch.
- A webhook's secret is a `whsec_` secret (Standard Webhooks' way). GitHub's signature and Standard Webhooks' are both checked: not tied to one sender.
- Once a webhook has taken one signed post, it takes only signed posts.
- Refused posts are counted on the watch. Three in a row make it failing, told to the gem once. Never one event per refused post.
- A watch's `events` counts only events the gem was told: a repeat is not counted, nor seen by the fuse.
- The app shows a webhook's address and secret only when asked, from a route of its own. Never in the list.
- Removing a watch does not remove the webhook at the sender: the gem does it if it has the tool, else the user.

### Workers (decided 2026-11-30, see workers.md)

- A worker is a gem config with a boss. Its log, cache, compaction and cost are a gem's.
- One boss each. No calls, no watches, no workers, and it never talks to the user yet.
- It keeps its context. Its boss picks continue, fresh or compact for each task.
- The boss sees only the answer, as an event. The user sees everything.
- At most 4 of a gem's workers work at once.
- Built: send_worker, stop_worker, the answer as an event, the workers route, worker.changed.
- Built: a boss gets changes to its worker roster in a history note as its next turn starts.
- Built: a boss can retire an idle worker. The app can list independently retired workers even after their boss is deleted.
- Built: compact for a task, a worker compacted by itself past 150,000 tokens (`by` auto), workers(), worker_activity(), context_tokens.
- Built: a gem can switch an idle worker’s model with send_worker. See workers.md.

### Watches: not ruled yet (the owner's to decide)

- The fuse: a watch with more than 60 events in an hour is paused. Against a gem waking itself in a loop.
- A timer goes off at most every 5 minutes.
- An event is cut at 20,000 characters, like a tool result.
- The gem sees a webhook's address and its secret, so it can register it itself. Against "the model never sees a secret".
- A reset ends the gem's watches and drops its waiting events.
- The watch tools are offered to every gem. No switch per gem.
- The event tag's wording, and the short line the app is sent (`about: name`).
- A webhook post with no signature is taken while the watch has never had a signed one: the token in the address is enough.

## Base (next, order not fixed, no rush)

- The log: a provider library's own retries, each written as a request of its own. Today up to two are made unseen.
- MCP webhook watches: a renewal still in flight when the watch is removed may reach the server after the unsubscribe, and the subscription then lives until it lapses (an hour). Not seen yet. To fix: wait for it, then unsubscribe.
- The log: listening and speaking as entries, with their times and cost (speech-to-text is charged by the second of audio sent, speech by the character).
- The log: totals by gem, by day and by service, for the app's home.
- The log: the tokens of a reply cut while the model was still producing. Anthropic says what it read at the start of a reply. Whether OpenAI says anything before the end is to be checked.
- Our lines sent the same way on every model: a user message in a tag, the developer role kept for instructions. The line that explains the tag in the instructions for every model. A change to what the model is sent, so on its own.

- GemConfig: skills, permissions and sandbox still to add. Instructions, model and tools are built.
- Skills, on the tool registry (`tools.py`).
- A sound before the greeting's first word leaves the call silent. Small fix.
- A reply that begins with "..." can be judged unheard and dropped from memory: the speech service gives its first word without the dots. To be fixed.
- The code's own names still say late results (`late_results.py`, `LateResults`). The log says background.
- A log written before the one shape (entries of kind `item`) is not read. It is cleared, not carried over.

## Deferred

- Gyan Kosh: what context a gem carries, and how much. The main work, and the important one.
- Homes and the Darbar are part of the memory design too: what is private to a gem, what is common.
- Proactivity beyond watches: a gem calling you first. Waking on an event is decided (see Watches).
- Gem to gem samvaad, and several gems in one call.
- Workers several gems share, that a trigger starts: a new idea, after the first workers.
- Talking to a worker yourself, or handing a conversation to one: a later pull request.
- Vault: secrets per gem, and shared ones. The model never sees a secret.
- Vault: a gem without a secret asks the gem that has it to do the job. The secret is not handed over.
- Permissions: allow, ask or block, per gem and tool. Built so far: which gems, per connection and per tool. No "ask".
- Connections by local command (stdio): not until there is a sign-in. A route that starts a command is too open. So the gateway reaches none either.
- Gateway: a narrower list of tools per agent.
- Gateway: a log of what each agent called, and its cost.
- Gateway: telling a program that its tool list changed.
- Gateway: passing a tool's annotations (read-only, destructive) through. A connection's copy does not keep them.
- Gateway: Cortex starting the agents itself, so each session gets its own token and its directory is known.
- Gateway: the app writing the programs' config files.
- Gateway: gems behind it.
- Gateway: the Cursor editor is untried.
- Gateway: a call from Cursor is untried. Its command-line agent listed the tools.
- Gateway: untried, a tool whose name is long under a program's own prefix, and a directory with letters outside Latin-1 sent by a Node program.
- Gateway: the backend's own routes have no sign-in, so a program on the Mac can open a connection to itself. Agents and directories say what is offered, not what is walled off. Needs a secret only the app holds.
- A deleted gem is taken out of connections from a list read earlier, with no lock (`forget_gem`). Fixed for agents, not for gems.
- Connection headers, passes and registrations are kept in the database as given. They move to the vault.
- A pass running out: a badge in the app only. No pop-up, no notification.
- Sign-in servers that do not let Cortex register itself (Google's): next, with a client ID, secret and scope the user gives. Scope step-up on a 403: not built.
- Connections over SSE: not built.
- `tool_search`: no list of tool names in its description, and no limit the model sets. Either would change every request; the search finds most tools by itself.
- A connection's pictures and sounds are not passed on to the model, only text.
- A server telling us its tools changed: not listened to. You refresh.
- A connection document that cannot be read stops every gem's reply. Skip it and say so instead.
- A deleted connection's key is free again: a new one of the same name takes over its tools' names in old conversations.
- Sandbox: what a tool can reach even when it is allowed.
- Hooks: our own code run at fixed moments of the loop.
- Homes: each gem's own computer, hosted so it works when the Mac is off.
- A gem using your PC, with permission.
- Granth as a page, like Notion or Claude artifacts. Doable in the app.
- OpenUI-style rendering: the open one. Find out what GPUI can draw.
- Vichar Dhara: a toggle per gem to keep the thinking or drop it, and carrying it across turns.
- Config: how you control and customise a gem.
- Characters: animated raja and rani types, GIF or Rive.
- Cost of speech, in the log. Model requests and web searches are costed.
- Which mode each message was in, in the history route's answer: on hold.
- A reply that plays to its end is stored only when the user next speaks or the call ends.
- A long conversation is sent whole at the start of every call. Trimming comes with Gyan Kosh.
- OpenAI's explicit cache marks: put off until they can be run on the API key. They need a mark on every message, not one at the end. The proxy takes them and they do nothing.
- A round's calls as one message, and their results as one: the cache counts each run as one block, so no round is too long for it. Needs a round's id in what is stored. Put off.
- Rewind to a turn, instead of resetting everything: put off.
- A deleted gem is kept, with its log, and listed apart. Bringing one back, and removing one for good: put off.

## Learned from Docker Agent (read 2026-11-16, config version 16)

- One file defines a whole team. Models, tool servers, skills and budgets are named once at the top and shared.
- An agent is: description, instruction, model, toolsets, sub_agents, handoffs, skills, hooks, limits.
- The config has a version number and an upgrade step for each old version.
- No cap on tool rounds by default. It stops only on the same tool calls repeated 5 times.
- Tool calls in one reply run in parallel.
- A new message during a run is "steer": it joins at the next step and does not cut the run.
- A worker gets only its task, not the parent's history. Only its last message comes back.
- No worker lives on or is shared. Every delegation is a new one.
- A handoff is different: the next agent takes over the same conversation.
- Permission is checked per tool call: allow, ask or deny, by tool name and arguments. Deny always wins.
- Four modes: strict, balanced, restricted, autonomous. Unattended runs turn an ask into a deny.
- Hooks: about 30 moments. Some can add text for the model, some can rewrite, some can block.
- Skills: a list of names and descriptions in the prompt, the body read by a tool.
- Memory is only a tool there (add, search, update, delete). Thin.
- Thinking is kept and sent back by default.
- Compaction at 90% of the window: a summary, with the latest part kept as it is.
- Its sandbox is not its own: the whole agent runs in a Docker Sandboxes VM.
- In the VM: its folder is read-write, the rest read-only, network closed except an allowlist.
- Keys never enter the VM. A proxy adds the real key to requests for one domain.
- Outside the VM there is no real wall: the shell sees every key on the machine.
- One sandbox for the whole team, not one per agent. We want one home per gem.
- Tool output is scrubbed for secrets by pattern. It can miss.
- Optional git snapshots of the work folder, for undo.

## To try out with evals

- Chat with no stop button: a new message cuts the reply, like barge-in.
- Chat: is a second message a cut, or an addition to the first?
- Chat: is a cut reply kept as what was shown plus "…", like a call?
- Sizes: short in a call, medium in chat, long as a granth.
- One context with both speaking and writing in it: does the gem keep to the right one?
- No cap on tool rounds: does a gem ever loop?
- Call: three things are now asked of the model and not yet run live: a few words before a wait, carrying on after a sound, telling a late result after answering.
- One instruction text for call and chat: does a gem keep to the call rules in a call and the writing rules in writing?
- Connections: no run with a real model yet. Does each provider take every schema a server lists?
- Many tools in a call: how much later is the first word?
- A deferred tool's first use in a call costs one more model round. How long is that wait before the first word?
- Does a gem search again for a deferred tool it has not loaded? Seen once: Haiku 5.5 loaded only `read_notes`, then said it could not add notes.
- A connection's result is cut at 20,000 characters. Is that the right number?
- Cold start: short results are kept. Keep that guard, or expire every result?
- Workers: does a gem wait for its worker's answer, or ask again? Is its last message a good answer?
- Workers: the worker instructions, the answer's tag and the stop result are drafts, not ruled on.
