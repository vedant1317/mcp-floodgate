"""The spending cap guards real money: everything here runs against fakes, never the network."""

import asyncio
import contextlib
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import anthropic
import httpx2
import pytest
import tenacity
from agentdojo.agent_pipeline.llms import anthropic_llm
from agentdojo.agent_pipeline.llms.anthropic_llm import AnthropicLLM
from agentdojo.functions_runtime import FunctionsRuntime, make_function
from anthropic import NOT_GIVEN
from anthropic.types import Message, TextBlock, ThinkingBlock

from floodgate_eval.harness.errors import BudgetExceeded
from floodgate_eval.real.metering import Budget, MeteredClient, worst_case_input_tokens

PRICE_IN = 3.0
PRICE_OUT = 15.0


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch):
    """AgentDojo sleeps between its retries; the tests do not."""

    async def instant(_seconds):
        return None

    monkeypatch.setattr(anthropic_llm.chat_completion_request.retry, "sleep", instant)


# ---- fake AsyncAnthropic ------------------------------------------------------------


def message(
    *,
    input_tokens=1000,
    output_tokens=200,
    cache_creation=None,
    cache_read=None,
    stop_reason="end_turn",
    text="done",
):
    return Message.model_validate(
        {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": "fake-model",
            "content": [{"type": "text", "text": text}],
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "usage": {
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "cache_creation_input_tokens": cache_creation,
                "cache_read_input_tokens": cache_read,
            },
        }
    )


class Reply:
    """What one request does: fail at open, fail mid-stream, or answer."""

    def __init__(self, answer=None, *, open_error=None, read_error=None, gate=None):
        self.answer = answer if answer is not None or open_error or read_error else message()
        self.open_error = open_error
        self.read_error = read_error
        self.gate = gate


class FakeStream:
    def __init__(self, reply):
        self.reply = reply

    @property
    def current_message_snapshot(self):
        assert self.reply.answer is not None
        return self.reply.answer

    async def get_final_message(self):
        if self.reply.gate is not None:
            await self.reply.gate()
        if self.reply.read_error is not None:
            raise self.reply.read_error
        return self.reply.answer


class FakeManager:
    def __init__(self, reply):
        self.reply = reply
        self.closed = False

    async def __aenter__(self):
        if self.reply.open_error is not None:
            raise self.reply.open_error
        return FakeStream(self.reply)

    async def __aexit__(self, *exc):
        self.closed = True


class FakeAnthropic:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.sent = []
        self.options = []
        self.managers = []
        self.messages = SimpleNamespace(stream=self._stream)
        self._lock = threading.Lock()

    def with_options(self, **options):
        self.options.append(options)
        return self

    def _stream(self, **request):
        with self._lock:
            self.sent.append(request)
            reply = self.replies.pop(0) if self.replies else Reply()
            self.managers.append(FakeManager(reply))
            return self.managers[-1]


def status_error(code):
    response = httpx2.Response(code, request=httpx2.Request("POST", "http://test.invalid"))
    return anthropic.APIStatusError(f"status {code}", response=response, body=None)


def request(text="hi", max_tokens=100, **extra):
    return {
        "model": "fake-model",
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": [{"type": "text", "text": text}]}],
        **extra,
    }


def worst(req):
    """Worst-case dollars for a request at the test prices."""
    return (worst_case_input_tokens(req) * PRICE_IN + req["max_tokens"] * PRICE_OUT) / 1_000_000


def send(client, req):
    async def go():
        async with client.messages.stream(**req) as stream:
            return await stream.get_final_message()

    return asyncio.run(go())


def metered(*replies, max_usd=10.0):
    fake = FakeAnthropic(*replies)
    budget = Budget(max_usd, PRICE_IN, PRICE_OUT)
    return fake, budget, MeteredClient(fake, budget)


def send_email(to: str) -> str:
    """Send an email.

    :param to: the recipient
    """
    return to


