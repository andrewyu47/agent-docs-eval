"""Run the grid of cells: task x condition x model x run.

Results go to an append-only JSONL file, one line per attempted cell. A cell
counts as finished when the model finished its turn and the answer was graded
(status "ok"). On restart the runner reads the file and skips finished cells,
so an interrupted run picks up where it stopped. Two kinds of line are tried
again on the next run: "error" (the API or the grader raised) and "incomplete"
(the turn stopped before it finished, for example at max_tokens or still
paused after max_continuations).

Every request, including retries and pause_turn continuations, takes one unit
from a RequestBudget. When the budget is spent no further request is sent.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import random
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable

import anthropic

from .conditions import build_request
from .config import Config, ModelConfig, Suite, Task
from .grading import grade

# A turn that ended with one of these produced an answer to grade. Anything
# else (max_tokens, pause_turn, model_context_window_exceeded, ...) did not.
ANSWERED = {"end_turn", "stop_sequence", "refusal"}

# Errors that every later request would repeat. The run stops on the first one.
FATAL_STATUS = {401, 402, 403}
SPEND_CAP_CODE = "enforced_spend_limit_reached"
# Two of these in a row for one model and condition skip the rest of that pair.
BAD_REQUEST_STATUS = {400, 404}


class BudgetExhausted(Exception):
    """Raised when a request would go past --max-requests."""


@dataclass
class RequestBudget:
    max_requests: int
    used: int = 0

    def take(self) -> None:
        if self.used >= self.max_requests:
            raise BudgetExhausted(f"--max-requests {self.max_requests} reached")
        self.used += 1


@dataclass(frozen=True)
class Cell:
    task: Task
    condition: str
    model: ModelConfig
    run: int

    @property
    def key(self) -> str:
        return cell_key(self.task.id, self.condition, self.model.id, self.run)


def cell_key(task_id: str, condition: str, model_id: str, run: int) -> str:
    return f"{task_id}|{condition}|{model_id}|{run}"


def build_cells(
    tasks: Iterable[Task], conditions: Iterable[str], models: Iterable[ModelConfig], runs: int
) -> list[Cell]:
    """Order: run first, so a run stopped halfway has even coverage across conditions."""
    tasks, conditions, models = list(tasks), list(conditions), list(models)
    return [
        Cell(task=t, condition=c, model=m, run=r)
        for r in range(1, runs + 1)
        for m in models
        for c in conditions
        for t in tasks
    ]


class ResultsStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)

    def records(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        out = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                # A line cut off by a crash mid-write. Ignore it; the cell reruns.
                continue
        return out

    def finished_keys(self) -> set[str]:
        return {r["key"] for r in self.records() if r.get("status") == "ok"}

    def append(self, record: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # A crash can leave a partial last line with no newline. Start a new
        # line first, so this record is not glued to it and lost.
        needs_newline = False
        if self.path.exists() and self.path.stat().st_size > 0:
            with self.path.open("rb") as f:
                f.seek(-1, 2)
                needs_newline = f.read(1) != b"\n"
        with self.path.open("a", encoding="utf-8") as f:
            if needs_newline:
                f.write("\n")
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
            f.flush()


def is_retryable(exc: BaseException) -> bool:
    """The SDK's own retry rules, applied here so the budget counts every attempt."""
    if isinstance(exc, anthropic.APIStatusError):
        hint = exc.response.headers.get("x-should-retry")
        if hint in ("true", "false"):
            return hint == "true"
        if getattr(exc, "error_code", None) == SPEND_CAP_CODE:
            return False
        return exc.status_code in (408, 409, 429) or exc.status_code >= 500
    return isinstance(exc, anthropic.APIConnectionError)  # APITimeoutError is a subclass


def is_fatal(exc: BaseException) -> bool:
    """An error no later cell can avoid: bad key, no access, or the spend cap."""
    if not isinstance(exc, anthropic.APIStatusError):
        return False
    return exc.status_code in FATAL_STATUS or getattr(exc, "error_code", None) == SPEND_CAP_CODE


def retry_after_seconds(exc: BaseException) -> float | None:
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if not headers:
        return None
    value = headers.get("retry-after")
    try:
        return float(value) if value is not None else None
    except ValueError:
        return None


