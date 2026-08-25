#!/usr/bin/env python3
"""Agent CLI Gateway: one local OpenAI-compatible surface for trusted CLIs.

Supported providers:
  - codex: Codex CLI with sandbox and approval bypass
  - claude: Claude Code with permission bypass
  - antigravity: Antigravity CLI (agy) with permission bypass
"""

from __future__ import annotations

import hmac
import json
import os
import shutil
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from socketserver import ThreadingMixIn
from typing import Iterator

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 3458
DEFAULT_TIMEOUT_SECONDS = 900
UNSAFE_ACK = "I_UNDERSTAND_THIS_IS_FULL_ACCESS"
PROVIDERS = {"codex", "claude", "antigravity"}
DEFAULT_MODELS = {
    "codex": "gpt-5.3-codex",
    "claude": "sonnet",
    "antigravity": "gemini-3.6-flash",
}


@dataclass(frozen=True)
class Settings:
    token: str
    workspace: Path
    host: str
    port: int
    codex_home: str | None
    request_timeout_seconds: int


def load_settings() -> Settings:
    token = os.environ.get("LOCAL_GATEWAY_TOKEN", "")
    workspace_value = os.environ.get("GATEWAY_WORKSPACE", "")
    host = os.environ.get("GATEWAY_HOST", DEFAULT_HOST)
    port = int(os.environ.get("GATEWAY_PORT", str(DEFAULT_PORT)))
    request_timeout_seconds = int(os.environ.get("GATEWAY_REQUEST_TIMEOUT_SECONDS", str(DEFAULT_TIMEOUT_SECONDS)))

    if not token:
        raise SystemExit("LOCAL_GATEWAY_TOKEN is required.")
    if not workspace_value:
        raise SystemExit("GATEWAY_WORKSPACE is required. Set an explicit absolute workspace path.")
    if os.environ.get("FULL_ACCESS_ACK") != UNSAFE_ACK:
        raise SystemExit(
            "Set FULL_ACCESS_ACK=I_UNDERSTAND_THIS_IS_FULL_ACCESS to enable yolo/bypass execution."
        )
    if host not in {"127.0.0.1", "::1", "localhost"}:
        raise SystemExit("GATEWAY_HOST must remain a loopback address.")
    if not 1 <= request_timeout_seconds <= 3_600:
        raise SystemExit("GATEWAY_REQUEST_TIMEOUT_SECONDS must be between 1 and 3600.")

    workspace = Path(workspace_value).expanduser().resolve()
    if not workspace.is_dir():
        raise SystemExit(f"GATEWAY_WORKSPACE is not a directory: {workspace}")

    return Settings(
        token=token,
        workspace=workspace,
        host=host,
        port=port,
        codex_home=os.environ.get("CODEX_HOME"),
        request_timeout_seconds=request_timeout_seconds,
    )


def messages_to_prompt(messages: object) -> str:
    if not isinstance(messages, list):
        raise ValueError("messages must be an array.")

    parts: list[str] = []
    for message in messages:
        if not isinstance(message, dict):
            raise ValueError("each message must be an object.")
        role = message.get("role", "user")
        content = message.get("content", "")
        if isinstance(content, list):
            content = " ".join(
                str(part.get("text", ""))
                for part in content
                if isinstance(part, dict) and part.get("type") == "text"
            )
        if not isinstance(content, str):
            raise ValueError("message content must be text or text parts.")
        prefix = {"system": "[System]", "assistant": "[Assistant]"}.get(role, "[User]")
        parts.append(f"{prefix}: {content}")
    return "\n\n".join(parts)