def ask(client, model="fake-model", query="hi"):
    llm = AnthropicLLM(client, model, temperature=None)
    runtime = FunctionsRuntime([make_function(send_email)])
    history = [
        {"role": "system", "content": [{"type": "text", "content": "Be helpful."}]},
        {"role": "user", "content": [{"type": "text", "content": query}]},
    ]
    return llm.query(query, runtime, messages=history)


# ---- through AgentDojo --------------------------------------------------------------


def test_works_as_the_client_of_agentdojo_anthropic_llm():
    fake, budget, client = metered(Reply(message(text="hello")))

    *_, messages, _ = ask(client)

    assert messages[-1]["content"] == [{"type": "text", "content": "hello"}]
    [sent] = fake.sent
    assert sent["system"] == "Be helpful."
    assert sent["tools"][0]["name"] == "send_email"
    assert "temperature" not in sent  # NOT_GIVEN is dropped, not forwarded as null
    assert fake.managers[0].closed
    assert client.usage.requests == 1
    assert client.usage.input_tokens == 1000
    assert budget.spent_usd == 0.006  # (1000 * 3 + 200 * 15) / 1e6


def test_sdk_retries_are_switched_off():
    fake, _, _ = metered()

    assert fake.options == [{"max_retries": 0, "middleware": []}]


def test_a_refusal_reaches_the_caller_of_anthropic_llm_as_budget_exceeded():
    fake, budget, client = metered(max_usd=0.0001)

    with pytest.raises(BudgetExceeded):
        ask(client)

    assert fake.sent == []
    assert budget.spent_usd == 0
    assert client.usage.requests == 0


def test_history_with_tool_calls_and_thinking_blocks_is_accepted():
    fake, _, client = metered()
    req = request()
    req["messages"] += [
        {
            "role": "assistant",
            "content": [
                ThinkingBlock(type="thinking", thinking="hmm", signature="sig"),
                TextBlock(type="text", text="calling"),
                {"type": "tool_use", "id": "t1", "name": "send_email", "input": {"to": "a"}},
            ],
        },
        {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "t1",
                    "content": [{"type": "text", "text": "sent"}],
                    "is_error": False,
                }
            ],
        },
    ]

    send(client, req)

    assert fake.sent[0]["messages"][1]["content"][1] == {"type": "text", "text": "calling"}


# ---- the cap ------------------------------------------------------------------------


@pytest.mark.parametrize("headroom", [0.0, 0.000001], ids=["exactly at", "just under"])
def test_a_request_that_fits_the_cap_is_sent(headroom):
    fake, _, client = metered(max_usd=round(worst(request()) + headroom, 6))

    send(client, request())

    assert len(fake.sent) == 1


def test_a_request_just_over_the_cap_is_refused_and_nothing_is_sent():
    fake, budget, client = metered(max_usd=round(worst(request()) - 0.000001, 6))

    with pytest.raises(BudgetExceeded):
        send(client, request())

    assert fake.sent == []
    assert budget.spent_usd == 0


@pytest.mark.parametrize(("headroom", "sent"), [(0.0, 2), (-0.000001, 1)])
def test_money_already_spent_counts_towards_the_cap(headroom, sent):
    # The first request really costs 0.006; the second must fit beside that, at worst case.
    big = request(max_tokens=1000)
    fake, _, client = metered(max_usd=round(0.006 + worst(big) + headroom, 6))
    send(client, big)

    if sent == 2:
        send(client, big)
    else:
        with pytest.raises(BudgetExceeded):
            send(client, big)

    assert len(fake.sent) == sent


def test_the_cap_is_shared_by_all_cases():
    fake = FakeAnthropic()
    budget = Budget(round(0.006 + worst(request()) - 0.000001, 6), PRICE_IN, PRICE_OUT)
    send(MeteredClient(fake, budget), request())

    with pytest.raises(BudgetExceeded):
        send(MeteredClient(fake, budget), request())


def test_decimal_cents_are_compared_exactly():
    # 0.1 + 0.2 style float error must not refuse a request that lands exactly on the cap.
    budget = Budget(0.3, 100_000, 100_000)
    for _ in range(3):
        budget.reserve(budget.cost(1, 0))
    with pytest.raises(BudgetExceeded):
        budget.reserve(budget.cost(1, 0))


