"""Load config.yaml and suite.yaml into plain dataclasses."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = REPO_ROOT / "config.yaml"

CONDITIONS = ("none", "docs-file", "web-fetch", "mcp")

# The SDK refuses a non-streaming request it expects to take more than ten
# minutes: 3600 * max_tokens / 128000 must stay at or under 600. Above this
# value it raises before anything is sent.
MAX_NON_STREAMING_TOKENS = 21333


class ConfigError(Exception):
    """A settings file is missing a key or holds a value the harness cannot use."""


def _need(data: dict[str, Any], key: str, where: str) -> Any:
    if not isinstance(data, dict) or key not in data:
        raise ConfigError(f"{where}: missing key {key!r}")
    return data[key]


@dataclass(frozen=True)
class ModelConfig:
    alias: str
    id: str
    effort: str | None = None
    context_window: int | None = None
    long_prompt_tokens: int | None = None


@dataclass
class Config:
    models: dict[str, ModelConfig]
    max_tokens: int
    max_continuations: int
    web_fetch_tool_type: str
    web_fetch_max_uses: int
    web_fetch_max_content_tokens: int | None
    web_fetch_allowed_callers: list[str] | None
    web_fetch_use_cache: bool | None
    mcp_beta: str
    mcp_server_name: str
    concurrency: int
    retry_attempts: int
    backoff_base_seconds: float
    backoff_max_seconds: float
    estimate: dict[str, float]

    def resolve_models(self, spec: str | None) -> list[ModelConfig]:
        """Turn "small,large" or "claude-x,claude-y" into ModelConfigs.

        An alias picks the configured model, and so does a configured id. Any
        other name must look like a Claude model id ("claude-..."), and is sent
        with no effort setting. A model named twice is used once.
        """
        if not spec:
            return list(self.models.values())
        out: list[ModelConfig] = []
        for raw in spec.split(","):
            name = raw.strip()
            if not name:
                continue
            model = self.models.get(name) or next((m for m in self.models.values() if m.id == name), None)
            if model is None:
                if not name.startswith("claude-"):
                    known = ", ".join(self.models)
                    raise ConfigError(f"Unknown model {name!r}. Use an alias ({known}) or a full id like claude-...")
                model = ModelConfig(alias=name, id=name)
            if all(m.id != model.id for m in out):
                out.append(model)
        return out


def load_config(path: str | Path | None = None) -> Config:
    p = Path(path) if path else DEFAULT_CONFIG_PATH
    where = str(p)
    data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    models = {}
    for alias, m in (data.get("models") or {}).items():
        models[alias] = ModelConfig(
            alias=alias,
            id=str(_need(m, "id", f"{where}, models.{alias}")),
            effort=m.get("effort"),
            context_window=int(m["context_window"]) if m.get("context_window") else None,
            long_prompt_tokens=int(m["long_prompt_tokens"]) if m.get("long_prompt_tokens") else None,
        )
    req = data.get("request") or {}
    wf = _need(data, "web_fetch", where)
    mcp = _need(data, "mcp", where)
    run = data.get("runner") or {}
    max_tokens = int(req.get("max_tokens", 16000))
    if max_tokens > MAX_NON_STREAMING_TOKENS:
        raise ConfigError(
            f"{where}: request.max_tokens is {max_tokens}. Keep it at {MAX_NON_STREAMING_TOKENS} or below;"
            " above that the SDK requires streaming and raises before it sends."
        )
    callers = wf.get("allowed_callers")
    return Config(
        models=models,
        max_tokens=max_tokens,
        max_continuations=int(req.get("max_continuations", 3)),
        web_fetch_tool_type=str(_need(wf, "tool_type", f"{where}, web_fetch")),
        web_fetch_max_uses=int(wf.get("max_uses", 8)),
        web_fetch_max_content_tokens=wf.get("max_content_tokens"),
        web_fetch_allowed_callers=[str(c) for c in callers] if callers else None,
        web_fetch_use_cache=wf.get("use_cache"),
        mcp_beta=str(_need(mcp, "beta", f"{where}, mcp")),
        mcp_server_name=str(mcp.get("server_name", "docs")),
        concurrency=int(run.get("concurrency", 4)),
        retry_attempts=int(run.get("retry_attempts", 5)),
        backoff_base_seconds=float(run.get("backoff_base_seconds", 2.0)),
        backoff_max_seconds=float(run.get("backoff_max_seconds", 60.0)),
        estimate={k: float(v) for k, v in (data.get("estimate") or {}).items()},
    )


@dataclass
class Task:
    id: str
    question: str
    grade: list[dict[str, Any]]
    evidence: list[str] = field(default_factory=list)


@dataclass
class Suite:
    name: str
    root: Path
    docs_file_url: str
    docs_file_path: Path
    site_domain: str
    start_url: str
    mcp_url: str | None
    system_prompt: str
    tasks: list[Task]

    def read_docs(self, override: str | Path | None = None) -> str:
        path = Path(override) if override else self.docs_file_path
        if not path.exists():
            raise FileNotFoundError(
                f"Docs file not found at {path}. Run: agent-docs-eval fetch-docs --suite {self.root}"
            )
        return path.read_text(encoding="utf-8")


def load_suite(path: str | Path) -> Suite:
    root = Path(path)
    if root.is_file():
        root = root.parent
    suite_file = root / "suite.yaml"
    where = str(suite_file)
    data = yaml.safe_load(suite_file.read_text(encoding="utf-8")) or {}
    docs = _need(data, "docs_file", where)
    site = _need(data, "site", where)
    tasks: list[Task] = []
    tasks_dir = root / data.get("tasks_dir", "tasks")
    for f in sorted(tasks_dir.glob("*.yaml")):
        t = yaml.safe_load(f.read_text(encoding="utf-8"))
        if not t:
            continue  # an empty file is not a task
        grade = _need(t, "grade", str(f))
        if isinstance(grade, dict):
            grade = [grade]
        tasks.append(
            Task(
                id=str(_need(t, "id", str(f))),
                question=str(_need(t, "question", str(f))).strip(),
                grade=list(grade),
                evidence=[str(e) for e in (t.get("evidence") or [])],
            )
        )
    mcp = data.get("mcp") or {}
    return Suite(
        name=str(_need(data, "name", where)),
        root=root,
        docs_file_url=str(_need(docs, "url", f"{where}, docs_file")),
        docs_file_path=root / docs.get("path", "docs-file.txt"),
        site_domain=str(_need(site, "domain", f"{where}, site")),
        start_url=str(_need(site, "start_url", f"{where}, site")),
        mcp_url=str(mcp["url"]) if mcp.get("url") else None,
        system_prompt=str(_need(data, "system_prompt", where)).strip(),
        tasks=tasks,
    )
