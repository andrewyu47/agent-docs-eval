from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from agent_docs_eval import cli

from .conftest import FakeClient, text_response

FIXTURE = str(Path(__file__).parent / "fixtures" / "mini")


def _copy_fixture(tmp_path: Path) -> Path:
    dest = tmp_path / "mini"
    shutil.copytree(FIXTURE, dest)
    return dest


def test_plan_makes_no_request(tmp_path, capsys, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("plan must not build a client")

    monkeypatch.setattr("anthropic.AsyncAnthropic", boom)
    code = cli.main(["plan", "--suite", FIXTURE, "--runs", "3", "--results", str(tmp_path / "r.jsonl")])
    out = capsys.readouterr().out
    assert code == 0
    # 2 tasks x 4 conditions x 2 models x 3 runs. Only web-fetch and mcp cells can pause:
    # 24 cells x 1 + 24 cells x (1 + 3) = 120.
    assert "Cells: 48" in out
    assert "Requests: at least 48, at most 120 before retries" in out
    assert "Docs file: about" in out
    assert "No request was made." in out


def test_plan_refuses_a_docs_file_past_the_window(tmp_path, capsys):
    big = tmp_path / "big.txt"
    big.write_text("x" * 3_000_000, encoding="utf-8")  # about 1M tokens at 3 characters per token
    args = ["run", "--suite", FIXTURE, "--docs", str(big), "--max-requests", "1000", "--results", str(tmp_path / "r.jsonl")]
    code = cli.cmd_run(cli.build_parser().parse_args(args), cli.load_config(), client_factory=lambda: FakeClient(None))
    out = capsys.readouterr().out
    assert code == 2 and "Problem:" in out and "token window" in out


def test_plan_notes_the_long_prompt_rate(tmp_path, capsys):
    big = tmp_path / "big.txt"
    big.write_text("x" * 360_000, encoding="utf-8")  # about 120,000 tokens
    assert cli.main(["plan", "--suite", FIXTURE, "--docs", str(big), "--results", str(tmp_path / "r.jsonl")]) == 0
    assert "long-prompt rate" in capsys.readouterr().out


def test_run_refuses_without_key(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    code = cli.main(["run", "--suite", FIXTURE, "--max-requests", "1000", "--results", str(tmp_path / "r.jsonl")])
    out = capsys.readouterr().out
    assert code == 2
    assert out.startswith("Tasks: 2")  # the plan is printed first
    assert "ANTHROPIC_API_KEY is not set" in out
    assert not (tmp_path / "r.jsonl").exists()


def test_run_refuses_without_max_requests(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-a-real-key")
    code = cli.main(["run", "--suite", FIXTURE, "--results", str(tmp_path / "r.jsonl")])
    assert code == 2 and "--max-requests" in capsys.readouterr().out


def test_run_refuses_when_plan_needs_more(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-a-real-key")
    code = cli.main(["run", "--suite", FIXTURE, "--max-requests", "47", "--results", str(tmp_path / "r.jsonl")])
    assert code == 2 and "at least 48 requests" in capsys.readouterr().out


@pytest.mark.parametrize("bad", ['  - regex: "("\n', '  - all_of: "bearer token"\n'])
def test_run_refuses_malformed_checks(tmp_path, capsys, bad):
    root = _copy_fixture(tmp_path)
    (root / "tasks" / "broken.yaml").write_text(f"id: broken\nquestion: q\ngrade:\n{bad}", encoding="utf-8")
    client = FakeClient(lambda p, n: text_response("ANSWER: x"))
    args = cli.build_parser().parse_args(
        ["run", "--suite", str(root), "--max-requests", "1000", "--results", str(tmp_path / "r.jsonl")]
    )
    assert cli.cmd_run(args, cli.load_config(), client_factory=lambda: client) == 2
    assert client.calls == [] and "bad check" in capsys.readouterr().out


def test_run_with_fake_client_and_report(tmp_path, capsys):
    client = FakeClient(lambda p, n: text_response("ANSWER: 8089" if "port" in p["messages"][0]["content"] else "ANSWER: no idea"))
    results = tmp_path / "out" / "results.jsonl"
    args = cli.build_parser().parse_args(
        ["run", "--suite", FIXTURE, "--models", "small", "--conditions", "none,mcp", "--runs", "1",
         "--max-requests", "4", "--results", str(results)]
    )
    code = cli.cmd_run(args, cli.load_config(), client_factory=lambda: client)
    assert code == 0
    assert len(client.calls) == 4
    assert (tmp_path / "out" / "report.html").exists()
    md = (tmp_path / "out" / "REPORT.md").read_text()
    assert "50% (2/4)" not in md  # per condition, not pooled
    assert "| No docs | 50% (1/2)" in md

    assert cli.main(["report", "--results", str(results)]) == 0
    assert "4 graded answers" in capsys.readouterr().out


def test_unknown_condition_is_rejected():
    with pytest.raises(SystemExit):
        cli.main(["plan", "--suite", FIXTURE, "--conditions", "rag"])


def test_models_and_conditions_are_checked(tmp_path, capsys):
    results = str(tmp_path / "r.jsonl")
    assert cli.main(["plan", "--suite", FIXTURE, "--models", "haiku", "--results", results]) == 1
    assert "Unknown model 'haiku'" in capsys.readouterr().err
    assert cli.main(["plan", "--suite", FIXTURE, "--models", "small,claude-haiku-5-5",
                     "--conditions", "none,none", "--runs", "1", "--results", results]) == 0
    assert "Cells: 2 " in capsys.readouterr().out  # 2 tasks, counted once each


def test_suite_without_mcp(tmp_path, capsys):
    root = _copy_fixture(tmp_path)
    text = (root / "suite.yaml").read_text(encoding="utf-8").replace("mcp:\n  url: https://docs.example.com/mcp\n", "")
    (root / "suite.yaml").write_text(text, encoding="utf-8")
    assert cli.main(["lint", "--suite", str(root)]) == 0
    results = str(tmp_path / "r.jsonl")
    assert cli.main(["plan", "--suite", str(root), "--conditions", "none,docs-file", "--results", results]) == 0
    capsys.readouterr()
    assert cli.main(["plan", "--suite", str(root), "--results", results]) == 1
    assert "has no mcp.url" in capsys.readouterr().err


def test_bad_paths_and_keys_print_one_line(tmp_path, capsys):
    assert cli.main(["--config", str(tmp_path / "nope.yaml"), "plan", "--suite", FIXTURE]) == 1
    assert "nope.yaml" in capsys.readouterr().err
    root = _copy_fixture(tmp_path)
    (root / "tasks" / "nograde.yaml").write_text("id: nograde\nquestion: q\n", encoding="utf-8")
    assert cli.main(["lint", "--suite", str(root)]) == 1
    assert "missing key 'grade'" in capsys.readouterr().err
