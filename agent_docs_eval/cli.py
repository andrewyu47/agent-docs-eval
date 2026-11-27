"""Command line: lint, plan, run, report, fetch-docs.

lint, plan, and report never call the API, and fetch-docs only downloads the
docs file. run is the only command that spends money, and it refuses to start
without ANTHROPIC_API_KEY, with a --max-requests too small for the plan, or
with a task whose checks are malformed.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import shutil
import sys
import urllib.request
from pathlib import Path

import yaml

from .config import CONDITIONS, Config, ConfigError, ModelConfig, Suite, load_config, load_suite
from .lint import check_issues, lint_suite
from .plan import Plan, make_plan
from .report import build_report
from .runner import RequestBudget, ResultsStore, Runner, build_cells


def _conditions(spec: str | None) -> list[str]:
    if not spec:
        return list(CONDITIONS)
    out: list[str] = []
    for c in (c.strip() for c in spec.split(",")):
        if c and c not in out:
            out.append(c)
    bad = [c for c in out if c not in CONDITIONS]
    if bad:
        raise SystemExit(f"Unknown condition(s) {bad}. Use any of: {', '.join(CONDITIONS)}")
    return out


def _results_path(args: argparse.Namespace, suite: Suite) -> Path:
    if getattr(args, "results", None):
        return Path(args.results)
    return Path("results") / suite.name / "results.jsonl"


def _docs_for(suite: Suite, conditions: list[str], override: str | None) -> str | None:
    if "docs-file" not in conditions:
        return None
    return suite.read_docs(override)


def cmd_lint(args: argparse.Namespace, cfg: Config) -> int:
    suite = load_suite(args.suite)
    docs = suite.read_docs(args.docs)
    report = lint_suite(suite, docs)
    for issue in report.issues:
        print(f"  {issue.task}: {issue.message}")
    if report.no_evidence:
        print(
            f"  note: no evidence phrase in {', '.join(report.no_evidence)}."
            " Lint can only check that their answers' text appears somewhere."
        )
    if report.ok:
        print(f"lint ok: {report.tasks} tasks, every check's text appears in the docs file.")
        return 0
    print(f"lint failed: {len(report.issues)} issue(s) in {report.tasks} tasks.")
    return 1


def _print_plan(
    args: argparse.Namespace, cfg: Config, suite: Suite
) -> tuple[Plan, list[ModelConfig], list[str], str | None]:
    models = cfg.resolve_models(args.models)
    conditions = _conditions(args.conditions)
    if "mcp" in conditions and not suite.mcp_url:
        raise ConfigError(
            f"{suite.root / 'suite.yaml'} has no mcp.url. Add one, or leave mcp out with --conditions."
        )
    docs = _docs_for(suite, conditions, args.docs)
    finished = ResultsStore(_results_path(args, suite)).finished_keys()
    plan = make_plan(cfg, suite, models, conditions, args.runs, docs, finished)
    for line in plan.lines(models, conditions, args.runs, len(suite.tasks)):
        print(line)
    return plan, models, conditions, docs


def cmd_plan(args: argparse.Namespace, cfg: Config) -> int:
    suite = load_suite(args.suite)
    _print_plan(args, cfg, suite)
    print("No request was made.")
    return 0


def cmd_run(args: argparse.Namespace, cfg: Config, client_factory=None) -> int:
    suite = load_suite(args.suite)
    plan, models, conditions, docs = _print_plan(args, cfg, suite)
    if args.max_requests is None or args.max_requests < 1:
        print("Refusing to start: pass --max-requests N, the most requests this run may send.")
        return 2
    if plan.min_requests > args.max_requests:
        print(
            f"Refusing to start: the plan needs at least {plan.min_requests} requests"
            f" and --max-requests is {args.max_requests}."
        )
        return 2
    if plan.blockers:
        print("Refusing to start: fix the problem above first.")
        return 2
    issues = check_issues(suite)
    if issues:
        for issue in issues:
            print(f"  {issue.task}: {issue.message}")
        print("Refusing to start: fix these task files first. lint shows the same issues.")
        return 2
    if client_factory is None and not os.environ.get("ANTHROPIC_API_KEY"):
        print("Refusing to start: ANTHROPIC_API_KEY is not set.")
        return 2
    if plan.to_run == 0:
        print("Nothing to run: every cell already has a graded answer.")
        return 0

    if client_factory is None:
        import anthropic

        # max_retries=0: the runner does its own retries, so every request
        # the SDK sends is one the budget has counted.
        def client_factory():
            return anthropic.AsyncAnthropic(max_retries=0)

    store = ResultsStore(_results_path(args, suite))
    budget = RequestBudget(args.max_requests)
    runner = Runner(client_factory(), cfg, suite, store, budget, docs)
    cells = build_cells(suite.tasks, conditions, models, args.runs)
    summary = asyncio.run(runner.run(cells))
    print(
        f"Done. Completed {summary.completed}, skipped (already finished) {summary.skipped},"
        f" unfinished turns {summary.incomplete}, errors {summary.errors},"
        f" not started {summary.not_started}, requests used {summary.requests_used}."
    )
    if summary.stopped_for_budget:
        print("Stopped at --max-requests. Run again with a higher limit to finish; finished cells are kept.")
    if summary.stopped_for_error:
        print(f"Stopped on an error every later request would repeat: {summary.stopped_for_error}")
    for pair in summary.skipped_pairs:
        print(f"Skipped the rest of {pair} after two request errors in a row.")
    build_report(store.path, store.path.parent, suite.name)
    print(f"Report written to {store.path.parent}")
    clean = not (summary.errors or summary.incomplete or summary.stopped_for_budget or summary.skipped_pairs)
    return 0 if clean else 1


def cmd_report(args: argparse.Namespace, cfg: Config) -> int:
    results = Path(args.results)
    if not results.exists():
        print(f"No results file at {results}.")
        return 1
    out = Path(args.out) if args.out else results.parent
    summary = build_report(results, out, args.name or results.parent.name)
    print(f"{summary['cells_finished']} graded answers. Wrote summary.json, REPORT.md, report.html to {out}")
    return 0


def cmd_fetch_docs(args: argparse.Namespace, cfg: Config) -> int:
    """Refresh the suite's local copy of the docs file, from its URL or a local file."""
    suite = load_suite(args.suite)
    dest = suite.docs_file_path
    if args.source:
        shutil.copyfile(args.source, dest)
        print(f"Copied {args.source} to {dest}")
    else:
        req = urllib.request.Request(suite.docs_file_url, headers={"User-Agent": "agent-docs-eval"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = resp.read()
        dest.write_bytes(data)
        print(f"Saved {suite.docs_file_url} to {dest} ({len(data):,} bytes)")
    print("Run lint next.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="agent-docs-eval", description=__doc__.splitlines()[0])
    p.add_argument("--config", help="path to config.yaml (default: the one in the repo)")
    sub = p.add_subparsers(dest="command", required=True)

    def suite_args(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--suite", required=True, help="suite folder, for example suites/portfolio")
        sp.add_argument("--docs", help="use this docs file instead of the suite's copy")

    def grid_args(sp: argparse.ArgumentParser) -> None:
        suite_args(sp)
        sp.add_argument("--models", help="aliases or ids, comma separated (default: every model in config.yaml)")
        sp.add_argument("--conditions", help=f"comma separated subset of {','.join(CONDITIONS)} (default: all)")
        sp.add_argument("--runs", type=int, default=3, help="runs per cell (default 3)")
        sp.add_argument("--results", help="results JSONL path (default results/<suite>/results.jsonl)")

    sp = sub.add_parser("lint", help="check, offline, that every check's text is in the docs file")
    suite_args(sp)
    sp.set_defaults(func=cmd_lint)

    sp = sub.add_parser("plan", help="count requests and rough tokens for a run, without sending any")
    grid_args(sp)
    sp.set_defaults(func=cmd_plan)

    sp = sub.add_parser("run", help="run the grid against the API")
    grid_args(sp)
    sp.add_argument("--max-requests", type=int, help="hard cap on requests sent, retries included")
    sp.set_defaults(func=cmd_run)

    sp = sub.add_parser("report", help="rebuild the report from a results JSONL")
    sp.add_argument("--results", required=True, help="results JSONL path")
    sp.add_argument("--out", help="output folder (default: the results file's folder)")
    sp.add_argument("--name", help="title for the report (default: the results folder name)")
    sp.set_defaults(func=cmd_report)

    sp = sub.add_parser("fetch-docs", help="refresh the suite's local docs file")
    sp.add_argument("--suite", required=True)
    sp.add_argument("--from", dest="source", help="copy this local file instead of downloading")
    sp.set_defaults(func=cmd_fetch_docs)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        cfg = load_config(args.config)
        return args.func(args, cfg)
    except (FileNotFoundError, ConfigError) as exc:
        print(exc, file=sys.stderr)
        return 1
    except yaml.YAMLError as exc:
        print(f"Could not read a YAML file: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
