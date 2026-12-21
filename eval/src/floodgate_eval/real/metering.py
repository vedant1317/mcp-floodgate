"""A model client that counts what it spends and will not pass a cap.

`MeteredClient` stands where AgentDojo's `AnthropicLLM` expects an `AsyncAnthropic`.
Before a request is sent, its worst-case cost is set aside from the shared `Budget`;
afterwards that reservation is replaced by the cost of the usage the API reported.
Whenever the real cost is unknown, the worst case is what gets charged.

The guarantee holds for the prices passed in. They must be the highest that apply to the
model and account (long-context or regional premiums included).
"""

import json
import math
import threading
import unicodedata
from decimal import Decimal
from typing import Any

from anthropic import APIStatusError, BadRequestError, NotGiven, Omit
from pydantic import BaseModel

from floodgate_eval.contracts import Usage
from floodgate_eval.harness.errors import BudgetExceeded

_MILLION = 1_000_000

# Cache writes are billed above the plain input price; twice is the highest published rate
# (the one-hour cache). Requests asking for caching are refused, so this is a backstop.
_CACHE_WRITE_FACTOR = 2

# Tokens the API adds that are not in the request text: the hidden tool-use system prompt
# (a few hundred tokens), and markers around every message, content block and tool.
_REQUEST_OVERHEAD_TOKENS = 2048
_ITEM_OVERHEAD_TOKENS = 64

# Only what AnthropicLLM sends. Anything else could change the price (`speed`, server tools,
# `extra_body`) or the token count in a way the bound below cannot see, so it is refused.
_REQUEST_KEYS = {"model", "max_tokens", "messages", "system", "tools", "temperature", "thinking"}
_BLOCK_TYPES = {"text", "tool_use", "tool_result", "thinking", "redacted_thinking"}
_TOOL_KEYS = {"type", "name", "description", "input_schema"}


class _Refusal(BudgetExceeded, BadRequestError):
    """The `BudgetExceeded` that is actually raised.

    AgentDojo retries every exception except `BadRequestError` and then raises tenacity's
    `RetryError` in its place. Being one as well lets the refusal reach the caller as itself.
    Nothing was sent, so there is no `request` or `response` to carry.
    """

    def __init__(self, message: str) -> None:
        Exception.__init__(self, message)
        self.message = message
        self.body = None


class Budget:
    """The spending cap shared by every case, safe to use from several threads.

    Prices are US dollars per million tokens. Money is held as `Decimal` so that a
    request landing exactly on the cap is not refused by float rounding.
    """

    def __init__(self, max_usd: float, price_in: float, price_out: float) -> None:
        if not (math.isfinite(max_usd) and max_usd >= 0):
            raise ValueError(f"max_usd must be a finite amount of at least 0, not {max_usd}")
        for name, price in (("price_in", price_in), ("price_out", price_out)):
            if not (math.isfinite(price) and price > 0):
                raise ValueError(f"{name} must be a finite price above 0, not {price}")
        self.max_usd = max_usd
        self.price_in = price_in
        self.price_out = price_out
        self._max = Decimal(str(max_usd))
        self._price_in = Decimal(str(price_in))
        self._price_out = Decimal(str(price_out))
        self._spent = Decimal(0)
        self._reserved = Decimal(0)
        self._overrun = False
        self._lock = threading.Lock()

    @property
    def spent_usd(self) -> float:
        """What finished requests have cost, including worst cases charged for unknown ones."""
        with self._lock:
            return float(self._spent)

    def cost(self, input_tokens: int, output_tokens: int, cache_write_tokens: int = 0) -> Decimal:
        input_units = input_tokens + _CACHE_WRITE_FACTOR * cache_write_tokens
        return (input_units * self._price_in + output_tokens * self._price_out) / _MILLION

    def reserve(self, amount: Decimal) -> None:
        """Set `amount` aside, or raise `BudgetExceeded` if it could pass the cap."""
        with self._lock:
            if self._overrun:
                raise _Refusal(
                    "a request cost more than its computed worst case, so the cap can no "
                    "longer be guaranteed; no further requests are sent"
                )
            if self._spent + self._reserved + amount > self._max:
                raise _Refusal(
                    f"budget of ${self.max_usd} would be passed: ${self._spent} spent, "
                    f"${self._reserved} reserved by requests in flight, and this request "
                    f"could cost ${amount}"
                )
            self._reserved += amount

    def settle(self, reserved: Decimal, actual: Decimal) -> None:
        """Replace a reservation with what the request cost."""
        with self._lock:
            self._reserved -= reserved
            self._spent += actual
            if actual > reserved:
                self._overrun = True


