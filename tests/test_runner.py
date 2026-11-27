from __future__ import annotations

import asyncio
import json

import anthropic
import httpx2

from agent_docs_eval.config import Task
from agent_docs_eval.runner import RequestBudget, ResultsStore, Runner, build_cells, cell_key, is_retryable

from .conftest import FakeClient, message_body, sdk_client, text_response

REQUEST = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")


def _answer_for(params) -> str:
    q = params["messages"][0]["content"]
    return "ANSWER: 8089" if "port" in q else "ANSWER: a bearer token"


def _runner(client, cfg, suite, store, budget, docs_text, sleeps=None, logs=None):
    async def sleep(s: float) -> None:
        if sleeps is not None:
            sleeps.append(s)

    log = (lambda m: logs.append(m)) if logs is not None else (lambda _m: None)
    return Runner(client, cfg, suite, store, budget, docs_text, sleep=sleep, log=log)


def _status_error(cls, status, headers=None, body=None):
    return cls("err", response=httpx2.Response(status, headers=headers or {}, request=REQUEST), body=body)


def test_full_grid_writes_one_line_per_cell(tmp_path, cfg, suite, docs_text):
    client = FakeClient(lambda p, n: text_response(_answer_for(p), rid=f"msg_{n}"))
    store = ResultsStore(tmp_path / "r.jsonl")
    models = cfg.resolve_models("small,large")
    cells = build_cells(suite.tasks, ["none", "docs-file", "web-fetch", "mcp"], models, 2)
    summary = asyncio.run(_runner(client, cfg, suite, store, RequestBudget(100), docs_text).run(cells))
    assert summary.completed == len(cells) == 2 * 4 * 2 * 2
    assert summary.requests_used == len(cells)
    records = store.records()
    assert len(records) == len(cells)
    assert all(r["passed"] for r in records)
    assert {r["key"] for r in records} == {c.key for c in cells}
    # The mcp cells went to the beta endpoint and nothing else did.
    assert sum(1 for c in client.calls if "betas" in c) == 2 * 2 * 2


def test_resume_skips_finished_cells(tmp_path, cfg, suite, docs_text):
    models = cfg.resolve_models("small")
    cells = build_cells(suite.tasks, ["none", "docs-file"], models, 1)
    path = tmp_path / "r.jsonl"
    done, errored = cells[0], cells[1]
    lines = [
        json.dumps({"key": done.key, "status": "ok", "passed": True}),
        json.dumps({"key": errored.key, "status": "error", "error": "boom"}),
        '{"key": "cut off mid-wri',  # a crash mid-write leaves no newline
    ]
    path.write_text("\n".join(lines), encoding="utf-8")

    client = FakeClient(lambda p, n: text_response(_answer_for(p)))
    store = ResultsStore(path)
    summary = asyncio.run(_runner(client, cfg, suite, store, RequestBudget(100), docs_text).run(cells))
    assert summary.skipped == 1
    assert summary.completed == len(cells) - 1
    assert len(client.calls) == len(cells) - 1  # the finished cell sent nothing
    assert store.finished_keys() == {c.key for c in cells}

    # A second run sends nothing at all.
    again = FakeClient(lambda p, n: text_response("ANSWER: x"))
    summary2 = asyncio.run(_runner(again, cfg, suite, store, RequestBudget(100), docs_text).run(cells))
    assert summary2.skipped == len(cells) and again.calls == []


def test_max_requests_is_never_exceeded(tmp_path, cfg, suite, docs_text):
    cfg.concurrency = 3
    client = FakeClient(lambda p, n: text_response(_answer_for(p)))
    store = ResultsStore(tmp_path / "r.jsonl")
    cells = build_cells(suite.tasks, ["none", "docs-file", "web-fetch", "mcp"], cfg.resolve_models("small"), 3)
    summary = asyncio.run(_runner(client, cfg, suite, store, RequestBudget(5), docs_text).run(cells))
    assert len(client.calls) == 5
    assert summary.requests_used == 5
    assert summary.stopped_for_budget
    assert summary.completed == 5
    assert summary.not_started == len(cells) - 5
    assert len(store.records()) == 5


def test_retries_count_against_the_budget(tmp_path, cfg, suite, docs_text):
    def script(p, n):
        if n <= 2:
            return _status_error(anthropic.RateLimitError, 429, {"retry-after": "3"})
        return text_response(_answer_for(p))

    client = FakeClient(script)
    store = ResultsStore(tmp_path / "r.jsonl")
    cells = build_cells(suite.tasks[:1], ["none"], cfg.resolve_models("small"), 1)
    sleeps: list[float] = []
    budget = RequestBudget(10)
    summary = asyncio.run(_runner(client, cfg, suite, store, budget, docs_text, sleeps).run(cells))
    assert summary.completed == 1
    assert budget.used == 3
    assert sleeps == [3.0, 3.0]  # retry-after is honored


