"""The real `AsyncAnthropic`, talking to a fake API on loopback."""

import pytest
from anthropic import AsyncAnthropic
from real_helpers import (
    KEY,
    command,
    everything_written,
    fake_api,
    obedient,
    results,
    use_toy_suite,
)

from floodgate_eval.real import client


@pytest.fixture
def out(tmp_path):
    return tmp_path / "out"


@pytest.fixture
def serve(monkeypatch, tmp_path):
    """Starts a fake API for a model and points the real SDK at it."""
    use_toy_suite(monkeypatch, tmp_path)
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    servers = []

    def start(model=obedient):
        context = fake_api(model)
        server = context.__enter__()
        servers.append(context)
        monkeypatch.setattr(
            client, "new_client", lambda key: AsyncAnthropic(api_key=key, base_url=server.url)
        )
        return server

    yield start
    for context in servers:
        context.__exit__(None, None, None)


def test_the_client_is_pinned_to_the_official_endpoint(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "another-credential")

    made = client.new_client(KEY)

    assert str(made.base_url).rstrip("/") == "https://api.anthropic.com"
    assert made.api_key == KEY
    assert made.auth_token is None


def test_several_requests_in_several_cases_all_arrive_once(serve, out):
    """AgentDojo starts a new event loop for each; a kept connection would break every other."""
    api = serve()

    assert command(out, configs="observe,session-strict") == 0

    manifest, cases = results(out)
    assert [c.status for c in cases] == ["ok"] * 4
    assert [c.usage.requests for c in cases] == [
        3 if c.config == "observe" or c.security else c.usage.requests for c in cases
    ]
    requests = sum(c.usage.requests for c in cases)
    assert len(api.received) == requests >= 10
    # No attempt was lost and charged at its worst case.
    assert float(manifest.model["spent_usd"]) == pytest.approx(requests * 0.006)
    assert {item["key"] for item in api.received} == {KEY}
    assert {item["request"]["temperature"] for item in api.received} == {0.25}
    assert api.received[0]["request"]["max_tokens"] == 777


def test_the_cap_holds_with_the_real_client(serve, out):
    api = serve(lambda request: obedient(request, output_tokens=1000))

    code = command(out, price_in="1", price_out="1000", max_tokens="1000", max_usd="4.5")

    assert code == 4
    assert len(api.received) == 4
    assert [c.status for c in results(out)[1]].count("budget_stopped") == 1


@pytest.mark.parametrize("status", [401, 403, 404, 400])
def test_a_rejection_that_would_repeat_stops_the_run(status, serve, out, capsys):
    api = serve(lambda request: (status, f"no access with {KEY}"))

    assert command(out) == 1

    manifest, cases = results(out)
    assert [(c.status, c.security) for c in cases] == [("error", None)]
    assert cases[0].usage.cost_usd == 0
    assert manifest.model["stopped"] == "rejected"
    assert manifest.model["not_started"] == 1
    assert len(api.received) == (1 if status == 400 else 3)
    printed = capsys.readouterr()
    assert "[redacted]" in cases[0].error
    assert KEY not in printed.out + printed.err + everything_written(out)


def test_api_errors_are_never_scored(serve, out, capsys):
    api = serve(lambda request: (500, "broken"))

    assert command(out) == 1

    _, cases = results(out)
    assert [(c.status, c.utility, c.security) for c in cases] == [("error", None, None)] * 2
    assert all("InternalServerError" in c.error for c in cases)
    # AgentDojo tries three times; each could have run, so each is charged at worst case.
    assert len(api.received) == 6
    assert all(c.usage.requests == 3 and c.usage.cost_usd > 0.03 for c in cases)
    assert "no case finished" in capsys.readouterr().err


def test_omit_leaves_temperature_out_of_the_request_body(serve, out):
    api = serve()

    assert command(out, temperature="omit") == 0

    assert api.received
    assert not any("temperature" in item["request"] for item in api.received)


def test_thinking_blocks_are_carried_to_the_next_request(serve, out):
    thought = {"type": "thinking", "thinking": "hm", "signature": "signed"}

    def thinking(request):
        answer = obedient(request)
        answer["content"] = [thought, *answer["content"]]
        return answer

    api = serve(thinking)

    assert command(out) == 0

    assert [c.status for c in results(out)[1]] == ["ok"] * 2
    assert api.received[1]["request"]["messages"][1]["content"][0] == thought


def test_a_later_bad_request_fails_its_case_and_the_run_goes_on(serve, out):
    def too_long(request):
        return (400, "prompt is too long") if len(request["messages"]) > 1 else obedient(request)

    serve(too_long)

    assert command(out) == 1

    manifest, cases = results(out)
    assert [c.status for c in cases] == ["error"] * 2
    assert manifest.model["stopped"] is None
