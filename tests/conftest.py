from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx2
import pytest

from agent_docs_eval.config import load_config, load_suite

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def cfg():
    return load_config()


@pytest.fixture
def suite():
    return load_suite(FIXTURES / "mini")


@pytest.fixture
def docs_text(suite):
    return suite.read_docs()


def text_response(text: str, stop_reason: str = "end_turn", rid: str = "msg_1") -> SimpleNamespace:
    return SimpleNamespace(
        id=rid,
        content=[SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=text)],
        stop_reason=stop_reason,
        usage=SimpleNamespace(input_tokens=10, output_tokens=5, cache_read_input_tokens=0, cache_creation_input_tokens=0),
    )


class FakeEndpoint:
    def __init__(self, owner: "FakeClient"):
        self.owner = owner

    async def create(self, **params: Any):
        self.owner.calls.append(params)
        item = self.owner.script(params, len(self.owner.calls))
        if isinstance(item, BaseException):
            raise item
        return item


class FakeClient:
    """Stands in for anthropic.AsyncAnthropic. `script(params, n)` returns a response or an exception."""

    def __init__(self, script):
        self.script = script
        self.calls: list[dict[str, Any]] = []
        self.messages = FakeEndpoint(self)
        self.beta = SimpleNamespace(messages=FakeEndpoint(self))


def message_body(content: list[dict[str, Any]], stop_reason: str = "end_turn", rid: str = "msg_fake", **extra: Any) -> dict[str, Any]:
    body = {
        "id": rid,
        "type": "message",
        "role": "assistant",
        "model": "claude-haiku-5-5",
        "content": content,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }
    body.update(extra)
    return body


def sdk_client(bodies: list[dict[str, Any]]) -> tuple[anthropic.AsyncAnthropic, list[dict[str, Any]]]:
    """A real SDK client whose transport answers with `bodies` in order. Returns it and the sent request bodies."""
    sent: list[dict[str, Any]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append({"body": json.loads(request.content), "beta": request.headers.get("anthropic-beta", "")})
        return httpx2.Response(200, json=bodies[len(sent) - 1], headers={"request-id": f"req_{len(sent)}"})

    client = anthropic.AsyncAnthropic(
        api_key="test-not-a-real-key",
        max_retries=0,
        http_client=anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler)),
    )
    return client, sent
