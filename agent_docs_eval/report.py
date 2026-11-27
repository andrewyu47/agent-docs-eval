"""Turn results.jsonl into summary.json, REPORT.md, and report.html."""

from __future__ import annotations

import html
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from .config import CONDITIONS
from .runner import ResultsStore

CONDITION_LABELS = {
    "none": "No docs",
    "docs-file": "Docs file",
    "web-fetch": "Web fetch",
    "mcp": "MCP",
}
TOOL_CONDITIONS = ("web-fetch", "mcp")

# Fields every result line stores. Rows that differ in one of them were made
# under different settings and should not share a rate.
SETTING_FIELDS = {
    "suite": "suite",
    "docs_sha256": "docs file version",
    "web_fetch_tool_type": "web fetch tool version",
    "web_fetch_allowed_callers": "web fetch caller setting",
    "web_fetch_use_cache": "web fetch cache setting",
    "mcp_beta": "MCP beta header",
}


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{round(x * 100)}%"


def _tool_failed(result: dict[str, Any]) -> bool:
    return bool(result.get("error_code")) or bool(result.get("is_error"))


def _setting(value: Any) -> Any:
    return tuple(value) if isinstance(value, list) else value


def summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    ok: dict[str, dict[str, Any]] = {}
    last_other: dict[str, dict[str, Any]] = {}
    for r in records:
        if r.get("status") == "ok":
            ok.setdefault(r["key"], r)  # first finished record for a cell wins
        elif r.get("status") in ("error", "incomplete"):
            last_other[r["key"]] = r
    rows = list(ok.values())
    unfinished = [r for k, r in last_other.items() if k not in ok]

    models: list[str] = []
    alias: dict[str, str] = {}
    for r in rows + unfinished:
        m = r.get("model")
        if m and m not in models:
            models.append(m)
            alias[m] = r.get("model_alias") or m
    conditions = [c for c in CONDITIONS if any(r.get("condition") == c for r in rows + unfinished)]
    all_tasks = {r["task"] for r in rows + unfinished if r.get("task")}
    all_runs = {int(r["run"]) for r in rows}

    cells: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        cells[(r["model"], r["condition"])].append(r)
    open_cells: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for r in unfinished:
        open_cells[(r.get("model"), r.get("condition"))].append(r)

    table = []
    partial_runs = False
    for m in models:
        for c in conditions:
            group = cells.get((m, c), [])
            pending = open_cells.get((m, c), [])
            if not group and not pending:
                continue
            passed = sum(1 for r in group if r["passed"])
            by_run: dict[int, list[dict[str, Any]]] = defaultdict(list)
            for r in group:
                by_run[int(r["run"])].append(r)
            # Only a run that holds every task says how that run scored.
            run_rates = {
                str(k): sum(1 for r in v if r["passed"]) / len(v)
                for k, v in sorted(by_run.items())
                if {r["task"] for r in v} >= all_tasks
            }
            if len(run_rates) < len(by_run):
                partial_runs = True
            stops = Counter(r.get("stop_reason") or r.get("status") for r in pending)
            entry = {
                "model": m,
                "model_alias": alias[m],
                "condition": c,
                "passed": passed,
                "total": len(group),
                "rate": passed / len(group) if group else None,
                "run_rates": run_rates,
                "run_min": min(run_rates.values()) if run_rates else None,
                "run_max": max(run_rates.values()) if run_rates else None,
                "tasks": len({r["task"] for r in group}),
                "requests": sum(int(r.get("requests", 1)) for r in group),
                "unfinished": len(pending),
                "unfinished_reasons": dict(stops),
                "missing_answer_line": sum(1 for r in group if not r.get("answer_line_found", True)),
                "refusals": sum(1 for r in group if r.get("stop_reason") == "refusal"),
                "tool_calls": sum(len(r.get("tool_calls") or []) for r in group),
            }
            if c in TOOL_CONDITIONS:
                entry["tool_errors"] = sum(
                    1 for r in group for t in (r.get("tool_results") or []) if _tool_failed(t)
                )
                entry["cells_without_tool_success"] = sum(
                    1 for r in group if not any(not _tool_failed(t) for t in (r.get("tool_results") or []))
                )
            table.append(entry)

    per_task: dict[str, dict[str, dict[str, str]]] = defaultdict(lambda: defaultdict(dict))
    for (m, c), group in cells.items():
        by_task: dict[str, list[bool]] = defaultdict(list)
        for r in group:
            by_task[r["task"]].append(bool(r["passed"]))
        for t, v in by_task.items():
            per_task[t][alias[m]][c] = f"{sum(v)}/{len(v)}"

    warnings = []
    totals = {e["total"] for e in table}
    if len(totals) > 1 or any(e["unfinished"] for e in table):
        warnings.append(
            "Not every model and condition has the same number of graded answers, so the grid is incomplete."
            " Each rate is over the answers that finished."
        )
    if partial_runs:
        warnings.append("Some runs are missing tasks. The run range leaves those runs out.")
    for fname, label in SETTING_FIELDS.items():
        values = {_setting(r.get(fname)) for r in rows if r.get(fname) is not None}
        if len(values) > 1:
            warnings.append(f"More than one {label} appears in these results. Start a new results file per setting.")
    for m in models:
        efforts = {r.get("effort") for r in rows if r["model"] == m}
        if len(efforts) > 1:
            warnings.append(f"{alias[m]} was run at more than one effort level in these results.")

    docs_hashes = sorted({r["docs_sha256"] for r in rows if r.get("docs_sha256")})
    return {
        "models": [{"id": m, "alias": alias[m]} for m in models],
        "conditions": conditions,
        "tasks": len(all_tasks),
        "runs": len(all_runs),
        "cells_finished": len(rows),
        "cells_unfinished": len(unfinished),
        "table": table,
        "per_task": {t: dict(v) for t, v in sorted(per_task.items())},
        "docs_file_hashes": docs_hashes,
        "warnings": warnings,
    }