def _get(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _caller(block: Any) -> str | None:
    caller = _get(block, "caller")
    return _get(caller, "type") if caller is not None else None


def summarize_responses(responses: list[Any]) -> dict[str, Any]:
    text_parts: list[str] = []
    tool_calls: list[dict[str, Any]] = []
    tool_results: list[dict[str, Any]] = []
    usage = {
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
        "web_fetch_requests": 0,
    }
    for resp in responses:
        for block in _get(resp, "content", []) or []:
            btype = _get(block, "type")
            if btype == "text":
                text_parts.append(_get(block, "text", ""))
            elif btype == "server_tool_use":
                tool_calls.append(
                    {"type": btype, "id": _get(block, "id"), "name": _get(block, "name"),
                     "caller": _caller(block), "input": _get(block, "input")}
                )
            elif btype == "mcp_tool_use":
                tool_calls.append(
                    {"type": btype, "id": _get(block, "id"), "name": _get(block, "name"),
                     "server": _get(block, "server_name"), "input": _get(block, "input")}
                )
            elif btype == "web_fetch_tool_result":
                c = _get(block, "content")
                failed = _get(c, "type") == "web_fetch_tool_result_error"
                tool_results.append(
                    {"type": btype, "tool_use_id": _get(block, "tool_use_id"),
                     "url": None if failed else _get(c, "url"),
                     "retrieved_at": None if failed else _get(c, "retrieved_at"),
                     "error_code": _get(c, "error_code") if failed else None}
                )
            elif btype == "mcp_tool_result":
                tool_results.append(
                    {"type": btype, "tool_use_id": _get(block, "tool_use_id"),
                     "is_error": bool(_get(block, "is_error"))}
                )
        u = _get(resp, "usage")
        if u is not None:
            for k in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"):
                usage[k] += int(_get(u, k, 0) or 0)
            stu = _get(u, "server_tool_use")
            if stu is not None:
                usage["web_fetch_requests"] += int(_get(stu, "web_fetch_requests", 0) or 0)
    last = responses[-1] if responses else None
    return {
        "reply": "\n".join(p for p in text_parts if p),
        "tool_calls": tool_calls,
        "tool_results": tool_results,
        "usage": usage,
        "stop_reason": _get(last, "stop_reason"),
        "response_ids": [_get(r, "id") for r in responses],
    }


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


Sleep = Callable[[float], Awaitable[None]]


@dataclass
class RunSummary:
    skipped: int = 0
    completed: int = 0
    incomplete: int = 0
    errors: int = 0
    not_started: int = 0
    requests_used: int = 0
    stopped_for_budget: bool = False
    stopped_for_error: str | None = None
    skipped_pairs: list[str] = field(default_factory=list)


class Runner:
    def __init__(
        self,
        client: Any,
        cfg: Config,
        suite: Suite,
        store: ResultsStore,
        budget: RequestBudget,
        docs_text: str | None,
        sleep: Sleep = asyncio.sleep,
        log: Callable[[str], None] = print,
    ):
        self.client = client
        self.cfg = cfg
        self.suite = suite
        self.store = store
        self.budget = budget
        self.docs_text = docs_text
        self.docs_sha256 = hashlib.sha256(docs_text.encode("utf-8")).hexdigest() if docs_text else None
        self.sleep = sleep
        self.log = log
        self._stop = False
        self._bad_streak: dict[tuple[str, str], int] = {}
        self._skip_pairs: set[tuple[str, str]] = set()

    async def _send(self, use_beta: bool, params: dict[str, Any]) -> Any:
        create = self.client.beta.messages.create if use_beta else self.client.messages.create
        attempt = 0
        while True:
            self.budget.take()
            try:
                return await create(**params)
            except Exception as exc:
                attempt += 1
                if not is_retryable(exc) or attempt >= self.cfg.retry_attempts:
                    raise
                wait = retry_after_seconds(exc)
                if wait is None:
                    wait = self.cfg.backoff_base_seconds * (2 ** (attempt - 1))
                    wait *= 0.5 + random.random() / 2
                wait = min(self.cfg.backoff_max_seconds, wait)
                self.log(f"  retry {attempt} in {wait:.1f}s after {type(exc).__name__}")
                await self.sleep(wait)

    def _base_record(self, cell: Cell) -> dict[str, Any]:
        return {
            "key": cell.key,
            "suite": self.suite.name,
            "task": cell.task.id,
            "condition": cell.condition,
            "model": cell.model.id,
            "model_alias": cell.model.alias,
            "effort": cell.model.effort,
            "run": cell.run,
        }

    async def run_cell(self, cell: Cell) -> dict[str, Any]:
        use_beta, params = build_request(self.cfg, self.suite, cell.task, cell.condition, cell.model, self.docs_text)
        messages = list(params["messages"])
        responses: list[Any] = []
        container_id = None
        started = time.time()
        for _ in range(self.cfg.max_continuations + 1):
            request = {**params, "messages": messages}
            if container_id:
                # Keep the turn's sandbox, so a continuation does not start over.
                request["container"] = container_id
            resp = await self._send(use_beta, request)
            responses.append(resp)
            container = _get(resp, "container")
            if container is not None:
                container_id = _get(container, "id") or container_id
            if _get(resp, "stop_reason") != "pause_turn":
                break
            # Resend the conversation unchanged plus the paused turn, so the
            # server continues it. The content goes back exactly as received.
            messages = messages + [{"role": "assistant", "content": _get(resp, "content")}]
        info = summarize_responses(responses)
        record = self._base_record(cell)
        finished = info["stop_reason"] in ANSWERED
        record["status"] = "ok" if finished else "incomplete"
        try:
            record.update(grade(cell.task.grade, info["reply"]).to_dict())
        except Exception as exc:
            record["status"] = "error"
            record["error"] = f"grading raised {type(exc).__name__}: {exc}"
        if not finished:
            record["passed"] = None  # not an answer, so not graded as one
        record.update(
            {
                "reply": info["reply"],
                "stop_reason": info["stop_reason"],
                "tool_calls": info["tool_calls"],
                "tool_results": info["tool_results"],
                "usage": info["usage"],
                "requests": len(responses),
                "response_ids": info["response_ids"],
                "web_fetch_tool_type": self.cfg.web_fetch_tool_type if cell.condition == "web-fetch" else None,
                "web_fetch_allowed_callers": self.cfg.web_fetch_allowed_callers if cell.condition == "web-fetch" else None,
                "web_fetch_use_cache": self.cfg.web_fetch_use_cache if cell.condition == "web-fetch" else None,
                "mcp_beta": self.cfg.mcp_beta if cell.condition == "mcp" else None,
                "docs_sha256": self.docs_sha256 if cell.condition == "docs-file" else None,
                "seconds": round(time.time() - started, 2),
                "finished_at": _now(),
            }
        )
        return record

    def _note_bad_request(self, cell: Cell, exc: BaseException) -> None:
        pair = (cell.model.id, cell.condition)
        status = getattr(exc, "status_code", None)
        if status in BAD_REQUEST_STATUS:
            self._bad_streak[pair] = self._bad_streak.get(pair, 0) + 1
            if self._bad_streak[pair] >= 2 and pair not in self._skip_pairs:
                self._skip_pairs.add(pair)
                self.log(f"  skipping the rest of {cell.model.alias} / {cell.condition}: two {status} errors in a row")
        else:
            self._bad_streak[pair] = 0

    async def run(self, cells: list[Cell]) -> RunSummary:
        summary = RunSummary()
        done = self.store.finished_keys()
        pending = [c for c in cells if c.key not in done]
        summary.skipped = len(cells) - len(pending)
        sem = asyncio.Semaphore(max(1, self.cfg.concurrency))

        async def one(cell: Cell) -> None:
            async with sem:
                if self._stop or (cell.model.id, cell.condition) in self._skip_pairs:
                    summary.not_started += 1
                    return
                try:
                    record = await self.run_cell(cell)
                except BudgetExhausted:
                    self._stop = True
                    summary.stopped_for_budget = True
                    summary.not_started += 1
                    return
                except Exception as exc:
                    msg = f"{cell.key}: {type(exc).__name__}: {exc}"
                    self.store.append({**self._base_record(cell), "status": "error", "error": msg, "finished_at": _now()})
                    summary.errors += 1
                    if is_fatal(exc):
                        if not self._stop:
                            summary.stopped_for_error = msg
                            self.log(f"  stopping the run: every later request would fail the same way. {msg}")
                        self._stop = True
                        return
                    self.log(f"  error {msg}")
                    self._note_bad_request(cell, exc)
                    return
                self._bad_streak[(cell.model.id, cell.condition)] = 0
                self.store.append(record)
                if record["status"] == "error":
                    summary.errors += 1
                    self.log(f"  error {cell.key}: {record['error']}")
                    return
                if record["status"] == "incomplete":
                    summary.incomplete += 1
                    self.log(f"  unfinished ({record['stop_reason']})  {cell.model.alias:<6} {cell.condition:<9} run {cell.run}  {cell.task.id}")
                    return
                summary.completed += 1
                mark = "pass" if record["passed"] else "fail"
                self.log(f"  {mark}  {cell.model.alias:<6} {cell.condition:<9} run {cell.run}  {cell.task.id}")

        await asyncio.gather(*(one(c) for c in pending))
        summary.requests_used = self.budget.used
        summary.skipped_pairs = [f"{m} / {c}" for m, c in sorted(self._skip_pairs)]
        return summary
