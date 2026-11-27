from __future__ import annotations

from pathlib import Path

from agent_docs_eval.cli import main
from agent_docs_eval.config import Task
from agent_docs_eval.lint import lint_suite

FIXTURE = Path(__file__).parent / "fixtures" / "mini"


def test_fixture_suite_passes(suite, docs_text):
    report = lint_suite(suite, docs_text)
    assert report.ok, report.issues
    assert report.tasks == 2


def test_stale_answers_are_caught(suite, docs_text):
    suite.tasks = [
        Task("gone-number", "q", [{"number": 443}]),
        Task("partial-number", "q", [{"number": 89}]),  # 8089 is in the docs, 89 alone is not
        Task("gone-phrase", "q", [{"all_of": ["api key"]}]),
        Task("gone-any", "q", [{"any_of": ["oauth", "saml"]}]),
        Task("gone-regex", "q", [{"regex": "march 2026"}]),
        Task("gone-evidence", "q", [{"number": 8089}], evidence=["listens on port 80."]),
        Task("bad-check", "q", [{"all_of": []}]),
    ]
    report = lint_suite(suite, docs_text)
    flagged = {i.task for i in report.issues}
    assert flagged == {t.id for t in suite.tasks}


def test_found_answers_pass(suite, docs_text):
    suite.tasks = [
        Task("comma-number", "q", [{"number": 1000}]),
        Task("case-space", "q", [{"all_of": ["BEARER   token"]}]),
        Task("none-of-is-not-checked", "q", [{"none_of": ["not in the docs at all"]}, {"number": 64}]),
        Task("regex", "q", [{"regex": "feb(ruary)? 2026"}]),
    ]
    assert lint_suite(suite, docs_text).ok


def test_number_formats(suite):
    from agent_docs_eval.lint import _number_in

    assert _number_in("There are 1000000 rows.", 1000000.0)
    assert _number_in("Pi is 3.14159265 here.", 3.14159265)
    assert not _number_in("Pi is 3.14 here.", 3.14159265)


def test_none_of_alone_is_not_a_check(suite, docs_text):
    suite.tasks = [Task("weak", "q", [{"none_of": ["basic auth"]}])]
    assert [i.task for i in lint_suite(suite, docs_text).issues] == ["weak"]


def test_tasks_without_evidence_are_named(suite, docs_text):
    report = lint_suite(suite, docs_text)
    assert report.no_evidence == ["port"]


def test_suite_name_must_match_folder(suite, docs_text):
    suite.name = "other"
    assert [i.task for i in lint_suite(suite, docs_text).issues] == ["(suite)"]


def test_duplicate_ids(suite, docs_text):
    suite.tasks = [Task("a", "q", [{"number": 8089}]), Task("a", "q", [{"number": 250}])]
    assert [i.message for i in lint_suite(suite, docs_text).issues] == ["duplicate task id"]


def test_lint_command_exit_codes(tmp_path, capsys):
    assert main(["lint", "--suite", str(FIXTURE)]) == 0
    stale = tmp_path / "stale.txt"
    stale.write_text("The Widget API listens on port 443.", encoding="utf-8")
    assert main(["lint", "--suite", str(FIXTURE), "--docs", str(stale)]) == 1
    out = capsys.readouterr().out
    assert "number not in docs: 8089" in out