def _cell_text(r: dict[str, Any] | None) -> str:
    if r is None:
        return ""
    text = f"{_pct(r['rate'])} ({r['passed']}/{r['total']})"
    if r["run_min"] is not None:
        text += f" [{_pct(r['run_min'])} to {_pct(r['run_max'])}]"
    if r["unfinished"]:
        text += f", {r['unfinished']} unfinished"
    return text


def header_line(summary: dict[str, Any]) -> str:
    tasks, runs = summary["tasks"], summary["runs"]
    line = f"{tasks} tasks x {runs} runs. {summary['cells_finished']} graded answers."
    if tasks:
        line += f" One task is {100 / tasks:.0f} points, so treat a gap of less than two tasks as noise."
    return line


def detail_lines(summary: dict[str, Any]) -> list[str]:
    """One plain line per model and condition with the counts a reader needs to trust the rate."""
    out = []
    for r in summary["table"]:
        parts = []
        if r["unfinished"]:
            reasons = ", ".join(f"{k} {v}" for k, v in sorted(r["unfinished_reasons"].items()))
            parts.append(f"{r['unfinished']} did not finish ({reasons})")
        else:
            parts.append("0 did not finish")
        parts.append(f"{r['refusals']} refusals")
        parts.append(f"{r['missing_answer_line']} with no ANSWER: line")
        if "tool_errors" in r:
            parts.append(f"{r['tool_errors']} tool results were errors")
            parts.append(f"{r['cells_without_tool_success']} cells with no successful tool result")
        out.append(f"{r['model_alias']}, {CONDITION_LABELS.get(r['condition'], r['condition'])}: " + "; ".join(parts) + ".")
    return out


def render_markdown(summary: dict[str, Any], suite_name: str) -> str:
    lines = [f"# Results: {suite_name}", ""]
    if not summary["table"]:
        lines += ["No finished cells yet.", ""]
        return "\n".join(lines)
    models = summary["models"]
    head = "| Condition | " + " | ".join(f"{m['alias']} ({m['id']})" for m in models) + " |"
    lines += [
        header_line(summary),
        "",
        "Each cell is the share of graded answers that passed. The range in brackets is the lowest and highest"
        " single run, and it shows only how much reruns moved.",
        "",
        head,
        "| :--- | " + " | ".join("---:" for _ in models) + " |",
    ]
    index = {(r["model"], r["condition"]): r for r in summary["table"]}
    for c in summary["conditions"]:
        cols = [_cell_text(index.get((m["id"], c))) for m in models]
        lines.append(f"| {CONDITION_LABELS.get(c, c)} | " + " | ".join(cols) + " |")
    lines += ["", f"Cells that still need a rerun (errors or unfinished turns): {summary['cells_unfinished']}.", ""]
    lines += [f"- {d}" for d in detail_lines(summary)]
    lines.append("")
    for w in summary["warnings"]:
        lines.append(f"Warning: {w}")
    if summary["warnings"]:
        lines.append("")
    lines += ["## By task", "", "| Task | Model | " + " | ".join(CONDITION_LABELS.get(c, c) for c in summary["conditions"]) + " |",
              "| :--- | :--- | " + " | ".join("---:" for _ in summary["conditions"]) + " |"]
    for t, per_model in summary["per_task"].items():
        for name, per_cond in per_model.items():
            lines.append(f"| {t} | {name} | " + " | ".join(per_cond.get(c, "") for c in summary["conditions"]) + " |")
    lines.append("")
    return "\n".join(lines)


