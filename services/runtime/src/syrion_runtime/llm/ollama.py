"""Ollama over its REST API on this PC (ARCHITECTURE §7). Only a loopback address is accepted, so
prompts and private data never leave the machine through this adapter."""

from __future__ import annotations

import base64
import ipaddress
import json
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx2

from syrion_runtime.llm.errors import LLMError
from syrion_runtime.llm.registry import ModelSpec
from syrion_runtime.llm.types import ChatMessage, ChatRequest, Chunk, ToolCall, Usage

DEFAULT_URL = "http://127.0.0.1:11434"
MAX_LINE_BYTES = 1_000_000
MAX_ERROR_CHARS = 300


def check_loopback_url(url: str) -> str:
    """The URL without a trailing slash, if it is plain http to a loopback IP with a port."""
    parts = urlsplit(url)
    if parts.scheme != "http" or parts.hostname is None:
        raise ValueError("the Ollama URL must be http://<loopback address>:<port>")
    try:
        address = ipaddress.ip_address(parts.hostname)
    except ValueError as exc:
        raise ValueError("the Ollama URL must use a loopback IP address, not a name") from exc
    if not address.is_loopback:
        raise ValueError("the Ollama URL must be a loopback address (127.0.0.1 or ::1)")
    if parts.port is None or parts.path not in ("", "/") or parts.query or parts.username:
        raise ValueError("the Ollama URL must be just http://<loopback address>:<port>")
    return url.rstrip("/")


@dataclass(frozen=True, slots=True)
class LoadedModel:
    """A model Ollama has in memory now (/api/ps)."""

    name: str
    vram_bytes: int
    size_bytes: int


@dataclass(frozen=True, slots=True)
class ProviderHealth:
    ok: bool
    version: str | None = None
    detail: str = ""


def _message(message: ChatMessage) -> dict[str, Any]:
    out: dict[str, Any] = {"role": message.role, "content": message.content}
    if message.tool_calls:
        out["tool_calls"] = [
            {"function": {"name": c.name, "arguments": c.arguments}} for c in message.tool_calls
        ]
    if message.tool_name is not None:
        out["tool_name"] = message.tool_name
    if message.images:
        out["images"] = [base64.b64encode(image).decode("ascii") for image in message.images]
    return out


def chat_body(spec: ModelSpec, request: ChatRequest, keep_alive: str) -> dict[str, Any]:
    options: dict[str, Any] = {"num_ctx": spec.num_ctx, "num_predict": request.max_tokens}
    if request.temperature is not None:
        options["temperature"] = request.temperature
    body: dict[str, Any] = {
        "model": spec.name,
        "messages": [_message(m) for m in request.messages],
        "stream": True,
        "options": options,
        "keep_alive": keep_alive,
    }
    if spec.thinking == "optional":  # it thinks unless told not to; others reject the field
        body["think"] = request.think
    elif spec.thinking == "always":  # it thinks anyway: keep the reasoning out of the reply
        body["think"] = True
    if request.tools:
        body["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.parameters,
                },
            }
            for t in request.tools
        ]
    if request.response_schema is not None:
        body["format"] = request.response_schema
    return body


