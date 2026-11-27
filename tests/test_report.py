from __future__ import annotations

import json

from agent_docs_eval.report import build_report, render_markdown, summarize


def rec(task, cond, model, run, passed, **extra):
    base = {
        "key": f"{task}|{cond}|{model}|{run}",
        "status": "ok",
        "task": task,
        "condition": cond,
        "model": model,
        "model_alias": {"m-small": "small", "m-large": "large"}[model],
        "run": run,
        "passed": passed,
        "requests": 1,
        "answer_line_found": True,
    }
    base.update(extra)
    return base


def sample():
    rows = []
    # small, none: run 1 passes 1 of 2, run 2 passes 0 of 2 -> 1/4, range 0% to 50%
    rows += [rec("a", "none", "m-small", 1, True), rec("b", "none", "m-small", 1, False)]
    rows += [rec("a", "none", "m-small", 2, False), rec("b", "none", "m-small", 2, False)]
    # small, docs-file: all pass
    rows += [rec(t, "docs-file", "m-small", r, True, docs_sha256="h1") for t in "ab" for r in (1, 2)]
    # large, none: 3 of 4
    rows += [rec("a", "none", "m-large", 1, True), rec("b", "none", "m-large", 1, True)]
    rows += [rec("a", "none", "m-large", 2, True), rec("b", "none", "m-large", 2, False, stop_reason="refusal")]
    return rows


def row(summary, model, cond):
    return next(r for r in summary["table"] if r["model"] == model and r["condition"] == cond)


def test_rates_and_spread():
    s = summarize(sample())
    small_none = row(s, "m-small", "none")
    assert (small_none["passed"], small_none["total"], small_none["rate"]) == (1, 4, 0.25)
    assert small_none["run_rates"] == {"1": 0.5, "2": 0.0}
    assert (small_none["run_min"], small_none["run_max"]) == (0.0, 0.5)
    assert row(s, "m-small", "docs-file")["rate"] == 1.0
    large_none = row(s, "m-large", "none")
    assert large_none["rate"] == 0.75 and large_none["refusals"] == 1
    assert s["conditions"] == ["none", "docs-file"]
    assert s["per_task"]["a"]["small"]["none"] == "1/2"


def test_duplicates_and_errors():
    rows = sample()
    # A duplicate line for a finished cell does not count twice.
    rows.append(rec("a", "docs-file", "m-small", 1, False))
    # An error on a cell that later finished is not "unfinished"; one that never finished is.
    rows.append({"key": "a|none|m-small|1", "status": "error"})
    rows.append({"key": "z|none|m-small|1", "status": "error"})
    s = summarize(rows)
    assert row(s, "m-small", "docs-file")["rate"] == 1.0
    assert s["cells_finished"] == 12
    assert s["cells_unfinished"] == 1


def test_docs_hash_warning():
    rows = sample() + [rec("a", "docs-file", "m-large", 1, True, docs_sha256="h2")]
    assert any("docs file version" in w for w in summarize(rows)["warnings"])


def test_mixed_settings_warn():
    rows = sample()
    rows[0]["suite"], rows[1]["suite"] = "one", "two"
    rows[2]["effort"], rows[3]["effort"] = "medium", "high"
    rows += [rec("a", "web-fetch", "m-small", 1, True, web_fetch_tool_type="web_fetch_20260318"),
             rec("b", "web-fetch", "m-small", 1, True, web_fetch_tool_type="web_fetch_20250910")]
    warnings = " ".join(summarize(rows)["warnings"])
    assert "suite" in warnings and "effort" in warnings and "web fetch tool version" in warnings


def test_unfinished_cells_are_counted_apart():
    rows = sample()
    rows.append(rec("c", "none", "m-small", 1, None, status="incomplete", stop_reason="max_tokens"))
    s = summarize(rows)
    small_none = row(s, "m-small", "none")
    assert (small_none["passed"], small_none["total"]) == (1, 4)  # not in the rate
    assert small_none["unfinished"] == 1 and small_none["unfinished_reasons"] == {"max_tokens": 1}
    md = render_markdown(s, "x")
    assert "1 unfinished" in md and "1 did not finish (max_tokens 1)" in md
    assert any("incomplete" in w for w in s["warnings"])


def test_partial_runs_are_left_out_of_the_range():
    rows = [rec(t, "none", "m-small", 1, True) for t in "ab"] + [rec("a", "none", "m-small", 2, False)]
    rows += [rec(t, "none", "m-large", r, True) for t in "ab" for r in (1, 2)]
    s = summarize(rows)
    small = row(s, "m-small", "none")
    assert small["run_rates"] == {"1": 1.0}  # run 2 is missing task b
    assert any("incomplete" in w for w in s["warnings"])
    assert any("missing tasks" in w for w in s["warnings"])


def test_tool_failures_are_counted():
    rows = [
        rec("a", "web-fetch", "m-small", 1, False, tool_results=[{"error_code": "url_not_allowed"}]),
        rec("b", "web-fetch", "m-small", 1, True, tool_results=[{"error_code": "url_not_allowed"}, {"url": "https://x"}]),
        rec("a", "mcp", "m-small", 1, False, tool_results=[{"is_error": True}]),
        rec("b", "mcp", "m-small", 1, False, tool_results=[]),
    ]
    s = summarize(rows)
    wf, mcp = row(s, "m-small", "web-fetch"), row(s, "m-small", "mcp")
    assert (wf["tool_errors"], wf["cells_without_tool_success"]) == (2, 1)
    assert (mcp["tool_errors"], mcp["cells_without_tool_success"]) == (1, 2)
    assert "2 tool results were errors" in render_markdown(s, "x")


def test_empty():
    s = summarize([])
    assert s["table"] == [] and "No finished cells" in render_markdown(s, "x")


def test_build_report_writes_three_files(tmp_path):
    path = tmp_path / "results.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in sample()) + "\n", encoding="utf-8")
    build_report(path, tmp_path, "demo")
    summary = json.loads((tmp_path / "summary.json").read_text())
    assert row(summary, "m-large", "none")["rate"] == 0.75
    md = (tmp_path / "REPORT.md").read_text()
    assert "| No docs | 25% (1/4) [0% to 50%] | 75% (3/4) [50% to 100%] |" in md
    html = (tmp_path / "report.html").read_text()
    assert html.startswith("<!doctype html>")
    assert "<svg" in html and "25%" in html and "100%" in html
    assert "<th>small (m-small)</th>" in html and "By task" in html and "1 refusals" in html
    assert "2 tasks x 2 runs" in md and "2 tasks x 2 runs" in html
    # Self-contained: no scripts, no external stylesheets or images.
    assert "<script" not in html and "<link" not in html and "src=" not in html