SERIES = 3  # colors defined in the HTML template


def render_svg(summary: dict[str, Any]) -> str:
    """Dots per model at each condition, a thin bar for the run-to-run range, values labeled."""
    conditions = summary["conditions"]
    models = summary["models"]
    width, height = 720, 380
    left, right, top, bottom = 56, 24, 48, 56
    plot_w, plot_h = width - left - right, height - top - bottom
    step = plot_w / max(1, len(conditions))
    index = {(r["model"], r["condition"]): r for r in summary["table"]}

    def y(rate: float) -> float:
        return top + plot_h * (1 - rate)

    parts = [
        f'<svg viewBox="0 0 {width} {height}" role="img" aria-labelledby="chart-title" class="chart">',
        '<title id="chart-title">Share of answers that passed, by condition and model</title>',
    ]
    for tick in (0, 0.25, 0.5, 0.75, 1.0):
        ty = y(tick)
        parts.append(f'<line x1="{left}" x2="{width - right}" y1="{ty:.1f}" y2="{ty:.1f}" class="grid"/>')
        parts.append(f'<text x="{left - 8}" y="{ty + 4:.1f}" class="axis" text-anchor="end">{int(tick * 100)}%</text>')
    n = max(1, len(models))
    offsets = [(i - (n - 1) / 2) * 22 for i in range(n)]
    for ci, c in enumerate(conditions):
        cx = left + step * (ci + 0.5)
        parts.append(f'<text x="{cx:.1f}" y="{height - bottom + 24}" class="axis" text-anchor="middle">{html.escape(CONDITION_LABELS.get(c, c))}</text>')
        for mi, m in enumerate(models):
            r = index.get((m["id"], c))
            if r is None or r["rate"] is None:
                continue
            x = cx + offsets[mi]
            s = f"s{mi % SERIES + 1}"
            spread = "" if r["run_min"] is None else f", runs {_pct(r['run_min'])} to {_pct(r['run_max'])}"
            tip = html.escape(f"{m['alias']}, {CONDITION_LABELS.get(c, c)}: {_pct(r['rate'])} ({r['passed']} of {r['total']}){spread}")
            parts.append(f'<g class="mark"><title>{tip}</title>')
            if r["run_min"] is not None and r["run_max"] > r["run_min"]:
                parts.append(f'<line x1="{x:.1f}" x2="{x:.1f}" y1="{y(r["run_max"]):.1f}" y2="{y(r["run_min"]):.1f}" class="range {s}"/>')
            parts.append(f'<circle cx="{x:.1f}" cy="{y(r["rate"]):.1f}" r="5" class="dot {s}"/>')
            parts.append(f'<rect x="{x - 11:.1f}" y="{top}" width="22" height="{plot_h}" class="hit"/>')
            label_x = x + (8 if mi == n - 1 else -8)
            anchor = "start" if mi == n - 1 else "end"
            parts.append(f'<text x="{label_x:.1f}" y="{y(r["rate"]) + 4:.1f}" class="value" text-anchor="{anchor}">{_pct(r["rate"])}</text>')
            parts.append("</g>")
    lx = left
    for mi, m in enumerate(models):
        s = f"s{mi % SERIES + 1}"
        parts.append(f'<circle cx="{lx + 5}" cy="20" r="5" class="dot {s}"/>')
        label = html.escape(f"{m['alias']} ({m['id']})")
        parts.append(f'<text x="{lx + 16}" y="24" class="legend">{label}</text>')
        lx += 24 + 8 * len(label)
    parts.append("</svg>")
    return "\n".join(parts)


HTML_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Docs eval report</title>
<style>
:root {{
  color-scheme: light;
  --surface: #fcfcfb; --text: #0b0b0b; --text-2: #52514e; --rule: #dedcd5;
  --s1: #2a78d6; --s2: #eb6834; --s3: #1b8a5a;
}}
@media (prefers-color-scheme: dark) {{
  :root:not([data-theme="light"]) {{
    color-scheme: dark;
    --surface: #1a1a19; --text: #f0efec; --text-2: #c3c2b7; --rule: #3a3936;
    --s1: #3987e5; --s2: #d95926; --s3: #2fae74;
  }}
}}
:root[data-theme="dark"] {{
  color-scheme: dark;
  --surface: #1a1a19; --text: #f0efec; --text-2: #c3c2b7; --rule: #3a3936;
  --s1: #3987e5; --s2: #d95926; --s3: #2fae74;
}}
body {{ margin: 0; background: var(--surface); color: var(--text);
  font: 16px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif; }}