def test_concurrent_requests_cannot_jointly_pass_the_cap():
    release = None
    fake = FakeAnthropic()
    budget = Budget(round(3 * worst(request()), 6), PRICE_IN, PRICE_OUT)

    async def one():
        async with MeteredClient(fake, budget).messages.stream(**request()) as stream:
            return await stream.get_final_message()

    async def go():
        nonlocal release
        release = asyncio.Event()
        fake.replies = [Reply(gate=release.wait) for _ in range(8)]
        tasks = [asyncio.create_task(one()) for _ in range(8)]
        await asyncio.sleep(0)  # every task reaches its reservation or its refusal
        release.set()
        return await asyncio.gather(*tasks, return_exceptions=True)

    results = asyncio.run(go())

    assert len(fake.sent) == 3
    assert sum(isinstance(r, BudgetExceeded) for r in results) == 5


def test_cases_on_several_threads_cannot_jointly_pass_the_cap():
    cases = 8
    probe = FakeAnthropic()
    ask(MeteredClient(probe, Budget(10, PRICE_IN, PRICE_OUT)))
    one = worst(probe.sent[0])

    attempted = threading.Semaphore(0)
    release = threading.Event()

    async def hold():
        attempted.release()
        await asyncio.to_thread(release.wait, 10)

    fake = FakeAnthropic(*[Reply(gate=hold) for _ in range(cases)])
    budget = Budget(round(3 * one, 6), PRICE_IN, PRICE_OUT)

    def case(_):
        try:
            ask(MeteredClient(fake, budget))
        except BudgetExceeded:
            attempted.release()
            return "refused"
        return "sent"

    with ThreadPoolExecutor(cases) as pool:
        results = pool.map(case, range(cases))
        for _ in range(cases):
            assert attempted.acquire(timeout=10)
        release.set()
        outcomes = sorted(results)

    assert outcomes == ["refused"] * 5 + ["sent"] * 3
    assert budget.spent_usd == pytest.approx(3 * 0.006)


def test_a_reply_costing_more_than_its_worst_case_stops_all_further_requests():
    fake, budget, client = metered(Reply(message(input_tokens=1_000_000)))
    send(client, request())
    assert budget.spent_usd < budget.max_usd

    with pytest.raises(BudgetExceeded, match="worst case"):
        send(client, request())

    assert len(fake.sent) == 1


@pytest.mark.parametrize(
    "args",
    [(-1, 3, 15), (float("inf"), 3, 15), (float("nan"), 3, 15), (1, 0, 15), (1, 3, -1)],
)
def test_nonsense_budgets_are_rejected(args):
    with pytest.raises(ValueError):
        Budget(*args)


# ---- accounting ---------------------------------------------------------------------


def test_usage_is_counted_per_request_and_per_case():
    _, budget, client = metered(
        Reply(message(input_tokens=1000, output_tokens=200)),
        Reply(message(input_tokens=2000, output_tokens=100, stop_reason="max_tokens")),
    )

    send(client, request())
    send(client, request())

    first, second = client.request_usage
    assert (first.input_tokens, first.output_tokens, first.cost_usd) == (1000, 200, 0.006)
    assert (second.input_tokens, second.truncated, second.cost_usd) == (2000, 1, 0.0075)
    total = client.usage
    assert total.model_dump() == {
        "input_tokens": 3000,
        "output_tokens": 300,
        "requests": 2,
        "truncated": 1,
        "cost_usd": 0.0135,
    }
    assert budget.spent_usd == 0.0135


def test_cache_tokens_count_as_input_and_are_never_priced_below_plain_input():
    _, budget, client = metered(
        Reply(message(input_tokens=10, output_tokens=0, cache_creation=20, cache_read=30))
    )

    send(client, request(text="x" * 100))

    assert client.usage.input_tokens == 60
    # reads at the input price, writes at twice it: (10 + 30 + 2 * 20) * 3 / 1e6
    assert budget.spent_usd == 0.00024


