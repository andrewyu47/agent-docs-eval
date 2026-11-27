# agent-docs-eval

Does a piece of documentation help a coding agent answer real questions? And does the way the agent reaches that documentation matter?

This repository measures that. You give it your documentation and a set of questions with checkable answers. It asks Claude each question under four conditions and on two models, and grades every answer with plain string and number checks. Then it writes a report you can open in a browser.

The first live run was on November 27, 2026: the demo suite on both models, 336 requests, no errors and no unfinished turns. The results are below. If you try it on your own docs, start small, for example `--runs 1 --models small`.

I built it with Claude Code. I wrote it from scratch on public material. No code, task, prompt or data from the client project is in it, and the demo suite evaluates my own portfolio site.

## Why I built it

In 2026, on a contract, I built an eval that ran 15 developer tasks through coding agents under four documentation conditions on two models. A curated docs file took the small model from 11% to 89%. Fetching the live docs barely helped, and reaching them through MCP was worse for the small model than no docs at all. I wrote that up as [The score that lied](https://andrewyu.app/work/the-score-that-lied).

That code belongs to the client. This is the same kind of measurement, rebuilt in the open, so you can run it on your own docs.

## The four conditions

For each task, the model gets the same base system prompt plus one sentence that names the route, and the same question. Only the route to the docs changes.

1. **none.** The model answers from what it already knows.
2. **docs-file.** A curated docs file (Markdown or plain text) is placed in the system prompt.
3. **web-fetch.** The model may fetch pages from the docs site with Anthropic's web fetch server tool, limited to that site's domain, and it reads each page itself. It fetches the live page, not a cached copy. The site's start URL is put in the user message, because web fetch can only open URLs that already appear in the conversation.
4. **mcp.** The model may call the docs site's MCP server through the Messages API's MCP connector.

The exact tool type string, beta header, and model ids live in [config.yaml](config.yaml). [docs/NOTES.md](docs/NOTES.md) says where each one came from and when I checked it.

## Run it on your own docs in five steps

You need [uv](https://docs.astral.sh/uv/) and Python 3.12 or later. Only step 5 needs an Anthropic API key. The harness reads only `ANTHROPIC_API_KEY`. It ignores the SDK's other sign-in methods on purpose, so a run cannot start on credentials you did not mean to use.

1. **Copy the demo suite.** `cp -r suites/portfolio suites/mydocs`. Delete the copied `tasks/*.yaml`, `README.md`, and `docs-file.txt`. Then edit `suites/mydocs/suite.yaml`: set `name` to `mydocs` (it must match the folder name, and lint checks this), rewrite `system_prompt` for your subject, and set the docs file URL, the site's domain and start URL, and the MCP server URL. If your site has no MCP server, delete the `mcp` block and leave the condition out with `--conditions none,docs-file,web-fetch`.
2. **Get the docs file.** `uv run agent-docs-eval fetch-docs --suite suites/mydocs` downloads it next to `suite.yaml`. Use `--from path/to/file.md` to copy a local file instead.
3. **Write tasks.** One YAML file per task in `suites/mydocs/tasks/`, like this:

   ```yaml
   id: default-port
   question: Which port does the API listen on? Put only the number on the ANSWER line.
   grade:
     - number: 8089
     - none_of: ["443"]
   evidence: ["The API listens on port 8089"]
   ```

   The graders are `all_of`, `any_of`, `none_of`, `regex`, and `number` (with an optional `tolerance`). The model is told to end with a line that starts `ANSWER:`, and the checks read that line. `evidence` is the sentence in your docs that states the answer.
4. **Lint, then plan.** `uv run agent-docs-eval lint --suite suites/mydocs` checks, offline, that the text every check looks for and every evidence phrase appear in the docs file. If your docs changed and an answer is gone, lint fails and you fix the task before you spend anything. Lint shows the text is in the file, not that it still answers the question, which is why each task should have evidence; lint names the tasks that have none. `uv run agent-docs-eval plan --suite suites/mydocs --runs 3` prints how many requests the run will make, a rough token count, and the size of the docs file in tokens. Neither command sends a request.
5. **Run, then read the report.** `uv run agent-docs-eval run --suite suites/mydocs --runs 3 --max-requests 1000`. It prints the plan first. It will not start without `ANTHROPIC_API_KEY` or with a malformed check. It also refuses a docs file too big for a model's context window. Once started, it will not send more than `--max-requests` requests, retries included. Results land in `results/mydocs/`: an append-only `results.jsonl`, plus `summary.json`, `REPORT.md`, and `report.html`. Rebuild the report any time with `uv run agent-docs-eval report --results results/mydocs/results.jsonl`.

If a run stops for any reason, run the same command again. Finished cells are never sent again. Cells that ended in an error, or whose turn stopped before it finished, are sent again.

Start a new results file (pass `--results`) after you change a task, `suite.yaml`, or `config.yaml`. The report warns when it finds rows made under different settings, but rows for an edited task look like the old ones.

## What a run costs, in requests

A cell is one task, under one condition, on one model, in one run. Each cell is at least one request.

For the demo suite, that is 14 tasks, 4 conditions, 2 models, and 3 runs: 336 cells, so at least 336 requests. A web fetch or MCP turn can come back paused (`pause_turn`), and the runner resends it, up to 3 times by default. The other two conditions use no server tool and cannot pause. So the most the demo can send before rate-limit retries is 840. The `plan` command prints both numbers for your suite, and `--max-requests` is a hard stop.

The runner stops the whole run on an error every later request would repeat, such as a bad key or a reached spend limit. After two request errors in a row for one model and condition, it skips the rest of that pair and says so.

I do not quote dollars. Prices change, and web fetch and MCP turns pull in pages of different sizes. The token count from `plan` is an estimate built from assumptions in `config.yaml`, not a measurement. Every result line records the real token usage the API reported.

## Grading, and why there is no model grader

Every check is deterministic. Matching ignores case and runs of whitespace. A `number` check reads the first number in the answer, so "89%" passes for 89 and "189" does not. A reply with no `ANSWER:` line fails.

I left out model-graded scoring on purpose. A grader model brings its own errors and its own drift, and then the result measures two models at once. When the answer is a fact, a string or number check gives the same verdict every time, and anyone can audit it by reading the task file. The cost is that some correct answers phrased in an unexpected way will fail. The report counts the answers that had no `ANSWER:` line, so you can see when that is happening. It also counts refusals, and it keeps turns that did not finish out of the rate.

## What this does not measure

- **It grades answers to questions, not code that runs.** My contract eval checked whether the code an agent wrote actually executed. This harness asks factual questions with checkable answers. That is a narrower test, and it is easier to run on any docs.
- **The suite is small.** With 14 tasks, one task is 7 points. Treat a gap under about 15 points, two tasks, as noise.
- **Three runs per cell is a low count.** The report shows the lowest and highest single run next to each rate. That range shows only how much reruns moved. It says nothing about how a different set of 14 questions would score.
- **The model is not a full coding agent here.** It is one Messages API conversation with, at most, one docs tool. Claude Code and other agents have more tools and more turns.
- **web-fetch and mcp depend on a live site.** If the site is down or slow on the day you run, those conditions measure that too. Each result line keeps every tool call and whether it succeeded, and the report counts the failures, so you can tell a wrong answer from a site that did not respond.

## Results

One run of the demo suite, November 27, 2026. Models `claude-haiku-5-5` and `claude-opus-5-5`, effort medium, 14 tasks, 3 runs per cell, docs file SHA-256 starting `b7ea698c8bad`. It used 336 requests, about 2.5 million input tokens and 66,000 output tokens, and 146 web fetches.

| Condition | small (claude-haiku-5-5) | large (claude-opus-5-5) |
| :--- | ---: | ---: |
| No docs | 0% (0/42) | 0% (0/42) |
| Docs file | 100% (42/42) | 100% (42/42) |
| Web fetch | 93% (39/42) | 100% (42/42) |
| MCP | 100% (42/42) | 100% (42/42) |

Read it for what it is. The questions are facts about one person's work, which no model could know, so the no-docs zero is expected and says nothing about documentation in general. What the run shows is that the harness works end to end on the live API, that every route to these docs carried the answers, and that the small model missed three answers when it had to find the pages itself. The full report, with every task, is [results/portfolio/REPORT.md](results/portfolio/REPORT.md), and every graded answer is in [results/portfolio/results.jsonl](results/portfolio/results.jsonl).

## The demo suite

[suites/portfolio](suites/portfolio) asks questions about my own work, answered by my site's [llms-full.txt](https://andrewyu.app/llms-full.txt), the site itself, and its MCP server at `https://andrewyu.app/mcp`. Its README explains the tasks and the one rule that matters before a run: lint has to pass against the deployed docs file.

## Development

```bash
uv sync
uv run pytest
```

The tests run offline with fake clients. They check the request each condition builds against the SDK's own type definitions, and they read the tool type and beta header off the wire through a mock transport. Responses with real SDK objects for web fetch and MCP blocks cover a paused turn that keeps its container, a failed fetch, and an MCP tool error. The tests also cover the graders, the retry rules, resuming from a partial results file, the request cap, the report math, and lint against a small fixture docs file.

## License

MIT. See [LICENSE](LICENSE).
