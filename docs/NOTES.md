# Notes: where each pinned value came from

Every string the harness sends to the API is in `config.yaml`. This file records where each one came from and when it was checked. No request has been sent to the live API with these settings. "Installed SDK" means the `anthropic` package in this repo's `.venv`, read offline.

## SDK

- **`anthropic` 2.14.0**, pinned as `anthropic>=2.14,<3` and locked in `uv.lock`. Source: https://pypi.org/project/anthropic/ (2.14.0, released 2026-11-24) and the installed package.
- The v2 SDK is built on `httpx2`, not `httpx`. The tests build a mock transport with `httpx2.MockTransport` and pass it through `anthropic.DefaultAsyncHttpxClient(transport=...)`. Observed in the installed SDK on 2026-11-27.
- By default the SDK retries a failed request twice: connection errors, timeouts, and statuses 408, 409, 429 and 500 or above, unless the response's `x-should-retry` header says otherwise (https://platform.claude.com/docs/en/api/errors#retries). The budget would never see those attempts, so the CLI sets `max_retries=0` and the runner applies the same rules and counts each one.
- The runner does not retry the spend-cap 429 (`error_code` `enforced_spend_limit_reached`), which has no `retry-after` header and fails until access resumes (https://platform.claude.com/docs/en/api/rate-limits#reaching-your-spend-cap). That error, a 401, a 402, or a 403 stops the whole run, since every later cell would repeat it.
- Non-streaming requests: the SDK raises before sending when it expects a request to run past ten minutes, which with these settings means `max_tokens` above 21,333 (`_base_client.py` in the installed SDK, and https://platform.claude.com/docs/en/api/errors#long-requests). `load_config` refuses a larger value.

## Models

- Small: **`claude-haiku-5-5`**. Large: **`claude-opus-5-5`**. Source: https://platform.claude.com/docs/en/models/overview, Claude API ID row, read 2026-11-27.
- Both are set to `effort: medium` through `output_config`. Medium is the default on both, so sending it changes nothing; it is there so the setting is written down. Thinking is on by default on both and is not configured. Both reject `temperature`, `top_p`, and `top_k` under API version 2026-10-21, even at their default values. Source: the same page, Thinking and Default effort rows, and https://platform.claude.com/docs/en/api/migration-2026-10-21#sampling-parameters.
- Context window: 1M tokens on both (same page). Claude Haiku 5.5 bills prompts over 100,000 tokens at a higher rate (https://platform.claude.com/docs/en/models/haiku-5-5/overview, pricing, read 2026-11-27). `plan` prints the docs file's size, notes the higher rate, and `run` refuses a docs file over 90% of a model's window.
- Characters per token: `plan` assumes 3. Both models use the newer tokenizer, which counts the same text as about 30 percent more tokens than Claude Haiku 4.5 did (https://platform.claude.com/docs/en/models/haiku-5-5/overview, read 2026-11-27), and the old rule of thumb was 4. One reviewer quoted a figure near 2.5 from the models overview, which I could not find on that page, so the estimate may still run low.
- I did not turn on server-side refusal fallbacks. A fallback answers with a different model inside the same call, and that would put another model's answer in this model's column. A refusal is graded as an answer, and the report counts refusals per model and condition.

## Stop reasons

- Only a turn that ended with `end_turn`, `stop_sequence`, or `refusal` is graded. A turn that ended at `max_tokens`, at `model_context_window_exceeded`, or still paused after `max_continuations` is written with status `incomplete`, kept out of the rate, counted in the report, and sent again on the next run. Source: https://platform.claude.com/docs/en/build-with-claude/handling-stop-reasons.

## Web fetch

- Tool type **`web_fetch_20260318`**, name `web_fetch`. Source: https://platform.claude.com/docs/en/agents-and-tools/tool-use/web-fetch-tool, read 2026-11-27. The page lists `web_fetch_20260309`, `web_fetch_20260209`, and `web_fetch_20250910` as still available. The installed SDK has a `WebFetchTool20260318Param` type with `type: Literal["web_fetch_20260318"]`.
- **Disagreement:** the reference notes bundled with Claude Code (cached 2026-11-03) named `web_fetch_20260209` as the current type. The live page is newer and the SDK agrees with it, so I followed the page.
- No beta header, plain `client.messages.create`. Source: same page.
- **`allowed_callers: ["direct"]`.** From `web_fetch_20260209` on, the tool by default is called from code the model writes in a sandbox the API starts for the request, and the model reads only what that code prints (dynamic filtering). That would make this condition measure the model's filtering code too, and a model without programmatic tool calling gets a validation error. With `["direct"]` the model reads each fetched page itself. Source: https://platform.claude.com/docs/en/agents-and-tools/tool-use/server-tools#zdr-and-allowed-callers. Each tool call's `caller` is kept in the result line.
- **`use_cache: false`.** Web fetch serves cached pages by default, and cached content may not match the live page. False fetches the live page, so this condition reads the same site the docs file was linted against. It needs `web_fetch_20260309` or later. Source: same web fetch page, Fetch results. Each result keeps its `retrieved_at`.
- Other parameters: `allowed_domains` (the suite's domain), `max_uses`, `max_content_tokens`. All five are in the installed SDK's param type, and a test validates the built tool against it.
- "Claude can only fetch URLs that have previously appeared in the conversation" (same page). The tool cannot fetch a URL that appears only in the system prompt or only in Claude's own output. That is why the web-fetch condition puts the start URL in the user message. A fetch of any other URL the model guesses fails with `url_not_in_prior_context`, and the result line records that error code.
- A failed fetch comes back as HTTP 200 with a `web_fetch_tool_result_error` block (same page, Errors). The runner records its `error_code`, and the report counts tool errors per model and condition.
- A long server-tool turn can end with `stop_reason: "pause_turn"`. The runner resends the conversation with the paused assistant content unchanged, up to `max_continuations` times. If the paused response has a container, the runner sends its id back, so the turn keeps its sandbox. With `["direct"]` there should be none, but the runner handles it either way. Source: https://platform.claude.com/docs/en/agents-and-tools/tool-use/server-tools#the-server-side-loop-and-pause-turn.

## MCP connector

- Beta header **`mcp-client-2026-09-15`**, through `client.beta.messages.create(..., betas=[...])`. Source: https://platform.claude.com/docs/en/agents-and-tools/mcp-connector, read 2026-11-27. The installed SDK lists the value in `AnthropicBetaParam`, and a test checks that.
- This harness runs against the Claude API only. Claude Platform on AWS and Microsoft Foundry accept only `mcp-client-2025-11-20` and need their own client classes.
- Request shape: `mcp_servers=[{"type": "url", "url": ..., "name": ...}]` and `tools=[{"type": "mcp_toolset", "mcp_server_name": <same name>}]`. Both halves are required. Source: same page.
- Response blocks: with this header each response starts with an `mcp_tool_listing` block, the tool list the API read from the server, followed by `mcp_tool_use` and `mcp_tool_result` for each call. The runner reads blocks by type, so the listing is skipped, and it goes back unchanged on a continuation. The runner records each `mcp_tool_use` and whether each `mcp_tool_result` had `is_error`. Source: same page, "Pin an MCP server's tool list" and "Response content types".
- The server must be reachable from Anthropic over public HTTPS, so a localhost server cannot be used. Source: same page, Limitations, and the `url` field ("Must start with `https://`").

## Things not verified

- No request has been sent to the live API with these settings. The tests show the SDK sends these values unchanged and puts the beta header on the wire. The SDK does not validate them, so a second test checks each one against the SDK's own type definitions. Neither proves the API accepts the combination.
- On 2026-11-27 I compared `suites/portfolio/docs-file.txt` with https://andrewyu.app/llms-full.txt. The live file differed in wording only, I applied those edits, and the two are now the same bytes. Lint passes on it. I did not call the site's `/mcp` server.
- The token estimates in `plan` come from the `estimate` block in `config.yaml`. They are assumptions.