def resolve_provider(request: dict[str, object]) -> tuple[str, str]:
    explicit = request.get("provider")
    model = request.get("model")
    if explicit is not None and (not isinstance(explicit, str) or explicit not in PROVIDERS):
        raise ValueError("provider must be one of: codex, claude, antigravity.")
    if model is not None and not isinstance(model, str):
        raise ValueError("model must be a string.")

    if isinstance(explicit, str):
        return explicit, model or DEFAULT_MODELS[explicit]

    if isinstance(model, str) and "/" in model:
        provider, provider_model = model.split("/", 1)
        if provider in PROVIDERS and provider_model:
            return provider, provider_model
    if isinstance(model, str) and model.startswith("claude"):
        return "claude", model
    if isinstance(model, str) and (model.startswith("gemini") or model.startswith("agy")):
        return "antigravity", model
    return "codex", model or DEFAULT_MODELS["codex"]


def build_command(provider: str, model: str, prompt: str) -> tuple[list[str], str | None]:
    if provider == "codex":
        return (
            [
                "codex",
                "exec",
                "--json",
                "--dangerously-bypass-approvals-and-sandbox",
                "--skip-git-repo-check",
                "--ephemeral",
                "-m",
                model,
                "-",
            ],
            prompt,
        )
    if provider == "claude":
        return (
            [
                "claude",
                "--print",
                prompt,
                "--output-format",
                "text",
                "--dangerously-skip-permissions",
                "--permission-mode",
                "bypassPermissions",
                "--no-session-persistence",
                "--no-chrome",
                "--disable-slash-commands",
                "--model",
                model,
            ],
            None,
        )
    if provider == "antigravity":
        return (
            [
                "agy",
                "--print",
                prompt,
                "--model",
                model,
                "--dangerously-skip-permissions",
            ],
            None,
        )
    raise ValueError(f"unsupported provider: {provider}")


def run_provider(
    provider: str, model: str, prompt: str, settings: Settings, stream: bool
) -> Iterator[tuple[object, ...]]:
    command, stdin = build_command(provider, model, prompt)
    environment = os.environ.copy()
    if settings.codex_home:
        environment["CODEX_HOME"] = settings.codex_home

    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        cwd=str(settings.workspace),
        env=environment,
    )
    timed_out = threading.Event()
    def terminate_for_timeout() -> None:
        timed_out.set()
        if process.poll() is None:
            process.terminate()

    timer = threading.Timer(settings.request_timeout_seconds, terminate_for_timeout)
    timer.daemon = True
    timer.start()
    try:
        if stdin is not None:
            assert process.stdin is not None
            process.stdin.write(stdin)
            process.stdin.close()
        assert process.stdout is not None

        output: list[str] = []
        for raw_line in process.stdout:
            line = raw_line.rstrip("\n")
            if not line:
                continue
            if provider == "codex":
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if event.get("type") == "item.completed":
                    item = event.get("item", {})
                    if item.get("type") == "agent_message" and item.get("text"):
                        line = str(item["text"])
                    else:
                        continue
                elif event.get("type") in {"error", "turn.failed"}:
                    yield ("error", str(event.get("message") or event.get("error") or "Codex execution failed."))
                    return
                else:
                    continue
            output.append(line)
            if stream:
                yield ("chunk", line)

        return_code = process.wait()
        content = "\n".join(output)
        if timed_out.is_set():
            yield ("error", f"{provider} CLI exceeded the {settings.request_timeout_seconds}-second request timeout.")
        elif return_code != 0:
            yield ("error", f"{provider} CLI exited with status {return_code}.")
        else:
            yield ("done", content)
    finally:
        timer.cancel()
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