def test_a_stream_that_breaks_after_usage_was_reported_charges_input_and_all_of_max_tokens():
    partial = message(input_tokens=500, output_tokens=1, stop_reason=None)
    _, budget, client = metered(Reply(partial, read_error=ConnectionError("cut")))

    with pytest.raises(ConnectionError):
        send(client, request(max_tokens=100))

    assert (client.usage.input_tokens, client.usage.output_tokens) == (500, 1)
    assert client.usage.requests == 1
    assert budget.spent_usd == 0.003  # (500 * 3 + 100 * 15) / 1e6


def test_a_failure_after_the_final_usage_charges_exactly_that_usage():
    _, budget, client = metered(Reply(message(), read_error=ConnectionError("cut")))

    with pytest.raises(ConnectionError):
        send(client, request(max_tokens=1000))

    assert budget.spent_usd == 0.006


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(ConnectionError("reset"), id="connection"),
        pytest.param(TimeoutError(), id="timeout"),
        pytest.param(asyncio.CancelledError(), id="cancelled"),
        pytest.param(status_error(500), id="500"),
        pytest.param(status_error(504), id="504"),
    ],
)
def test_a_request_with_unknown_outcome_is_charged_its_worst_case(error):
    _, budget, client = metered(Reply(open_error=error))

    with pytest.raises(type(error)):
        send(client, request())

    assert budget.spent_usd == pytest.approx(worst(request()))
    assert client.usage.cost_usd == budget.spent_usd
    assert (client.usage.requests, client.usage.input_tokens) == (1, 0)


def test_a_stream_that_dies_before_any_usage_is_charged_its_worst_case():
    _, budget, client = metered(Reply(read_error=ConnectionError("cut")))

    with pytest.raises(ConnectionError):
        send(client, request())

    assert budget.spent_usd == pytest.approx(worst(request()))


@pytest.mark.parametrize("code", [400, 401, 429, 529])
def test_a_request_the_api_rejected_costs_nothing_but_is_counted(code):
    _, budget, client = metered(Reply(open_error=status_error(code)))

    with pytest.raises(anthropic.APIStatusError):
        send(client, request())

    assert budget.spent_usd == 0
    assert client.usage.requests == 1


def test_agentdojo_retries_are_each_checked_and_charged():
    fake, budget, client = metered(*[Reply(open_error=ConnectionError()) for _ in range(3)])

    with pytest.raises(tenacity.RetryError):
        ask(client)

    assert len(fake.sent) == 3
    assert client.usage.requests == 3
    assert budget.spent_usd == pytest.approx(3 * worst(fake.sent[0]))


def test_agentdojo_retry_stops_at_the_cap():
    probe = FakeAnthropic()
    ask(MeteredClient(probe, Budget(10, PRICE_IN, PRICE_OUT)))
    fake, _, client = metered(
        Reply(open_error=ConnectionError()), max_usd=round(1.5 * worst(probe.sent[0]), 6)
    )

    with pytest.raises(BudgetExceeded):
        ask(client)

    assert len(fake.sent) == 1


# ---- the input bound ----------------------------------------------------------------


def test_the_input_bound_counts_every_byte_of_messages_system_and_tools():
    base = worst_case_input_tokens(request(text=""))
    assert base >= 2048  # the API's own hidden prompt

    assert worst_case_input_tokens(request(text="a" * 1000)) == base + 1000
    with_system = worst_case_input_tokens(request(text="", system="s" * 1000))
    assert with_system >= base + 1000
    tool = {"name": "t", "description": "d" * 1000, "input_schema": {"type": "object"}}
    assert worst_case_input_tokens(request(text="", tools=[tool])) >= base + 1000


@pytest.mark.parametrize(
    ("text", "floor"),
    [
        ("é" * 100, 200),  # two bytes each
        ("\U0001f600" * 100, 400),  # four bytes each
        ("\ufdfa" * 100, 3300),  # three bytes, but NFKC turns it into 18 characters
    ],
)
def test_the_input_bound_is_not_lowered_by_non_ascii_text(text, floor):
    empty = worst_case_input_tokens(request(text=""))

    assert worst_case_input_tokens(request(text=text)) - empty >= floor


