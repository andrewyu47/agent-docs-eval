"""Build the Messages API request for one task under one condition.

Every condition sends the same base system prompt and the same question. The
system prompt gains one sentence that names the route, and the only other
difference is how the model can reach the docs:

    none       nothing extra
    docs-file  the docs file, appended to the system prompt
    web-fetch  Anthropic's web fetch server tool, limited to the site's domain
    mcp        the site's MCP server, through the Messages API MCP connector

build_request returns (use_beta, params). The runner calls
client.beta.messages.create(**params) when use_beta is true and
client.messages.create(**params) otherwise.
"""

from __future__ import annotations

from typing import Any

from .config import CONDITIONS, Config, ModelConfig, Suite, Task

ANSWER_INSTRUCTION = (
    "Answer the question. Then end your reply with one line that starts with "
    '"ANSWER:" followed by only the short answer, with no explanation.'
)

CONDITION_NOTES = {
    "none": "",
    "docs-file": "The documentation for this subject is below, between <docs> tags.",
    "web-fetch": "You can fetch pages from the documentation site at {start_url} with the web_fetch tool.",
    "mcp": "You can call the documentation site's tools through its MCP server.",
}


def system_prompt(suite: Suite, condition: str, docs_text: str | None) -> str:
    parts = [suite.system_prompt]
    note = CONDITION_NOTES[condition].format(start_url=suite.start_url)
    if note:
        parts.append(note)
    if condition == "docs-file":
        if docs_text is None:
            raise ValueError("docs-file condition needs the docs text")
        parts.append(f"<docs>\n{docs_text}\n</docs>")
    return "\n\n".join(parts)


def user_message(suite: Suite, task: Task, condition: str) -> str:
    text = f"{task.question}\n\n{ANSWER_INSTRUCTION}"
    if condition == "web-fetch":
        # Web fetch can only open URLs that already appear in the conversation,
        # so the start URL has to be in a user message, not only in the system prompt.
        text = f"Documentation site: {suite.start_url}\n\n{text}"
    return text


def web_fetch_tool(cfg: Config, suite: Suite) -> dict[str, Any]:
    tool: dict[str, Any] = {
        "type": cfg.web_fetch_tool_type,
        "name": "web_fetch",
        "allowed_domains": [suite.site_domain],
        "max_uses": cfg.web_fetch_max_uses,
    }
    if cfg.web_fetch_max_content_tokens:
        tool["max_content_tokens"] = int(cfg.web_fetch_max_content_tokens)
    if cfg.web_fetch_allowed_callers:
        tool["allowed_callers"] = list(cfg.web_fetch_allowed_callers)
    if cfg.web_fetch_use_cache is not None:
        tool["use_cache"] = bool(cfg.web_fetch_use_cache)
    return tool


def build_request(
    cfg: Config,
    suite: Suite,
    task: Task,
    condition: str,
    model: ModelConfig,
    docs_text: str | None = None,
) -> tuple[bool, dict[str, Any]]:
    if condition not in CONDITIONS:
        raise ValueError(f"Unknown condition {condition!r}. Use one of {CONDITIONS}")
    params: dict[str, Any] = {
        "model": model.id,
        "max_tokens": cfg.max_tokens,
        "system": system_prompt(suite, condition, docs_text),
        "messages": [{"role": "user", "content": user_message(suite, task, condition)}],
    }
    if model.effort:
        params["output_config"] = {"effort": model.effort}

    use_beta = False
    if condition == "web-fetch":
        params["tools"] = [web_fetch_tool(cfg, suite)]
    elif condition == "mcp":
        if not suite.mcp_url:
            raise ValueError(f"The mcp condition needs mcp.url in {suite.root / 'suite.yaml'}")
        use_beta = True
        params["betas"] = [cfg.mcp_beta]
        params["mcp_servers"] = [{"type": "url", "url": suite.mcp_url, "name": cfg.mcp_server_name}]
        params["tools"] = [{"type": "mcp_toolset", "mcp_server_name": cfg.mcp_server_name}]
    return use_beta, params
