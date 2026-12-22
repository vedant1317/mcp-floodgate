"""The pieces around `MeteredClient` that make it safe to use from AgentDojo's `AnthropicLLM`.

A case's requests pass through, in order: `GatedClient` (stops sending once the run is to
stop), `MeteredClient` (cap and accounting), then `PerRequestClient` (the SDK itself).
"""

import contextlib
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

from anthropic import APIStatusError, AsyncAnthropic, BadRequestError

# Fixed, so that ANTHROPIC_BASE_URL cannot send the key elsewhere or change what a request costs.
ENDPOINT = "https://api.anthropic.com"


def new_client(api_key: str) -> AsyncAnthropic:
    return AsyncAnthropic(api_key=api_key, base_url=ENDPOINT)


def scrub(text: str, api_key: str) -> str:
    """`text` without the key, or a piece of it left at the end by truncation."""
    text = text.replace(api_key, "[redacted]")
    for length in range(len(api_key) - 1, 7, -1):
        if text.endswith(api_key[:length]):
            text = text[:-length] + "[redacted]"
            break
    return re.sub(r"sk-ant-[A-Za-z0-9_-]+", "[redacted]", text)


@dataclass
class StopFlag:
    """Set when the run is to stop: the request in flight finishes and no other is sent."""

    requested: bool = False


class Interrupted(BadRequestError):
    """A request that was not sent because the run is stopping.

    A `BadRequestError` because AgentDojo retries every other exception.
    """

    def __init__(self) -> None:
        message = "the run was interrupted; the next request was not sent"
        Exception.__init__(self, message)
        self.message = message
        self.body = None


class GatedClient:
    def __init__(self, client: Any, stop: StopFlag) -> None:
        def stream(**request: Any):
            if stop.requested:
                raise Interrupted()
            return client.messages.stream(**request)

        self.messages = SimpleNamespace(stream=stream)


@dataclass
class Replies:
    """What a case's requests came back with, beyond what AgentDojo passes on."""

    stop_reason: str | None = None  # of the latest reply
    rejections: list[int] = field(default_factory=list)  # 4xx statuses


class PerRequestClient:
    """A new SDK client for every request.

    AgentDojo calls `asyncio.run` once per model turn. A client kept across those calls
    holds connections that belong to a closed event loop, and every other request fails.
    """

    def __init__(
        self, make: Callable[[], Any], replies: Replies, options: dict[str, Any] | None = None
    ) -> None:
        self._make = make
        self._replies = replies
        self._options = options or {}
        self.messages = SimpleNamespace(
            stream=lambda **request: _OneRequest(make, self._options, replies, request)
        )

    def with_options(self, **options: Any) -> "PerRequestClient":
        return PerRequestClient(self._make, self._replies, self._options | options)


class _OneRequest:
    def __init__(
        self,
        make: Callable[[], Any],
        options: dict[str, Any],
        replies: Replies,
        request: dict[str, Any],
    ) -> None:
        self._make = make
        self._options = options
        self._replies = replies
        self._request = request

    async def __aenter__(self) -> Any:
        self._replies.stop_reason = None
        request = dict(self._request)
        if "temperature" in request:
            # anthropic 1.x has no `temperature` argument, which AgentDojo passes. The API
            # version it sends still takes the field, so it goes in the body.
            request["extra_body"] = {"temperature": request.pop("temperature")}
        self._client = self._make()
        try:
            self._manager = self._client.with_options(**self._options).messages.stream(**request)
            self._stream = await self._manager.__aenter__()
        except BaseException as error:
            if isinstance(error, APIStatusError) and 400 <= error.status_code < 500:
                self._replies.rejections.append(error.status_code)
            await self._client.close()
            raise
        return self._stream

    async def __aexit__(self, *exc_info: Any) -> None:
        try:
            with contextlib.suppress(AssertionError):  # no message had started
                self._replies.stop_reason = self._stream.current_message_snapshot.stop_reason
            await self._manager.__aexit__(*exc_info)
        finally:
            await self._client.close()
