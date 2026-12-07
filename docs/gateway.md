# The gateway

Cortex serves one MCP server of its own, the **gateway**, at `/v1/gateway/mcp`, to coding
agents that run outside it on the user's Mac, such as Claude Code, Codex and Cursor. The
user points each program at that one address, once. Through it the program uses the
[connections](connections.md) the user keeps in Cortex: the gateway lists only the tools
that program may use in the directory it is working in, and passes each call on to the
real server with the sign-in Cortex holds. A program is not given a server's
address, headers or pass.

An **agent** is one outside program the user has added: a name and a secret token. An
agent is never a gem.

The servers behind the gateway are the connections, so only servers reached by address
over Streamable HTTP. A server run as a local command is not reached through it.

This page says how the gateway works. The routes the app manages agents with, and their
shapes, are in [the contract](chat-contract.md#the-gateway). Which agents may use a
connection, and in which directories, is in
[Connections](connections.md#who-may-use-what). The code is
[`app/entities/agent_ent.py`](../app/entities/agent_ent.py) (the agents),
[`app/entities/gateway_ent.py`](../app/entities/gateway_ent.py) (what each request is
answered with), [`app/entities/connection_ent.py`](../app/entities/connection_ent.py)
(which tools an agent has, and running them) and
[`app/adapters/mcp_gateway_adp.py`](../app/adapters/mcp_gateway_adp.py) (the MCP server).

## An agent and its token

Agents are kept in the `Agents` collection, one document each:

| Field | Meaning |
| --- | --- |
| `name` | what the user calls it: required, trimmed, at most 100 characters. No two agents have one name, whatever its case |
| `token_hash` | the SHA-256 of its token. The token itself is never kept |
| `last_used_at`, `last_directory`, `last_client` | when it last asked for its tools or called one, the directory that request named (cleaned, cut to 1,000 characters, null when none), and its `User-Agent`, cut to 200 characters. Null until then |
| `created_at`, `updated_at` | when it was added, and when it was last renamed or given a new token |

- **A token** is `cortex_` followed by 43 random characters. It is sent once, in the
  answer that made it, and is never logged or sent again. A request is known by the hash
  of the token it carries.
- **A new token** replaces the old one at once.
- **Deleting an agent** stops its token and takes it out of every connection.
- **The latest request** is one that lists the tools or calls one: opening the connection
  is not. It is written at most about once a minute, unless the directory or the client
  changed. Failing to write it never fails the request.

## How a request is checked

The gateway speaks MCP over Streamable HTTP, by POST only. Every request stands alone: no
session is kept, and the gateway never asks the client anything or tells it anything
unasked. The protocol's versions with sessions and without them are served the same way.

| Header | |
| --- | --- |
| `Authorization: Bearer <token>` | required: the agent's token |
| `Cortex-Directory: <path>` | optional: the directory the program is working in. It is read as UTF-8, or as Latin-1 when it is not that. A value that is not an absolute path counts as none |

A request is turned away before the protocol in these cases, checked in this order:

| Answer | When |
| --- | --- |
| 503 `unavailable` | the gateway is not ready: the backend is starting or stopping |
| 403 `forbidden` | it has an `Origin` header. Only a browser sends one, and no web page is to use the gateway |
| 401 `unauthorized`, with `WWW-Authenticate: Bearer` | it has no token an agent has |
| 405 `method_not_allowed`, with `Allow: POST` | it is a GET: the gateway has no stream to open |
| 421 | its `Host` is not `127.0.0.1` or `localhost` with a port, so a name made to point at this Mac does not get in |

Each answer but the 421, which is the MCP library's own, has `{"code": ..., "message":
...}`.

## Listing the tools

`tools/list` gives the tools of every connection that is on and open to the agent in the
request's directory ([who may use what](connections.md#who-may-use-what)), in the order
the connections were added and then the order each server listed them.

- Each is named `{key}__{tool}`, the name a gem is told (`offered_as`), with the title,
  description and input schema of
  [the connection's copy](connections.md#the-copy-of-a-servers-tools). So a server cannot
  reword a tool, or add one, behind the user's back.
- Every tool is sent in full: `deferred` is for gems. So is the cap of 100 tools: an
  agent is sent them all.
- A connection that needs a sign-in still lists its tools.
- A program that already loaded the list is not told when it changes. It sees the change
  the next time it asks, which for most programs is when they are started again.
- A list Cortex itself fails to make is an MCP error, "The tools could not be listed.
  Cortex's log says why."

## Running a call

Who may use the tool is read again at every call, so closing a connection to an agent
holds from that moment. A call of a tool that is not there, or not open to the caller, is
answered with an error result, "This tool is not available to you now."

Otherwise the call runs on the real server, and its result goes back as it came: the
content blocks, the structured content, and whether it failed. It is not cut: the
20,000-character cut is only for gems. Two things differ:

- Structured content that is not an object reaches only a client of protocol version
  2026-07-28 or later: older versions cannot carry it. The content blocks still go.
- A result with text and no content blocks is sent as one text block.

When a call cannot run:

- **The server asks for a sign-in that Cortex can do.** The answer is an error result that
  says so and holds
  [the sign-in link](connections.md#the-link-a-gem-gives-and-who-is-told)
  (`/v1/connections/{id}/sign-in/start`). A connection that did not need a sign-in before
  needs one now, and the app is then sent `connection.changed`, as for any sign-in. No gem
  is woken for it. The agent is not told when the user has signed in: it makes the call
  again.
- **The server refuses Cortex, and there is no sign-in to do**: the connection has an
  `Authorization` header of its own, or the server publishes no sign-in. The answer is an
  error result that says the server does not let Cortex in, and that the user can change
  what Cortex sends it.
- **The server cannot be reached, does not answer in time or answers badly.** The answer
  is an error result that says so, in words of Cortex's own. Why is in Cortex's log only:
  the words of what went wrong may name the server's address or hold a piece of its
  answer, and an agent is given neither.
- **Cortex itself fails.** The answer is an error result, "The tool failed. Cortex's log
  says why."

A call through the gateway is not in any gem's log, and there is no record of what an
agent called: only its latest request.

## Setting up a program

Each program is given the address and the two headers. Put the agent's token where
`<token>` stands. The address is the backend's own, `http://127.0.0.1:8000` by default.

**What was tried.** The programs below were run on 2026-12-07 against the gateway itself,
on a backend with two connections: one open in any directory, and one open only in one
directory. Each program was run inside that directory and outside it, and was offered
both connections inside and only the first outside.

### Claude Code

Version 2.1.337. It listed its tools, and called a tool of each connection.

```bash
claude mcp add --transport http --scope user cortex http://127.0.0.1:8000/v1/gateway/mcp \
  --header "Authorization: Bearer <token>" \
  --header 'Cortex-Directory: ${PWD}'
```

The single quotes around the directory header matter. Claude Code fills `${PWD}` in each
time it starts, with the directory it was started in. In double quotes the user's shell
would fill it in once, when the command is run.

### Codex

Version 0.174.0. It listed its tools, and called a tool of each connection. In
`~/.codex/config.toml`:

```toml
[mcp_servers.cortex]
url = "http://127.0.0.1:8000/v1/gateway/mcp"
http_headers = { "Authorization" = "Bearer <token>" }
env_http_headers = { "Cortex-Directory" = "PWD" }
```

### Cursor

The command-line agent, version 2026.10.22. It listed its tools. A call was not tried,
and neither was the Cursor editor.

In `~/.cursor/mcp.json`, or a project's `.cursor/mcp.json`:

```json
{
  "mcpServers": {
    "cortex": {
      "url": "http://127.0.0.1:8000/v1/gateway/mcp",
      "headers": {
        "Authorization": "Bearer <token>",
        "Cortex-Directory": "${env:PWD}"
      }
    }
  }
}
```

`${workspaceFolder}` is not filled in by the command-line agent: it is sent as written,
and so counts as no directory. Cursor asks the user to approve the server the first time,
and again when its entry changes.

### Any other program

Give it the address and the two headers. It has to speak MCP over Streamable HTTP and
send a header of the user's own.

## Security

- **For programs on the same Mac only.** The gateway must never be reachable through the
  tunnel, which lets through only the hooks
  ([Exposing only the hooks](watches.md#exposing-only-the-hooks)).
- **A token is as good as the user's access** to every connection open to that agent. So
  it is shown once, and only its hash is kept.
- **The directory is what the caller says it is.** It narrows what a program is offered,
  and is not a wall against a program that lies about where it is.
- **A token is not a wall against a program that goes round the gateway.** Cortex's other
  routes have no sign-in, so a program on the Mac that calls them can add an agent, or
  open a connection to one.

## Not built yet

- Servers run as a local command (stdio) are not reached through the gateway.
- No narrower list of tools for an agent.
- No log of what each agent called, or of its cost.
- A program is not told that its tool list changed.
- A tool's annotations (read-only, destructive) are not passed on: the connection's copy
  does not keep them.
- Cortex does not start the agents itself, which would let it hand each session a token
  of its own and know its directory.
- The app does not write the programs' config files.
- Gems are not behind the gateway.
