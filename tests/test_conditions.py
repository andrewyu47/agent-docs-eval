"""Request construction for each condition.

The strings asserted here were checked against the public docs and the
installed SDK on 2026-11-27 (see docs/NOTES.md). If the API moves, change
config.yaml and these tests together. Nothing here proves the live API
accepts the combination.
"""

from __future__ import annotations

import asyncio
import json
from typing import get_args

import anthropic
import httpx2
import pytest
from anthropic.types import WebFetchTool20260318Param
from anthropic.types.anthropic_beta_param import AnthropicBetaParam
from anthropic.types.beta import BetaMCPToolsetParam, BetaRequestMCPServerURLDefinitionParam
from pydantic import TypeAdapter, ValidationError

from agent_docs_eval.conditions import build_request

WEB_FETCH_TYPE = "web_fetch_20260318"
MCP_BETA = "mcp-client-2026-09-15"


def test_config_pins_verified_strings(cfg):
    assert cfg.web_fetch_tool_type == WEB_FETCH_TYPE
    assert cfg.mcp_beta == MCP_BETA
    assert cfg.models["small"].id == "claude-haiku-5-5"
    assert cfg.models["large"].id == "claude-opus-5-5"


@pytest.mark.parametrize("condition", ["none", "docs-file", "web-fetch", "mcp"])
def test_shared_shape(cfg, suite, docs_text, condition):
    model = cfg.models["small"]
    _, params = build_request(cfg, suite, suite.tasks[0], condition, model, docs_text)
    assert params["model"] == "claude-haiku-5-5"
    assert params["max_tokens"] == cfg.max_tokens
    assert params["output_config"] == {"effort": "medium"}
    assert params["system"].startswith(suite.system_prompt)
    assert suite.tasks[0].question in params["messages"][0]["content"]
    # Sampling parameters and thinking budgets are rejected on current models.
    for banned in ("temperature", "top_p", "top_k", "thinking"):
        assert banned not in params


def test_none(cfg, suite, docs_text):
    use_beta, params = build_request(cfg, suite, suite.tasks[0], "none", cfg.models["small"], docs_text)
    assert use_beta is False
    assert "tools" not in params and "betas" not in params and "mcp_servers" not in params
    assert "<docs>" not in params["system"]


def test_docs_file(cfg, suite, docs_text):
    use_beta, params = build_request(cfg, suite, suite.tasks[0], "docs-file", cfg.models["small"], docs_text)
    assert use_beta is False
    assert f"<docs>\n{docs_text}\n</docs>" in params["system"]
    assert "tools" not in params


def test_docs_file_needs_text(cfg, suite):
    with pytest.raises(ValueError):
        build_request(cfg, suite, suite.tasks[0], "docs-file", cfg.models["small"], None)


def test_web_fetch(cfg, suite, docs_text):
    use_beta, params = build_request(cfg, suite, suite.tasks[0], "web-fetch", cfg.models["small"], docs_text)
    assert use_beta is False
    assert params["tools"] == [
        {
            "type": WEB_FETCH_TYPE,
            "name": "web_fetch",
            "allowed_domains": ["docs.example.com"],
            "max_uses": cfg.web_fetch_max_uses,
            "max_content_tokens": cfg.web_fetch_max_content_tokens,
            "allowed_callers": ["direct"],
            "use_cache": False,
        }
    ]
    # Web fetch only opens URLs already in the conversation: the start URL
    # has to be in the user message.
    assert "https://docs.example.com" in params["messages"][0]["content"]
    assert "betas" not in params
    assert "<docs>" not in params["system"]


def test_mcp(cfg, suite, docs_text):
    use_beta, params = build_request(cfg, suite, suite.tasks[0], "mcp", cfg.models["small"], docs_text)
    assert use_beta is True
    assert params["betas"] == [MCP_BETA]
    assert params["mcp_servers"] == [{"type": "url", "url": "https://docs.example.com/mcp", "name": "docs"}]
    assert params["tools"] == [{"type": "mcp_toolset", "mcp_server_name": "docs"}]
    assert "<docs>" not in params["system"]


def test_unknown_condition(cfg, suite):
    with pytest.raises(ValueError):
        build_request(cfg, suite, suite.tasks[0], "rag", cfg.models["small"], None)


def test_mcp_needs_a_url(cfg, suite):
    suite.mcp_url = None
    with pytest.raises(ValueError):
        build_request(cfg, suite, suite.tasks[0], "mcp", cfg.models["small"], None)


def test_strings_are_known_to_the_installed_sdk(cfg, suite):
    """The SDK forwards any string, so check each value against its own type definitions."""
    small = cfg.models["small"]
    _, wf = build_request(cfg, suite, suite.tasks[0], "web-fetch", small, None)
    TypeAdapter(WebFetchTool20260318Param).validate_python(wf["tools"][0], strict=True)
    _, mcp = build_request(cfg, suite, suite.tasks[0], "mcp", small, None)
    TypeAdapter(BetaMCPToolsetParam).validate_python(mcp["tools"][0], strict=True)
    TypeAdapter(BetaRequestMCPServerURLDefinitionParam).validate_python(mcp["mcp_servers"][0], strict=True)
    literal = next(a for a in get_args(AnthropicBetaParam) if a is not str)
    assert cfg.mcp_beta in get_args(literal)
    # A made-up tool type fails the same check.
    with pytest.raises(ValidationError):
        TypeAdapter(WebFetchTool20260318Param).validate_python({**wf["tools"][0], "type": "web_fetch_99999999"}, strict=True)


@pytest.mark.parametrize("condition", ["none", "docs-file", "web-fetch", "mcp"])
def test_sdk_sends_what_we_built(cfg, suite, docs_text, condition):
    """Push each request through the real SDK into a mock transport and read the wire."""
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        body = {
            "id": "msg_fake",
            "type": "message",
            "role": "assistant",
            "model": "claude-haiku-5-5",
            "content": [{"type": "text", "text": "ANSWER: 8089"}],
            "stop_reason": "end_turn",
            "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1},
        }
        return httpx2.Response(200, json=body, headers={"request-id": "req_fake"})

    client = anthropic.AsyncAnthropic(
        api_key="test-not-a-real-key",
        max_retries=0,
        http_client=anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler)),
    )
    use_beta, params = build_request(cfg, suite, suite.tasks[0], condition, cfg.models["small"], docs_text)
    create = client.beta.messages.create if use_beta else client.messages.create
    asyncio.run(create(**params))

    assert len(seen) == 1
    req = seen[0]
    sent = json.loads(req.content)
    beta_header = req.headers.get("anthropic-beta", "")
    if condition == "mcp":
        assert MCP_BETA in beta_header.split(",")
        assert sent["mcp_servers"][0]["url"] == suite.mcp_url
        assert sent["tools"][0]["type"] == "mcp_toolset"
    else:
        assert MCP_BETA not in beta_header
    if condition == "web-fetch":
        assert sent["tools"][0]["type"] == WEB_FETCH_TYPE
        assert sent["tools"][0]["allowed_callers"] == ["direct"]
        assert sent["tools"][0]["use_cache"] is False
    if condition in ("none", "docs-file"):
        assert "tools" not in sent
    assert sent["output_config"] == {"effort": "medium"}
