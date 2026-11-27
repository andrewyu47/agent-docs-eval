"""Count what a run will send, before it sends anything."""

from __future__ import annotations

from dataclasses import dataclass, field

from .conditions import build_request, system_prompt
from .config import Config, ModelConfig, Suite
from .runner import Cell, build_cells

# Only a turn with a server tool can come back paused, so only these
# conditions can need continuation requests.
PAUSING = {"web-fetch", "mcp"}

# Refuse a docs-file run when one request would fill more than this share of
# the model's context window. Past the window the API rejects every request.
CONTEXT_SHARE_LIMIT = 0.9


@dataclass
class Plan:
    cells: int
    already_done: int
    to_run: int
    min_requests: int
    max_requests_no_retries: int
    est_input_tokens: int
    est_output_tokens: int
    by_condition: dict[str, int]
    docs_tokens: int | None = None
    notes: list[str] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)

    def lines(self, models: list[ModelConfig], conditions: list[str], runs: int, tasks: int) -> list[str]:
        model_names = ", ".join(f"{m.alias} ({m.id})" for m in models)
        out = [
            f"Tasks: {tasks}   Conditions: {', '.join(conditions)}   Models: {model_names}   Runs: {runs}",
            f"Cells: {self.cells}  (already finished: {self.already_done}, to run: {self.to_run})",
            f"Requests: at least {self.min_requests}, at most {self.max_requests_no_retries} before retries"
            " (a web-fetch or mcp cell can resend after pause_turn; rate-limit retries add more)",
            f"Rough tokens: about {self.est_input_tokens:,} input and {self.est_output_tokens:,} output"
            " (an estimate from config.yaml assumptions, not a measurement)",
            "Cells to run by condition: " + ", ".join(f"{k} {v}" for k, v in self.by_condition.items()),
        ]
        if self.docs_tokens is not None:
            out.append(f"Docs file: about {self.docs_tokens:,} tokens in every docs-file request.")
        out += self.notes
        out += [f"Problem: {b}" for b in self.blockers]
        return out


def _chars_per_token(cfg: Config) -> float:
    return cfg.estimate.get("chars_per_token", 3) or 3


def estimate_input_tokens(cfg: Config, suite: Suite, cell: Cell, docs_text: str | None) -> int:
    _, params = build_request(cfg, suite, cell.task, cell.condition, cell.model, docs_text or "")
    chars = len(params["system"]) + sum(len(m["content"]) for m in params["messages"])
    tokens = int(chars / _chars_per_token(cfg))
    if cell.condition == "web-fetch":
        tokens += int(cfg.estimate.get("web_fetch_tokens_per_request", 15000))
    elif cell.condition == "mcp":
        tokens += int(cfg.estimate.get("mcp_tokens_per_request", 4000))
    return tokens


def make_plan(
    cfg: Config,
    suite: Suite,
    models: list[ModelConfig],
    conditions: list[str],
    runs: int,
    docs_text: str | None,
    finished: set[str] | None = None,
) -> Plan:
    cells = build_cells(suite.tasks, conditions, models, runs)
    finished = finished or set()
    todo = [c for c in cells if c.key not in finished]
    by_condition: dict[str, int] = {c: 0 for c in conditions}
    est_in = 0
    for c in todo:
        by_condition[c.condition] += 1
        est_in += estimate_input_tokens(cfg, suite, c, docs_text)
    est_out = int(len(todo) * cfg.estimate.get("output_tokens_per_request", 1500))
    max_requests = sum(1 + (cfg.max_continuations if c.condition in PAUSING else 0) for c in todo)
    plan = Plan(
        cells=len(cells),
        already_done=len(cells) - len(todo),
        to_run=len(todo),
        min_requests=len(todo),
        max_requests_no_retries=max_requests,
        est_input_tokens=est_in,
        est_output_tokens=est_out,
        by_condition=by_condition,
    )
    if "docs-file" in conditions and docs_text is not None:
        size = int(len(system_prompt(suite, "docs-file", docs_text)) / _chars_per_token(cfg))
        plan.docs_tokens = size
        for m in models:
            if m.context_window and size > CONTEXT_SHARE_LIMIT * m.context_window:
                plan.blockers.append(
                    f"the docs file is about {size:,} tokens, more than {CONTEXT_SHARE_LIMIT:.0%} of"
                    f" {m.id}'s {m.context_window:,} token window. Shorten it or leave out docs-file."
                )
            elif m.long_prompt_tokens and size > m.long_prompt_tokens:
                plan.notes.append(
                    f"Note: {m.id} bills prompts over {m.long_prompt_tokens:,} tokens at its long-prompt rate,"
                    " so every docs-file request on it costs more."
                )
    return plan
