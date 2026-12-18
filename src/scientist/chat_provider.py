"""Minimal OpenAI-compatible Chat Completions adapter (Python stdlib only).

The endpoint and credentials are fixed at server startup. Chat input and
repository contents can never change where requests go or what credentials
are sent. Only non-streaming responses with explicit ``tool_calls`` are used
in Phase 1.
"""

from __future__ import annotations

import http.client
import json
import re
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from .errors import ScientistError

_MAX_ERROR_BODY_BYTES = 2048
_MAX_ERROR_DETAIL_CHARS = 500
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
_BEARER_PATTERN = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+")
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_XML_TOOL_BLOCK = re.compile(
    r"<tool_call>\s*<function=([A-Za-z0-9_]+)>(.*?)</function>\s*</tool_call>",
    re.DOTALL,
)
_XML_PARAM = re.compile(r"<parameter=([A-Za-z0-9_]+)>\s*(.*?)\s*</parameter>", re.DOTALL)


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse all 3xx redirects so prompts and credentials never leave the endpoint."""

    def redirect_request(
        self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> None:
        return None


class ChatError(ScientistError):
    """Base class for copilot errors (mapped in api.py)."""

    code = "chat_error"


class ChatNotConfiguredError(ChatError):
    """Chat was requested without a usable model configuration."""

    code = "chat_not_configured"


class ChatProviderError(ChatError):
    """The configured Chat Completions endpoint failed or returned bad data."""

    code = "chat_provider_error"


class ChatTimeoutError(ChatError):
    """The provider or the overall chat turn exceeded its time budget."""

    code = "chat_timeout"


class ChatCancelledError(ChatError):
    """The chat turn was cancelled before completion."""

    code = "chat_cancelled"


@dataclass(frozen=True)
class ToolCall:
    """One tool call requested by the model."""

    id: str
    name: str
    arguments: str  # raw JSON string, validated separately at the tool boundary


@dataclass(frozen=True)
class ProviderReply:
    """Normalized assistant reply from an OpenAI-compatible endpoint."""

    content: str | None
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str | None = None
    usage: dict[str, int] | None = None
    raw_message: dict[str, Any] = field(default_factory=dict)


class ChatProvider(Protocol):
    """Structural interface implemented by the HTTP adapter and test fakes."""

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        *,
        tool_choice: str | None = "auto",
        timeout: float | None = None,
        cancel_event: threading.Event | None = None,
    ) -> ProviderReply: ...


def _sanitize_error_detail(detail: str, api_key: str | None) -> str:
    """Strip credentials and control characters from upstream error bodies."""
    cleaned = _CONTROL_CHARS.sub(" ", detail)
    if api_key:
        cleaned = cleaned.replace(api_key, "[redacted]")
    cleaned = _BEARER_PATTERN.sub("Bearer [redacted]", cleaned)
    return cleaned.strip()[:_MAX_ERROR_DETAIL_CHARS]


def _extract_xml_tool_calls(content: str) -> tuple[str | None, list[ToolCall]]:
    """Convert well-formed XML-style tool calls into structured ToolCall entries."""
    tool_calls: list[ToolCall] = []
    for index, match in enumerate(_XML_TOOL_BLOCK.finditer(content)):
        name, body = match.group(1), match.group(2)
        params: dict[str, Any] = {}
        for param in _XML_PARAM.finditer(body):
            raw_value = param.group(2).strip()
            try:
                params[param.group(1)] = json.loads(raw_value)
            except json.JSONDecodeError:
                params[param.group(1)] = raw_value
        tool_calls.append(
            ToolCall(
                id=f"xml_call_{index}",
                name=name,
                arguments=json.dumps(params, ensure_ascii=False),
            )
        )
    if not tool_calls:
        return content, []
    cleaned = _XML_TOOL_BLOCK.sub("", content).strip()
    return cleaned or None, tool_calls


class OpenAICompatibleProvider:
    """POSTs non-streaming Chat Completions requests with a bounded timeout.

    Redirects are never followed. Loopback (local) endpoints bypass environment
    proxies so research content cannot be diverted off-machine by proxy vars.
    """

    def __init__(
        self,
        base_url: str,
        model: str,
        *,
        api_key: str | None = None,
        destination: Literal["local", "hosted"] = "local",
        timeout_seconds: float = 60.0,
        max_output_tokens: int = 1024,
        temperature: float = 0.2,
        extra_body: dict[str, Any] | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self._api_key = api_key
        self.destination = destination
        self.timeout_seconds = timeout_seconds
        self.max_output_tokens = max_output_tokens
        self.temperature = temperature
        self.extra_body = dict(extra_body) if extra_body else {}
        handlers: list[Any] = [_NoRedirectHandler()]
        if destination == "local":
            handlers.append(urllib.request.ProxyHandler({}))
        self._opener = urllib.request.build_opener(*handlers)

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        *,
        tool_choice: str | None = "auto",
        timeout: float | None = None,
        cancel_event: threading.Event | None = None,
    ) -> ProviderReply:
        if cancel_event is not None and cancel_event.is_set():
            raise ChatCancelledError("chat request was cancelled")

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "max_tokens": self.max_output_tokens,
            "temperature": self.temperature,
            "stream": False,
        }
        if tools is not None:
            payload["tools"] = tools
            if tool_choice is not None:
                payload["tool_choice"] = tool_choice
        for key, value in self.extra_body.items():
            if key not in payload:
                payload[key] = value

        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        request = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        effective_timeout = (
            min(self.timeout_seconds, timeout) if timeout is not None else self.timeout_seconds
        )
        if effective_timeout <= 0:
            raise ChatTimeoutError("chat turn exceeded its overall time budget")
        try:
            with self._opener.open(request, timeout=effective_timeout) as response:
                if cancel_event is not None and cancel_event.is_set():
                    raise ChatCancelledError("chat request was cancelled")
                raw = self._read_bounded(response, cancel_event)
                if len(raw) > MAX_RESPONSE_BYTES:
                    raise ChatProviderError(
                        f"chat provider response exceeded the {MAX_RESPONSE_BYTES}-byte limit"
                    )
        except ChatError:
            raise
        except (ConnectionError, http.client.HTTPException) as exc:
            if cancel_event is not None and cancel_event.is_set():
                raise ChatCancelledError("chat request was cancelled") from exc
            raise ChatProviderError("chat provider connection closed unexpectedly") from exc
        except urllib.error.HTTPError as exc:
            # Never echo request headers (which carry the bearer token), and
            # redact any credential material reflected in an upstream body.
            detail = exc.read(_MAX_ERROR_BODY_BYTES).decode("utf-8", errors="replace")
            safe_detail = _sanitize_error_detail(detail, self._api_key)
            if 300 <= exc.code < 400:
                raise ChatProviderError(
                    f"chat provider returned HTTP {exc.code} redirect; redirects are disabled"
                ) from exc
            raise ChatProviderError(
                f"chat provider returned HTTP {exc.code}: {safe_detail or exc.reason}"
            ) from exc
        except urllib.error.URLError as exc:
            if cancel_event is not None and cancel_event.is_set():
                raise ChatCancelledError("chat request was cancelled") from exc
            if isinstance(exc.reason, TimeoutError):
                raise ChatTimeoutError(
                    f"chat provider timed out after {effective_timeout:.1f}s"
                ) from exc
            reason = _sanitize_error_detail(str(exc.reason), self._api_key)
            raise ChatProviderError(f"chat provider is unreachable: {reason}") from exc
        except TimeoutError as exc:
            raise ChatTimeoutError(
                f"chat provider timed out after {effective_timeout:.1f}s"
            ) from exc

        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ChatProviderError("chat provider returned invalid JSON") from exc
        return self._parse_reply(data)

    @staticmethod
    def _read_bounded(response: Any, cancel_event: threading.Event | None) -> bytes:
        """Read in bounded chunks so an oversized body stops at the cap without leaving
        unread bytes that trigger a TCP reset on close."""
        chunks: list[bytes] = []
        total = 0
        while total <= MAX_RESPONSE_BYTES:
            if cancel_event is not None and cancel_event.is_set():
                raise ChatCancelledError("chat request was cancelled")
            chunk = response.read(min(65536, MAX_RESPONSE_BYTES + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        return b"".join(chunks)

    @staticmethod
    def _parse_reply(data: Any) -> ProviderReply:
        if not isinstance(data, dict):
            raise ChatProviderError("chat provider response must be a JSON object")
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise ChatProviderError("chat provider response has no choices")
        choice = choices[0]
        message = choice.get("message")
        if not isinstance(message, dict):
            raise ChatProviderError("chat provider choice has no message")

        content = message.get("content")
        if content is not None and not isinstance(content, str):
            raise ChatProviderError("assistant message content must be a string or null")

        raw_calls = message.get("tool_calls")
        tool_calls: list[ToolCall] = []
        if raw_calls is not None:
            if not isinstance(raw_calls, list):
                raise ChatProviderError("assistant tool_calls must be a list")
            for index, raw_call in enumerate(raw_calls):
                if not isinstance(raw_call, dict) or raw_call.get("type") != "function":
                    raise ChatProviderError("unsupported tool call type; expected 'function'")
                function = raw_call.get("function")
                if not isinstance(function, dict) or not isinstance(function.get("name"), str):
                    raise ChatProviderError("tool call is missing a function name")
                arguments = function.get("arguments", "")
                if isinstance(arguments, dict):
                    arguments = json.dumps(arguments)
                if not isinstance(arguments, str):
                    raise ChatProviderError("tool call arguments must be a JSON string")
                call_id = raw_call.get("id")
                if not isinstance(call_id, str) or not call_id:
                    call_id = f"call_{index}"
                tool_calls.append(ToolCall(id=call_id, name=function["name"], arguments=arguments))

        if not tool_calls and content and "<tool_call>" in content:
            # Some llama.cpp builds only parse JSON tool calls and leave XML-style
            # <function=...><parameter=...> blocks in content (e.g. Sabi-Noema).
            content, tool_calls = _extract_xml_tool_calls(content)
            if tool_calls:
                message = {
                    **message,
                    "content": content,
                    "tool_calls": [
                        {
                            "type": "function",
                            "id": call.id,
                            "function": {"name": call.name, "arguments": call.arguments},
                        }
                        for call in tool_calls
                    ],
                }

        finish_reason = choice.get("finish_reason")
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else None
        safe_usage = None
        if usage is not None:
            safe_usage = {
                key: value
                for key, value in usage.items()
                if isinstance(key, str) and isinstance(value, int) and not isinstance(value, bool)
            }
        return ProviderReply(
            content=content,
            tool_calls=tool_calls,
            finish_reason=finish_reason if isinstance(finish_reason, str) else None,
            usage=safe_usage,
            raw_message=message,
        )