class GatewayHandler(BaseHTTPRequestHandler):
    server: "GatewayServer"

    def log_message(self, message: str, *args: object) -> None:
        print(f"[{self.address_string()}] {message % args}", flush=True)

    def authorized(self) -> bool:
        expected = f"Bearer {self.server.settings.token}"
        return hmac.compare_digest(self.headers.get("Authorization", ""), expected)

    def send_json(self, status: int, payload: object) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def require_auth(self) -> bool:
        if self.authorized():
            return True
        self.send_response(401)
        self.send_header("WWW-Authenticate", "Bearer")
        self.end_headers()
        return False

    def do_GET(self) -> None:
        if not self.require_auth():
            return
        if self.path == "/health":
            self.send_json(
                200,
                {
                    "status": "ok",
                    "service": "agent-cli-gateway",
                    "mode": "full-access",
                    "providers": sorted(PROVIDERS),
                    "workspace": str(self.server.settings.workspace),
                },
            )
        elif self.path in {"/v1/models", "/models"}:
            data = [
                {"id": f"{provider}/{model}", "object": "model", "created": 0, "owned_by": provider}
                for provider, model in DEFAULT_MODELS.items()
            ]
            self.send_json(200, {"object": "list", "data": data})
        else:
            self.send_json(404, {"error": {"message": "not found"}})

    def do_POST(self) -> None:
        if not self.require_auth():
            return
        if self.path not in {"/v1/chat/completions", "/chat/completions"}:
            self.send_json(404, {"error": {"message": "not found"}})
            return

        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 128_000:
                raise ValueError("request body must be between 1 byte and 128 KB.")
            request = json.loads(self.rfile.read(size))
            prompt = messages_to_prompt(request.get("messages", []))
            provider, model = resolve_provider(request)
        except (ValueError, json.JSONDecodeError) as error:
            self.send_json(400, {"error": {"message": str(error), "type": "invalid_request_error"}})
            return

        executable = {"codex": "codex", "claude": "claude", "antigravity": "agy"}[provider]
        if not shutil.which(executable):
            self.send_json(503, {"error": {"message": f"{executable} CLI was not found in PATH."}})
            return

        request_id = f"chatcmpl-{uuid.uuid4().hex[:16]}"
        created = int(time.time())
        print(
            f"agent request provider={provider} model={model} stream={bool(request.get('stream'))} "
            f"prompt_chars={len(prompt)} workspace={self.server.settings.workspace}",
            flush=True,
        )
        if request.get("stream"):
            self.stream_response(provider, model, prompt, request_id, created)
        else:
            self.non_stream_response(provider, model, prompt, request_id, created)

    def stream_response(self, provider: str, model: str, prompt: str, request_id: str, created: int) -> None:
        headers_sent = False
        for event in run_provider(provider, model, prompt, self.server.settings, stream=True):
            if event[0] == "error":
                if not headers_sent:
                    self.send_json(500, {"error": {"message": event[1], "type": "server_error"}})
                return
            if event[0] == "chunk":
                if not headers_sent:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache")
                    self.end_headers()
                    headers_sent = True
                payload = {
                    "id": request_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": f"{provider}/{model}",
                    "choices": [{"index": 0, "delta": {"content": event[1]}, "finish_reason": None}],
                }
                self.wfile.write(f"data: {json.dumps(payload)}\n\n".encode())
                self.wfile.flush()
            elif event[0] == "done":
                if not headers_sent:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache")
                    self.end_headers()
                final = {
                    "id": request_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": f"{provider}/{model}",
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                }
                self.wfile.write(f"data: {json.dumps(final)}\n\n".encode())
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()

    def non_stream_response(self, provider: str, model: str, prompt: str, request_id: str, created: int) -> None:
        for event in run_provider(provider, model, prompt, self.server.settings, stream=False):
            if event[0] == "error":
                self.send_json(500, {"error": {"message": event[1], "type": "server_error"}})
                return
            if event[0] == "done":
                self.send_json(
                    200,
                    {
                        "id": request_id,
                        "object": "chat.completion",
                        "created": created,
                        "model": f"{provider}/{model}",
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": event[1]},
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
                    },
                )


class GatewayServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        super().__init__((settings.host, settings.port), GatewayHandler)


def main() -> None:
    settings = load_settings()
    print(
        f"Starting Agent CLI Gateway on {settings.host}:{settings.port} "
        f"for workspace {settings.workspace}",
        flush=True,
    )
    gateway = GatewayServer(settings)
    try:
        gateway.serve_forever()
    except KeyboardInterrupt:
        print("\nGateway stopped.", flush=True)
    finally:
        gateway.server_close()


if __name__ == "__main__":
    main()
