# Demo suite: my portfolio

This suite treats my portfolio site as the documentation under test.

- **Docs file:** https://andrewyu.app/llms-full.txt, with a copy in `docs-file.txt` so lint and the docs-file condition work offline.
- **Site, for web-fetch:** https://andrewyu.app, and fetches are limited to `andrewyu.app`.
- **MCP server:** https://andrewyu.app/mcp. It is read-only and has three tools: `search_portfolio`, `get_case_study`, and `list_work`.

## Before any run: lint against the deployed docs file

The site's wording still changes, and `docs-file.txt` is a snapshot. A task whose answer has gone from the live docs file measures nothing, so refresh the copy and lint it before you spend a request:

```bash
uv run agent-docs-eval fetch-docs --suite suites/portfolio
uv run agent-docs-eval lint --suite suites/portfolio
```

Lint must pass. If it fails, fix the task or the site first. On 2026-11-27 the snapshot here was the same, byte for byte, as the live file, and lint passed on it.

The web-fetch and mcp conditions reach the live site during a run. Check that both addresses answer before you start.

## The tasks

There are 14 tasks in `tasks/`. Every answer is a stable fact from the site, and each task names the sentence or table row that states it in `evidence`. None of the answers is in a prompt: a condition's prompt gives the site's address or its tool list, so I left out questions about the MCP server's address and tool names.

Most of them a model cannot answer from general knowledge alone, so the none condition is a floor for this suite. Several have a tempting wrong answer on purpose, and those tasks fail an answer that names the wrong number, even beside the right one:

- `eval-small-docs-file` asks for the small model's score with the docs file (89%). The large model's 100% sits in the same table row.
- `eval-large-no-docs` asks for the large model's score with no docs (84%). The small model's 11% is the number people remember.
- `dojo-intensive-size` (about 70) and `dojo-people-taught` (103) are easy to swap.
- `dojo-lessons` (49) and `dojo-videos` (46) are close numbers in one sentence.

A `number` check reads the first number on the ANSWER line, so each number question asks for the number only. An answer that leads with another number, such as "40 of 45 runs (89%)", fails. The percentage tasks allow 0.5 either way, so 88.9% passes for 89. `eval-small-mcp` uses a pattern, because "Claude Haiku 4.5 passed 4% of runs" would put 4.5 first.

The site's llms-full.txt drops the underscores from identifiers, so it prints `searchportfolio` where the site's pages print `search_portfolio`. An eval of docs for agents should not pass the stripped spelling, which is a second reason the tool-name question is out until the file keeps them.
