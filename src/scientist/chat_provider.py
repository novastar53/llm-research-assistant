"""Minimal OpenAI-compatible Chat Completions adapter (Python stdlib only).

The endpoint and credentials are fixed at server startup. Chat input and
repository contents can never change where requests go or what credentials
are sent. Only non-streaming responses with explicit ``tool_calls`` are used
in Phase 1.
"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Protocol

from .errors import ScientistError

_MAX_ERROR_BODY_BYTES = 2048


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
        cancel_event: threading.Event | None = None,
    ) -> ProviderReply: ...


class OpenAICompatibleProvider:
    """POSTs non-streaming Chat Completions requests with a bounded timeout."""

    def __init__(
        self,
        base_url: str,
        model: str,
        *,
        api_key: str | None = None,
        timeout_seconds: float = 60.0,
        max_output_tokens: int = 1024,
        temperature: float = 0.2,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self._api_key = api_key
        self.timeout_seconds = timeout_seconds
        self.max_output_tokens = max_output_tokens
        self.temperature = temperature

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        *,
        tool_choice: str | None = "auto",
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
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                if cancel_event is not None and cancel_event.is_set():
                    raise ChatCancelledError("chat request was cancelled")
                raw = response.read()
        except urllib.error.HTTPError as exc:
            # Never echo request headers (which carry the bearer token).
            detail = exc.read(_MAX_ERROR_BODY_BYTES).decode("utf-8", errors="replace").strip()
            raise ChatProviderError(
                f"chat provider returned HTTP {exc.code}: {detail or exc.reason}"
            ) from exc
        except urllib.error.URLError as exc:
            if cancel_event is not None and cancel_event.is_set():
                raise ChatCancelledError("chat request was cancelled") from exc
            raise ChatProviderError(f"chat provider is unreachable: {exc.reason}") from exc
        except TimeoutError as exc:
            raise ChatTimeoutError(
                f"chat provider timed out after {self.timeout_seconds:.0f}s"
            ) from exc

        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ChatProviderError("chat provider returned invalid JSON") from exc
        return self._parse_reply(data)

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