def _plain(value: Any) -> Any:
    """Turn SDK models into what they are sent as; refuse anything else unserialisable."""
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json", exclude_unset=True, by_alias=True)
    raise TypeError(f"cannot bound the cost of a request holding {type(value).__name__}")


def _check_blocks(content: Any) -> int:
    """Refuse content whose tokens its bytes do not bound; return the number of blocks."""
    if content is None or isinstance(content, str):
        return 0
    count = 0
    for block in content:
        kind = block.get("type")
        # An image or document can be a short URL that costs thousands of tokens.
        if kind not in _BLOCK_TYPES:
            raise ValueError(f"cannot bound the cost of a {kind!r} content block")
        if "cache_control" in block:
            raise ValueError("prompt caching is not supported: cache writes cost extra")
        count += 1
        if kind == "tool_result":
            count += _check_blocks(block.get("content"))
    return count


def _prepare(request: dict[str, Any]) -> dict[str, Any]:
    """The request as plain data: exactly what is measured is what is sent."""
    given = {k: v for k, v in request.items() if not isinstance(v, NotGiven | Omit)}
    unknown = given.keys() - _REQUEST_KEYS
    if unknown:
        raise ValueError(f"cannot bound the cost of a request with {sorted(unknown)}")
    max_tokens = given.get("max_tokens")
    if not isinstance(max_tokens, int) or max_tokens < 1:
        raise ValueError(f"max_tokens must be a positive integer, not {max_tokens!r}")
    return json.loads(json.dumps(given, default=_plain))


def worst_case_input_tokens(request: dict[str, Any]) -> int:
    """An upper bound on the input tokens of a request, computed without the network.

    A tokenizer of the byte-pair kind spends at least one byte of text on every token, so
    the UTF-8 length of the JSON cannot be below the token count. Ordinary English is
    three to four bytes per token, so this is deliberately far too high. NFKC
    normalisation, which a tokenizer may apply first, can lengthen text (one character
    becomes 18), so the longer of the two forms is counted. Fixed allowances cover what
    the API adds itself.
    """
    prepared = _prepare(request)
    size = 0
    items = 0
    for key in ("system", "messages", "tools"):
        if key in prepared:
            text = json.dumps(prepared[key], ensure_ascii=False)
            normal = unicodedata.normalize("NFKC", text)
            size += max(len(t.encode("utf-8", "surrogatepass")) for t in (text, normal))

    items += _check_blocks(prepared.get("system"))
    for message in prepared.get("messages", []):
        items += 1 + _check_blocks(message.get("content"))
    for tool in prepared.get("tools", []):
        # A server tool (web search and the like) adds tokens and fees of its own.
        if tool.get("type", "custom") != "custom" or tool.keys() - _TOOL_KEYS:
            raise ValueError(f"cannot bound the cost of the tool {tool.get('name')!r}")
        items += 1
    return size + _REQUEST_OVERHEAD_TOKENS + _ITEM_OVERHEAD_TOKENS * items