def test_retry_after_is_capped(tmp_path, cfg, suite, docs_text):
    def script(p, n):
        return _status_error(anthropic.RateLimitError, 429, {"retry-after": "7200"}) if n == 1 else text_response("ANSWER: 8089")

    sleeps: list[float] = []
    cells = build_cells(suite.tasks[:1], ["none"], cfg.resolve_models("small"), 1)
    asyncio.run(_runner(FakeClient(script), cfg, suite, ResultsStore(tmp_path / "r.jsonl"), RequestBudget(5), docs_text, sleeps).run(cells))
    assert sleeps == [cfg.backoff_max_seconds]


def test_retry_stops_at_budget(tmp_path, cfg, suite, docs_text):
    err = _status_error(anthropic.RateLimitError, 429)
    client = FakeClient(lambda p, n: err)
    store = ResultsStore(tmp_path / "r.jsonl")
    cells = build_cells(suite.tasks[:1], ["none"], cfg.resolve_models("small"), 1)
    summary = asyncio.run(_runner(client, cfg, suite, store, RequestBudget(2), docs_text, []).run(cells))
    assert len(client.calls) == 2
    assert summary.stopped_for_budget and summary.completed == 0


def test_retry_rules_follow_the_sdk():
    assert is_retryable(_status_error(anthropic.InternalServerError, 500))
    assert is_retryable(_status_error(anthropic.InternalServerError, 501))
    assert not is_retryable(_status_error(anthropic.InternalServerError, 500, {"x-should-retry": "false"}))
    assert is_retryable(_status_error(anthropic.BadRequestError, 400, {"x-should-retry": "true"}))
    spend = {"type": "error", "error": {"type": "rate_limit_error", "message": "cap",
                                        "details": {"error_code": "enforced_spend_limit_reached"}}}
    assert not is_retryable(_status_error(anthropic.RateLimitError, 429, body=spend))
    assert is_retryable(anthropic.APITimeoutError(request=REQUEST))


def test_x_should_retry_false_is_sent_once(tmp_path, cfg, suite, docs_text):
    err = _status_error(anthropic.InternalServerError, 500, {"x-should-retry": "false"})
    client = FakeClient(lambda p, n: err)
    cells = build_cells(suite.tasks[:1], ["none"], cfg.resolve_models("small"), 1)
    summary = asyncio.run(_runner(client, cfg, suite, ResultsStore(tmp_path / "r.jsonl"), RequestBudget(10), docs_text, []).run(cells))
    assert len(client.calls) == 1 and summary.errors == 1


def test_fatal_error_stops_the_run(tmp_path, cfg, suite, docs_text):
    cfg.concurrency = 1
    err = _status_error(anthropic.AuthenticationError, 401)
    client = FakeClient(lambda p, n: err)
    cells = build_cells(suite.tasks, ["none", "docs-file"], cfg.resolve_models("small"), 1)
    summary = asyncio.run(_runner(client, cfg, suite, ResultsStore(tmp_path / "r.jsonl"), RequestBudget(10), docs_text).run(cells))
    assert len(client.calls) == 1
    assert summary.stopped_for_error and summary.not_started == len(cells) - 1


def test_spend_cap_stops_the_run(tmp_path, cfg, suite, docs_text):
    cfg.concurrency = 1
    body = {"type": "error", "error": {"type": "rate_limit_error", "message": "cap",
                                       "details": {"error_code": "enforced_spend_limit_reached"}}}
    err = _status_error(anthropic.RateLimitError, 429, body=body)
    client = FakeClient(lambda p, n: err)
    sleeps: list[float] = []
    cells = build_cells(suite.tasks, ["none", "docs-file"], cfg.resolve_models("small"), 1)
    summary = asyncio.run(_runner(client, cfg, suite, ResultsStore(tmp_path / "r.jsonl"), RequestBudget(50), docs_text, sleeps).run(cells))
    assert len(client.calls) == 1 and sleeps == [] and summary.stopped_for_error


def test_two_bad_requests_skip_the_pair(tmp_path, cfg, suite, docs_text):
    cfg.concurrency = 1

    def script(p, n):
        if "tools" in p:  # web-fetch is rejected, none is fine
            return _status_error(anthropic.BadRequestError, 400)
        return text_response(_answer_for(p))

    client = FakeClient(script)
    tasks = suite.tasks + [Task("extra", "Which port?", [{"number": 8089}])]
    cells = build_cells(tasks, ["web-fetch", "none"], cfg.resolve_models("small"), 1)
    summary = asyncio.run(_runner(client, cfg, suite, ResultsStore(tmp_path / "r.jsonl"), RequestBudget(50), docs_text).run(cells))
    assert summary.errors == 2 and summary.not_started == 1
    assert summary.completed == 3
    assert summary.skipped_pairs == ["claude-haiku-5-5 / web-fetch"]