def _tool_calls(raw: object) -> tuple[ToolCall, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise LLMError("bad_response", "tool_calls is not a list")
    calls = []
    for item in raw:
        function = item.get("function") if isinstance(item, dict) else None
        if not isinstance(function, dict) or not isinstance(function.get("name"), str):
            raise LLMError("bad_response", "a tool call has no function name")
        arguments = function.get("arguments") or {}
        if isinstance(arguments, str):  # some templates send the arguments as JSON text
            try:
                arguments = json.loads(arguments)
            except ValueError:
                raise LLMError("bad_response", "tool call arguments are not JSON") from None
        if not isinstance(arguments, dict):
            raise LLMError("bad_response", "tool call arguments are not an object")
        try:
            calls.append(ToolCall(name=function["name"], arguments=arguments))
        except ValueError:
            raise LLMError("bad_response", "a tool call is malformed") from None
    return tuple(calls)


def _ms(nanoseconds: object) -> int:
    return nanoseconds // 1_000_000 if isinstance(nanoseconds, int) and nanoseconds > 0 else 0


def _count(value: object) -> int:
    return value if isinstance(value, int) and value > 0 else 0


def parse_line(line: bytes | str) -> Chunk:
    try:
        data = json.loads(line)
    except ValueError:
        raise LLMError("bad_response", "a streamed line is not JSON") from None
    if not isinstance(data, dict):
        raise LLMError("bad_response", "a streamed line is not an object")
    if "error" in data:
        raise LLMError("provider_error", str(data["error"])[:MAX_ERROR_CHARS], retryable=False)
    message = data.get("message") or {}
    if not isinstance(message, dict):
        raise LLMError("bad_response", "message is not an object")
    content, thinking = message.get("content") or "", message.get("thinking") or ""
    if not isinstance(content, str) or not isinstance(thinking, str):
        raise LLMError("bad_response", "content is not text")
    done = data.get("done") is True
    usage = None
    if done:
        usage = Usage(
            prompt_tokens=_count(data.get("prompt_eval_count")),
            completion_tokens=_count(data.get("eval_count")),
            load_ms=_ms(data.get("load_duration")),
            total_ms=_ms(data.get("total_duration")),
        )
    reason = data.get("done_reason")
    return Chunk(
        content=content,
        thinking=thinking,
        tool_calls=_tool_calls(message.get("tool_calls")),
        done=done,
        done_reason=reason if isinstance(reason, str) else None,
        usage=usage,
    )


def _http_error(response: httpx2.Response) -> LLMError:
    try:
        response.read()
        detail = str(response.json().get("error", ""))[:MAX_ERROR_CHARS]
    except Exception:  # noqa: BLE001 - any unreadable body is just "no detail"
        detail = ""
    if response.status_code == 404:
        return LLMError("model_missing", detail or "the model is not installed in Ollama")
    if response.status_code >= 500:
        return LLMError("provider_error", detail or f"Ollama answered {response.status_code}")
    return LLMError(
        "provider_error", detail or f"Ollama answered {response.status_code}", retryable=False
    )


class OllamaProvider:
    name = "ollama"

    def __init__(
        self,
        url: str = DEFAULT_URL,
        *,
        connect_timeout_s: float = 3.0,
        read_timeout_s: float = 120.0,
        keep_alive: str = "5m",
        transport: httpx2.BaseTransport | None = None,
    ) -> None:
        self.url = check_loopback_url(url)
        self.keep_alive = keep_alive
        timeout = httpx2.Timeout(read_timeout_s, connect=connect_timeout_s)
        # trust_env=False: no proxy from the environment ever sees a prompt.
        self._client = httpx2.Client(
            base_url=self.url, timeout=timeout, transport=transport, trust_env=False
        )

    def close(self) -> None:
        self._client.close()

    def _get(self, path: str) -> dict[str, Any]:
        try:
            response = self._client.get(path, timeout=5.0)
        except httpx2.TimeoutException:
            raise LLMError("timeout", f"Ollama did not answer at {self.url}") from None
        except httpx2.TransportError:
            raise LLMError("unavailable", f"Ollama is not running at {self.url}") from None
        if response.status_code != 200:
            raise _http_error(response)
        try:
            data = response.json()
        except ValueError:
            raise LLMError("bad_response", f"{path} did not return JSON") from None
        if not isinstance(data, dict):
            raise LLMError("bad_response", f"{path} did not return an object")
        return data

    def health(self) -> ProviderHealth:
        try:
            version = self._get("/api/version").get("version")
        except LLMError as error:
            return ProviderHealth(ok=False, detail=error.detail or error.code)
        return ProviderHealth(ok=True, version=version if isinstance(version, str) else None)

    def installed(self) -> set[str]:
        models = self._get("/api/tags").get("models") or []
        if not isinstance(models, list):
            raise LLMError("bad_response", "/api/tags models is not a list")
        return {m["name"] for m in models if isinstance(m, dict) and isinstance(m.get("name"), str)}

    def loaded(self) -> list[LoadedModel]:
        """The models in memory now, with how much VRAM each holds."""
        models = self._get("/api/ps").get("models") or []
        if not isinstance(models, list):
            raise LLMError("bad_response", "/api/ps models is not a list")
        out = []
        for m in models:
            if isinstance(m, dict) and isinstance(m.get("name"), str):
                out.append(
                    LoadedModel(m["name"], _count(m.get("size_vram")), _count(m.get("size")))
                )
        return out

    def embed(self, model: str, texts: list[str]) -> list[list[float]]:
        """Embeddings for texts from a small embedding model (ADR-0033), on the CPU so it never
        takes the chat model's VRAM. Raises LLMError like the other calls."""
        body = {
            "model": model,
            "input": texts,
            "truncate": True,
            "keep_alive": self.keep_alive,
            "options": {"num_gpu": 0},
        }
        try:
            response = self._client.post("/api/embed", json=body)
        except httpx2.TimeoutException:
            raise LLMError("timeout", "Ollama stopped answering") from None
        except httpx2.TransportError:
            raise LLMError("unavailable", f"Ollama is not running at {self.url}") from None
        if response.status_code != 200:
            raise _http_error(response)
        try:
            vectors = response.json().get("embeddings")
        except (ValueError, AttributeError):
            raise LLMError("bad_response", "/api/embed did not return JSON") from None
        if (
            not isinstance(vectors, list)
            or len(vectors) != len(texts)
            or not all(
                isinstance(v, list) and v and all(isinstance(x, int | float) for x in v)
                for v in vectors
            )
        ):
            raise LLMError("bad_response", "/api/embed returned no usable embeddings")
        return [[float(x) for x in v] for v in vectors]

    def stream(self, spec: ModelSpec, request: ChatRequest) -> Iterator[Chunk]:
        """The reply, chunk by chunk. Closing the iterator closes the connection, which makes
        Ollama stop generating."""
        body = chat_body(spec, request, self.keep_alive)
        try:
            with self._client.stream("POST", "/api/chat", json=body) as response:
                if response.status_code != 200:
                    raise _http_error(response)
                finished = False
                for line in response.iter_lines():
                    if len(line) > MAX_LINE_BYTES:
                        raise LLMError("bad_response", "a streamed line is too long")
                    if not line.strip():
                        continue
                    chunk = parse_line(line)
                    yield chunk
                    if chunk.done:
                        finished = True
                        break
                if not finished:
                    raise LLMError("bad_response", "the stream ended before the reply was done")
        except httpx2.TimeoutException:
            raise LLMError("timeout", "Ollama stopped answering") from None
        except httpx2.TransportError:
            raise LLMError("unavailable", f"Ollama is not running at {self.url}") from None