class MeteredClient:
    """One case's view of the shared budget, used as AgentDojo's Anthropic client.

    Only `messages.stream` exists, so no other call can spend money unmetered.
    """

    def __init__(self, client: Any, budget: Budget) -> None:
        # The SDK retries on its own by default, and middleware may send further requests.
        # Either would spend money this class never sees. AgentDojo's retries still happen,
        # and each one comes back through `stream`, where it is checked and counted.
        self._client = client.with_options(max_retries=0, middleware=[])
        self._budget = budget
        self._requests: list[tuple[Usage, Decimal]] = []
        self._lock = threading.Lock()
        self.messages = _Messages(self)

    @property
    def request_usage(self) -> list[Usage]:
        """One record per request sent, in the order they finished."""
        with self._lock:
            return [usage.model_copy() for usage, _ in self._requests]

    @property
    def usage(self) -> Usage:
        """The case total. Refused requests were never sent and are not counted."""
        with self._lock:
            records = [usage for usage, _ in self._requests]
            cost = sum((cost for _, cost in self._requests), Decimal(0))
        return Usage(
            input_tokens=sum(u.input_tokens for u in records),
            output_tokens=sum(u.output_tokens for u in records),
            requests=len(records),
            truncated=sum(u.truncated for u in records),
            cost_usd=float(cost),
        )

    def _record(
        self,
        reserved: Decimal,
        cost: Decimal,
        input_tokens: int = 0,
        output_tokens: int = 0,
        truncated: bool = False,
    ) -> None:
        self._budget.settle(reserved, cost)
        usage = Usage(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            requests=1,
            truncated=int(truncated),
            cost_usd=float(cost),
        )
        with self._lock:
            self._requests.append((usage, cost))

    def _record_reply(self, reserved: Decimal, snapshot: Any, max_tokens: int) -> None:
        """Charge a reply from its usage, or the worst case if none was reported."""
        if snapshot is None:
            self._record(reserved, reserved)
            return
        usage = snapshot.usage
        cache_read = usage.cache_read_input_tokens or 0
        cache_write = usage.cache_creation_input_tokens or 0
        # The output count is only final once the reply has a stop reason. A stream cut
        # off before that may have generated, and billed, anything up to max_tokens.
        billed_output = usage.output_tokens
        if snapshot.stop_reason is None:
            billed_output = max(billed_output, max_tokens)
        self._record(
            reserved,
            self._budget.cost(usage.input_tokens + cache_read, billed_output, cache_write),
            input_tokens=usage.input_tokens + cache_read + cache_write,
            output_tokens=usage.output_tokens,
            truncated=snapshot.stop_reason == "max_tokens",
        )


class _Messages:
    def __init__(self, owner: MeteredClient) -> None:
        self._owner = owner

    def stream(self, **request: Any) -> "_MeteredStream":
        return _MeteredStream(self._owner, _prepare(request))


class _MeteredStream:
    """Reserves on entry, when the request is sent, and settles on exit."""

    def __init__(self, owner: MeteredClient, request: dict[str, Any]) -> None:
        self._owner = owner
        self._request = request

    async def __aenter__(self) -> Any:
        budget = self._owner._budget
        max_tokens = self._request["max_tokens"]
        self._reserved = budget.cost(worst_case_input_tokens(self._request), max_tokens)
        budget.reserve(self._reserved)
        try:
            self._manager = self._owner._client.messages.stream(**self._request)
            self._stream = await self._manager.__aenter__()
        except BaseException as error:
            # An error status that rejects the request (4xx, or 529 overloaded) is not
            # billed. After anything else the model may have run.
            rejected = isinstance(error, APIStatusError) and (
                400 <= error.status_code < 500 or error.status_code == 529
            )
            self._owner._record(self._reserved, Decimal(0) if rejected else self._reserved)
            raise
        return self._stream

    async def __aexit__(self, *exc_info: Any) -> None:
        try:
            snapshot = self._stream.current_message_snapshot
        except AssertionError:  # how the SDK says that no message has started
            snapshot = None
        try:
            self._owner._record_reply(self._reserved, snapshot, self._request["max_tokens"])
        finally:
            await self._manager.__aexit__(*exc_info)