def test_non_retryable_error_is_recorded_and_rerun_later(tmp_path, cfg, suite, docs_text):
    err = _status_error(anthropic.BadRequestError, 400)
    client = FakeClient(lambda p, n: err)
    store = ResultsStore(tmp_path / "r.jsonl")
    cells = build_cells(suite.tasks[:1], ["none"], cfg.resolve_models("small"), 1)
    summary = asyncio.run(_runner(client, cfg, suite, store, RequestBudget(10), docs_text, []).run(cells))
    assert summary.errors == 1 and len(client.calls) == 1
    rec = store.records()[0]
    assert rec["status"] == "error" and rec["condition"] == "none" and rec["model"] == "claude-haiku-5-5"
    assert store.finished_keys() == set()


def test_unfinished_turns_are_not_graded_and_rerun(tmp_path, cfg, suite, docs_text):
    for stop in ("max_tokens", "model_context_window_exceeded"):
        client = FakeClient(lambda p, n: text_response("ANSWER: 8089", stop_reason=stop))
        store = ResultsStore(tmp_path / f"{stop}.jsonl")
        cells = build_cells(suite.tasks[:1], ["none"], cfg.resolve_models("small"), 1)
        summary = asyncio.run(_runner(client, cfg, suite, store, RequestBudget(10), docs_text).run(cells))
        rec = store.records()[0]
        assert summary.incomplete == 1 and summary.completed == 0
        assert rec["status"] == "incomplete" and rec["passed"] is None and rec["stop_reason"] == stop
        assert store.finished_keys() == set()


def test_turn_still_paused_after_the_limit_is_incomplete(tmp_path, cfg, suite, docs_text):
    client = FakeClient(lambda p, n: text_response("fetching", stop_reason="pause_turn", rid=f"msg_{n}"))
    store = ResultsStore(tmp_path / "r.jsonl")
    port = next(t for t in suite.tasks if t.id == "port")
    cells = build_cells([port], ["web-fetch"], cfg.resolve_models("small"), 1)
    asyncio.run(_runner(client, cfg, suite, store, RequestBudget(10), docs_text).run(cells))
    rec = store.records()[0]
    assert len(client.calls) == 1 + cfg.max_continuations
    assert rec["status"] == "incomplete" and rec["stop_reason"] == "pause_turn"


def test_refusal_is_graded(tmp_path, cfg, suite, docs_text):
    client = FakeClient(lambda p, n: text_response("I can't help with that.", stop_reason="refusal"))
    store = ResultsStore(tmp_path / "r.jsonl")
    cells = build_cells(suite.tasks[:1], ["none"], cfg.resolve_models("small"), 1)
    asyncio.run(_runner(client, cfg, suite, store, RequestBudget(10), docs_text).run(cells))
    rec = store.records()[0]
    assert rec["status"] == "ok" and rec["passed"] is False


def test_grading_error_keeps_the_reply(tmp_path, cfg, suite, docs_text):
    broken = Task("broken", "Which port?", [{"regex": "("}])
    client = FakeClient(lambda p, n: text_response("ANSWER: 8089"))
    store = ResultsStore(tmp_path / "r.jsonl")
    cells = build_cells([broken], ["none"], cfg.resolve_models("small"), 1)
    summary = asyncio.run(_runner(client, cfg, suite, store, RequestBudget(10), docs_text).run(cells))
    rec = store.records()[0]
    assert summary.errors == 1 and rec["status"] == "error" and rec["reply"] == "ANSWER: 8089"


def test_pause_turn_resends_the_paused_content(tmp_path, cfg, suite, docs_text):
    paused = text_response("fetching", stop_reason="pause_turn", rid="msg_a")

    def script(p, n):
        return paused if n == 1 else text_response("ANSWER: 8089", rid="msg_b")

    client = FakeClient(script)
    store = ResultsStore(tmp_path / "r.jsonl")
    port_task = next(t for t in suite.tasks if t.id == "port")
    cells = build_cells([port_task], ["web-fetch"], cfg.resolve_models("small"), 1)
    asyncio.run(_runner(client, cfg, suite, store, RequestBudget(10), docs_text).run(cells))
    assert len(client.calls) == 2
    second = client.calls[1]["messages"]
    assert second[-1] == {"role": "assistant", "content": paused.content}
    assert "container" not in client.calls[1]  # no container in the paused response
    rec = store.records()[0]
    assert rec["requests"] == 2 and rec["passed"] and rec["response_ids"] == ["msg_a", "msg_b"]
    assert rec["usage"]["input_tokens"] == 20