main {{ max-width: 760px; margin: 0 auto; padding: 24px 16px 48px; }}
h1 {{ font-size: 1.5rem; margin: 0 0 4px; }}
h2 {{ font-size: 1.15rem; margin: 32px 0 4px; }}
p.meta {{ color: var(--text-2); margin: 0 0 24px; }}
.chart {{ width: 100%; height: auto; display: block; }}
.grid {{ stroke: var(--rule); stroke-width: 1; }}
.axis, .legend {{ fill: var(--text-2); font-size: 13px; }}
figcaption.axis, ul.details {{ color: var(--text-2); font-size: 14px; }}
.value {{ fill: var(--text); font-size: 13px; font-variant-numeric: tabular-nums; }}
.dot {{ stroke: var(--surface); stroke-width: 2; }}
.dot.s1 {{ fill: var(--s1); }} .dot.s2 {{ fill: var(--s2); }} .dot.s3 {{ fill: var(--s3); }}
.range {{ stroke-width: 2; stroke-linecap: round; }}
.range.s1 {{ stroke: var(--s1); }} .range.s2 {{ stroke: var(--s2); }} .range.s3 {{ stroke: var(--s3); }}
.hit {{ fill: transparent; }}
.mark:hover .dot {{ r: 7; }}
.table-wrap {{ overflow-x: auto; }}
table {{ border-collapse: collapse; width: 100%; margin: 16px 0; font-variant-numeric: tabular-nums; }}
th, td {{ padding: 6px 8px; border-bottom: 1px solid var(--rule); text-align: right; white-space: nowrap; }}
th:first-child, td:first-child {{ text-align: left; }}
caption {{ text-align: left; color: var(--text-2); padding-bottom: 8px; }}
.warn {{ color: var(--text); border-left: 3px solid var(--s2); padding-left: 8px; }}
</style>
</head>
<body>
<main>
<h1>{title}</h1>
<p class="meta">{meta}</p>
{warnings}
<figure>
{svg}
<figcaption class="axis">Dots are the share of all graded answers that passed. A vertical bar shows the lowest and highest single run, which says only how much reruns moved.</figcaption>
</figure>
<div class="table-wrap">
<table>
<caption>The same numbers as a table.</caption>
<thead><tr><th>Condition</th>{model_heads}</tr></thead>
<tbody>
{rows}
</tbody>
</table>
</div>
<ul class="details">
{details}
</ul>
<h2>By task</h2>
<div class="table-wrap">
<table>
<thead><tr><th>Task</th><th>Model</th>{condition_heads}</tr></thead>
<tbody>
{task_rows}
</tbody>
</table>
</div>
</main>
</body>
</html>
"""


def render_html(summary: dict[str, Any], suite_name: str) -> str:
    models = summary["models"]
    conditions = summary["conditions"]
    index = {(r["model"], r["condition"]): r for r in summary["table"]}
    rows = []
    for c in conditions:
        tds = "".join(f"<td>{html.escape(_cell_text(index.get((m['id'], c))))}</td>" for m in models)
        rows.append(f"<tr><td>{html.escape(CONDITION_LABELS.get(c, c))}</td>{tds}</tr>")
    task_rows = []
    for t, per_model in summary["per_task"].items():
        for name, per_cond in per_model.items():
            tds = "".join(f"<td>{html.escape(per_cond.get(c, ''))}</td>" for c in conditions)
            task_rows.append(f"<tr><td>{html.escape(t)}</td><td>{html.escape(name)}</td>{tds}</tr>")
    warnings = "".join(f'<p class="warn">{html.escape(w)}</p>' for w in summary["warnings"])
    if summary["cells_unfinished"]:
        warnings += (
            f'<p class="warn">{summary["cells_unfinished"]} cells ended in an error or an unfinished turn.'
            " They are not counted and will rerun.</p>"
        )
    has_rates = any(r["rate"] is not None for r in summary["table"])
    return HTML_TEMPLATE.format(
        title=html.escape(f"Results: {suite_name}"),
        meta=html.escape(header_line(summary)),
        warnings=warnings,
        svg=render_svg(summary) if has_rates else "<p>No finished cells yet.</p>",
        model_heads="".join(f"<th>{html.escape(m['alias'])} ({html.escape(m['id'])})</th>" for m in models),
        rows="\n".join(rows),
        details="\n".join(f"<li>{html.escape(d)}</li>" for d in detail_lines(summary)),
        condition_heads="".join(f"<th>{html.escape(CONDITION_LABELS.get(c, c))}</th>" for c in conditions),
        task_rows="\n".join(task_rows),
    )


def build_report(results_path: str | Path, out_dir: str | Path, suite_name: str) -> dict[str, Any]:
    records = ResultsStore(results_path).records()
    summary = summarize(records)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    (out / "REPORT.md").write_text(render_markdown(summary, suite_name), encoding="utf-8")
    (out / "report.html").write_text(render_html(summary, suite_name), encoding="utf-8")
    return summary
