# Agent CLI Gateway

One local, OpenAI-compatible gateway for three trusted coding-agent CLIs:

- Codex CLI
- Claude Code
- Antigravity CLI, invoked as agy

It lets a local agent framework, MCP client, workflow runner, or developer tool use a single Chat Completions endpoint while selecting the installed CLI per request.

> [!WARNING]
> This project intentionally launches each provider in its documented full-access or permission-bypass mode. Use it only on a machine and workspace you trust. It is deliberately loopback-only and requires both a bearer token and an explicit acknowledgement before startup.

## Why it exists

Agent systems often need a unified provider adapter but do not need a hosted proxy or stored provider credentials. Agent CLI Gateway keeps execution local:

~~~text
Client or orchestration layer
          |
          v
OpenAI-compatible HTTP API on localhost
          |
          +-- codex exec
          +-- claude --print
          +-- agy --print
~~~

The gateway does not store chats, API keys, OAuth tokens, prompts, or provider output. Authentication remains with the local CLIs.

## Requirements

- Python 3.10+
- At least one of Codex CLI, Claude Code, or Antigravity CLI installed and authenticated
- A deliberate working directory for agents

The Antigravity command-line binary is named agy. The default configuration is intentionally local-only; the server rejects non-loopback bind addresses.

## Quick start

~~~bash
cp .env.example .env
set -a
source .env
set +a
python3 server.py
~~~

Generate a token with a password manager or:

~~~bash
python3 -c 'import secrets; print(secrets.token_urlsafe(32))'
~~~

Use an explicit project folder for GATEWAY_WORKSPACE. Never set it to a broad home directory or to a directory you would not permit an agent to change.

## Provider selection

Select a provider with either a model prefix or a top-level provider field.

| Provider | Model example | CLI |
| --- | --- | --- |
| Codex | codex/gpt-5.3-codex | codex |
| Claude Code | claude/sonnet | claude |
| Antigravity | antigravity/gemini-3.6-flash | agy |

~~~bash
curl http://127.0.0.1:3458/v1/chat/completions \
  -H "Authorization: Bearer $LOCAL_GATEWAY_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "claude/sonnet",
    "messages": [{"role": "user", "content": "Review the current repository and list the riskiest files."}]
  }'
~~~

The same request can explicitly set provider:

~~~json
{
  "provider": "antigravity",
  "model": "gemini-3.6-flash",
  "messages": [{"role": "user", "content": "Explain this codebase."}]
}
~~~

For streaming, add "stream": true. The gateway returns server-sent events compatible with the Chat Completions streaming shape.

## HTTP API

- GET /health
- GET /v1/models
- POST /v1/chat/completions

Every endpoint requires:

~~~text
Authorization: Bearer <LOCAL_GATEWAY_TOKEN>
~~~

The API accepts a normal messages array. Text message parts are flattened into a role-labelled prompt before it is handed to the selected CLI.

## Security boundary

This is a local development tool, not a multi-user service or a substitute for provider APIs.

- The gateway binds only to 127.0.0.1, ::1, or localhost.
- It fails closed unless GATEWAY_WORKSPACE exists.
- It requires a bearer token even on loopback.
- It requires FULL_ACCESS_ACK=I_UNDERSTAND_THIS_IS_FULL_ACCESS.
- It does not launch a shell and does not expose arbitrary command execution over HTTP.
- The selected agent CLI still has the permissions granted by its bypass mode inside GATEWAY_WORKSPACE.

Do not expose the port through a reverse proxy, tunnel, Docker port mapping, LAN address, or public server. Treat the token as sensitive even though the listener is local.

## Development

~~~bash
python3 -m unittest -v
python3 -m py_compile server.py test_server.py
~~~

The tests validate request translation, provider routing, command construction, and startup guards without calling a provider or consuming a subscription.

## License

MIT. See LICENSE.