def test_web_fetch_through_the_sdk(tmp_path, cfg, suite, docs_text):
    """Real SDK objects: a paused turn with a container and a failed fetch, then a good fetch."""
    paused = message_body(
        [
            {"type": "server_tool_use", "id": "srvtoolu_1", "name": "web_fetch",
             "input": {"url": "https://docs.example.com/guess"}, "caller": {"type": "direct"}},
            {"type": "web_fetch_tool_result", "tool_use_id": "srvtoolu_1",
             "content": {"type": "web_fetch_tool_result_error", "error_code": "url_not_in_prior_context"}},
        ],
        stop_reason="pause_turn",
        rid="msg_a",
        container={"id": "cntr_1", "expires_at": "2026-11-27T12:00:00Z"},
        usage={"input_tokens": 5, "output_tokens": 5, "server_tool_use": {"web_fetch_requests": 1, "web_search_requests": 0}},
    )
    done = message_body(
        [
            {"type": "server_tool_use", "id": "srvtoolu_2", "name": "web_fetch",
             "input": {"url": "https://docs.example.com"}, "caller": {"type": "direct"}},
            {"type": "web_fetch_tool_result", "tool_use_id": "srvtoolu_2",
             "content": {"type": "web_fetch_result", "url": "https://docs.example.com",
                         "retrieved_at": "2026-11-27T10:00:00Z",
                         "content": {"type": "document",
                                     "source": {"type": "text", "media_type": "text/plain", "data": "port 8089"}}}},
            {"type": "text", "text": "ANSWER: 8089"},
        ],
        rid="msg_b",
    )
    client, sent = sdk_client([paused, done])
    store = ResultsStore(tmp_path / "r.jsonl")
    port = next(t for t in suite.tasks if t.id == "port")
    cells = build_cells([port], ["web-fetch"], cfg.resolve_models("small"), 1)
    asyncio.run(_runner(client, cfg, suite, store, RequestBudget(10), docs_text).run(cells))

    assert len(sent) == 2
    assert "container" not in sent[0]["body"]
    assert sent[1]["body"]["container"] == "cntr_1"  # the continuation keeps its sandbox
    assert sent[1]["body"]["tools"] == sent[0]["body"]["tools"]
    assert sent[1]["body"]["messages"][-1]["role"] == "assistant"
    rec = store.records()[0]
    assert rec["status"] == "ok" and rec["passed"]
    assert [c["caller"] for c in rec["tool_calls"]] == ["direct", "direct"]
    assert rec["tool_results"][0]["error_code"] == "url_not_in_prior_context"
    assert rec["tool_results"][1]["url"] == "https://docs.example.com"
    assert rec["tool_results"][1]["retrieved_at"] == "2026-11-27T10:00:00Z"
    assert rec["usage"]["web_fetch_requests"] == 1


def test_mcp_through_the_sdk(tmp_path, cfg, suite, docs_text):
    body = message_body(
        [
            {"type": "mcp_tool_listing", "mcp_server_name": "docs",
             "tools": [{"name": "search", "input_schema": {"type": "object"}}]},
            {"type": "mcp_tool_use", "id": "mcptoolu_1", "name": "search", "server_name": "docs", "input": {"q": "auth"}},
            {"type": "mcp_tool_result", "tool_use_id": "mcptoolu_1", "is_error": True,
             "content": [{"type": "text", "text": "server error"}]},
            {"type": "text", "text": "ANSWER: a bearer token"},
        ]
    )
    client, sent = sdk_client([body])
    store = ResultsStore(tmp_path / "r.jsonl")
    auth = next(t for t in suite.tasks if t.id == "auth")
    cells = build_cells([auth], ["mcp"], cfg.resolve_models("small"), 1)
    asyncio.run(_runner(client, cfg, suite, store, RequestBudget(10), docs_text).run(cells))
    assert cfg.mcp_beta in sent[0]["beta"].split(",")
    rec = store.records()[0]
    assert rec["passed"]  # the listing block is skipped when reading text
    assert rec["tool_calls"][0]["name"] == "search" and rec["tool_calls"][0]["server"] == "docs"
    assert rec["tool_results"] == [{"type": "mcp_tool_result", "tool_use_id": "mcptoolu_1", "is_error": True}]


def test_cell_key_is_stable():
    assert cell_key("port", "mcp", "claude-haiku-5-5", 2) == "port|mcp|claude-haiku-5-5|2"