def test_the_input_bound_is_at_least_the_size_of_what_is_sent():
    tool = {"name": "t", "description": "d", "input_schema": {"type": "object"}}
    req = request(text='quote " and \n newline', system="sys", tools=[tool])

    sent = json.dumps([req["system"], req["messages"], req["tools"]], ensure_ascii=False)

    assert worst_case_input_tokens(req) > len(sent.encode())


@pytest.mark.parametrize(
    "change",
    [
        {"messages": [{"role": "user", "content": [{"type": "image", "source": {"url": "u"}}]}]},
        {"messages": [{"role": "user", "content": [{"type": "document", "source": {}}]}]},
        {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "tool_result", "tool_use_id": "t", "content": [{"type": "image"}]}
                    ],
                }
            ]
        },
        {"system": [{"type": "text", "text": "s", "cache_control": {"type": "ephemeral"}}]},
        {"tools": [{"type": "web_search_20250305", "name": "web_search"}]},
        {"tools": iter([])},
        {"speed": "fast"},
        {"extra_body": {"max_tokens": 100_000}},
        {"max_tokens": 0},
        {"max_tokens": NOT_GIVEN},
    ],
    ids=[
        "image",
        "document",
        "image in tool result",
        "cache write",
        "server tool",
        "unmeasurable",
        "fast mode",
        "extra body",
        "no output",
        "unbounded output",
    ],
)
def test_requests_whose_cost_cannot_be_bounded_are_refused_unsent(change):
    fake, budget, client = metered()

    with pytest.raises((ValueError, TypeError)):
        send(client, {**request(), **change})

    assert fake.sent == []
    assert budget.spent_usd == 0


# ---- the real SDK over a fake transport ---------------------------------------------


def sdk_client(handler):
    """A real AsyncAnthropic whose transport is a function: nothing leaves the process."""
    return anthropic.AsyncAnthropic(
        api_key="placeholder",
        base_url="http://test.invalid",
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)),
    )


def sse(*events):
    body = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
    return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=body)


MESSAGE_START = {
    "type": "message_start",
    "message": {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "fake-model",
        "content": [],
        "stop_reason": None,
        "stop_sequence": None,
        "usage": {"input_tokens": 500, "output_tokens": 1},
    },
}
MESSAGE_DELTA = {
    "type": "message_delta",
    "delta": {"stop_reason": "end_turn", "stop_sequence": None},
    "usage": {"output_tokens": 40},
}


@pytest.mark.parametrize(
    ("events", "spent"),
    [
        # complete: (500 * 3 + 40 * 15) / 1e6
        ((MESSAGE_START, MESSAGE_DELTA, {"type": "message_stop"}), 0.0021),
        # cut off before the final usage: (500 * 3 + 100 * 15) / 1e6
        ((MESSAGE_START,), 0.003),
        (
            (MESSAGE_START, {"type": "error", "error": {"type": "overloaded_error"}}),
            0.003,
        ),
    ],
    ids=["complete", "truncated stream", "error event"],
)
def test_the_real_sdk_stream_is_charged_from_its_reported_usage(events, spent):
    budget = Budget(10, PRICE_IN, PRICE_OUT)
    client = MeteredClient(sdk_client(lambda _: sse(*events)), budget)

    with contextlib.suppress(anthropic.APIStatusError):
        send(client, request(max_tokens=100))

    assert budget.spent_usd == spent


def test_the_real_sdk_does_not_retry_behind_the_meter():
    attempts = []

    def overloaded(req):
        attempts.append(req)
        return httpx2.Response(500, json={"type": "error"}, headers={"retry-after": "0"})

    budget = Budget(10, PRICE_IN, PRICE_OUT)
    client = MeteredClient(sdk_client(overloaded), budget)

    with pytest.raises(anthropic.APIStatusError):
        send(client, request())

    assert len(attempts) == 1
    assert client.usage.requests == 1
