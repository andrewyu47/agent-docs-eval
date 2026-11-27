from __future__ import annotations

import pytest

from agent_docs_eval.grading import extract_final_answer, grade, normalize, run_check, validate_check


def test_normalize_case_whitespace_quotes():
    assert normalize("  Lead\n Technical\tWRITER  ") == "lead technical writer"
    assert normalize("Andrew’s") == "andrew's"


def test_extract_last_answer_line():
    reply = "Some thinking.\nANSWER: wrong\nMore.\n**Answer:** Lead Technical Writer"
    assert extract_final_answer(reply) == ("Lead Technical Writer", True)


def test_extract_answer_on_next_line():
    assert extract_final_answer("ANSWER:\n  89%\n") == ("89%", True)


def test_no_answer_line_reads_whole_reply():
    answer, found = extract_final_answer("It is port 8089.")
    assert found is False and answer == "It is port 8089."


def test_no_answer_line_fails():
    reply = "I don't know the URL. By convention it might be https://andrewyu.app/mcp, but I can't confirm that."
    result = grade([{"all_of": ["andrewyu.app/mcp"]}], reply)
    assert not result.passed and not result.answer_line_found
    assert result.checks[0].passed  # the checks still ran, for the record


@pytest.mark.parametrize("reply", ["**ANSWER**: 89%", "Final answer: 89%", "__Answer__: 89%", "`ANSWER`: 89%"])
def test_markdown_answer_lines(reply):
    text = "In the eval of 15 tasks the small model reached 89%.\n" + reply
    assert extract_final_answer(text) == ("89%", True)
    assert grade([{"number": 89}], text).passed


def test_all_of_any_of_none_of():
    ans = "Lead   technical WRITER at Salesforce"
    assert run_check({"all_of": ["lead technical writer", "salesforce"]}, ans).passed
    assert not run_check({"all_of": ["lead technical writer", "pinecone"]}, ans).passed
    assert run_check({"any_of": ["pinecone", "salesforce"]}, ans).passed
    assert not run_check({"any_of": ["pinecone"]}, ans).passed
    assert run_check({"none_of": ["pinecone"]}, ans).passed
    assert not run_check({"none_of": ["SALESFORCE"]}, ans).passed


def test_regex_is_case_and_space_insensitive():
    assert run_check({"regex": "feb(ruary)?\\.? 2026"}, "February   2026").passed
    assert run_check({"regex": "search_?portfolio"}, "SearchPortfolio").passed
    assert not run_check({"regex": "feb(ruary)? 2026"}, "March 2026").passed


@pytest.mark.parametrize(
    "answer,passed",
    [("89%", True), ("89", True), ("about 89 percent", True), ("100%", False), ("189", False), ("8.9", False), ("none", False)],
)
def test_number_exact(answer, passed):
    assert run_check({"number": 89}, answer).passed is passed


def test_number_reads_first_number_and_commas():
    assert run_check({"number": 1000}, "1,000 per page, not 250").passed
    assert not run_check({"number": 250}, "1,000 per page, not 250").passed


def test_number_tolerance():
    assert run_check({"number": 70, "tolerance": 2}, "72").passed
    assert not run_check({"number": 70, "tolerance": 2}, "73").passed


def test_grade_needs_every_check():
    checks = [{"all_of": ["bearer token"]}, {"none_of": ["basic auth"]}]
    assert grade(checks, "Use a bearer token.\nANSWER: bearer token").passed
    assert not grade(checks, "ANSWER: bearer token or Basic Auth").passed


def test_grade_with_no_checks_fails():
    assert not grade([], "ANSWER: anything").passed


def test_validate_check_rejects_bad_shapes():
    with pytest.raises(ValueError):
        validate_check({"all_of": []})
    with pytest.raises(ValueError):
        validate_check({"all_of": ["x"], "any_of": ["y"]})
    with pytest.raises(ValueError):
        validate_check({"shape": "x"})
