"""Offline checks on a suite before any money is spent.

For every task, the text each check looks for has to appear in the suite's
docs file. If the docs changed and that text is gone, the task is stale and
lint fails. This shows the text is somewhere in the file, not that it is
still the answer to the question, so give each task an `evidence` phrase:
the sentence or table row that states the answer. Lint names the tasks that
have none.

What "appears" means for each check:
    all_of   every string appears in the docs
    any_of   at least one string appears
    regex    the pattern matches somewhere in the docs
    number   the number appears as a whole token (89 matches "89%" but not "189")
    none_of  not checked: it names wrong answers, which may well appear in the docs

Lint also fails a task whose only checks are none_of, since "I don't know"
would pass it, and a suite whose name is not its folder's name, since results
are filed under the name.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .config import Suite
from .grading import check_kind, normalize, validate_check


@dataclass
class LintIssue:
    task: str
    message: str


@dataclass
class LintReport:
    tasks: int
    issues: list[LintIssue] = field(default_factory=list)
    no_evidence: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.issues


def _number_text(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else str(value)


def _number_in(docs: str, value: float) -> bool:
    text = _number_text(value)
    variants = {text}
    if value >= 1000 and float(value).is_integer():
        variants.add(f"{int(value):,}")
    for v in variants:
        if re.search(rf"(?<![\d.,]){re.escape(v)}(?![\d]|[.,]\d)", docs):
            return True
    return False


def check_issues(suite: Suite) -> list[LintIssue]:
    """Problems in the task files themselves, found without the docs. run refuses to start on any."""
    issues: list[LintIssue] = []
    seen: set[str] = set()
    if not suite.tasks:
        issues.append(LintIssue("(suite)", "no tasks found"))
    if suite.name != suite.root.name:
        issues.append(
            LintIssue("(suite)", f"name in suite.yaml is {suite.name!r} but the folder is {suite.root.name!r}")
        )
    for task in suite.tasks:
        if task.id in seen:
            issues.append(LintIssue(task.id, "duplicate task id"))
        seen.add(task.id)
        if not task.grade:
            issues.append(LintIssue(task.id, "no grade checks"))
        kinds = []
        for check in task.grade:
            try:
                validate_check(check)
                kinds.append(check_kind(check))
            except (ValueError, re.error) as exc:
                issues.append(LintIssue(task.id, f"bad check {check}: {exc}"))
        if kinds and all(k == "none_of" for k in kinds):
            issues.append(LintIssue(task.id, "every check is none_of, so a reply like \"I don't know\" would pass"))
    return issues


def lint_suite(suite: Suite, docs_text: str) -> LintReport:
    report = LintReport(tasks=len(suite.tasks), issues=check_issues(suite))
    norm_docs = normalize(docs_text)
    for task in suite.tasks:
        if not task.evidence:
            report.no_evidence.append(task.id)
        for check in task.grade:
            try:
                validate_check(check)
            except (ValueError, re.error):
                continue  # already reported
            kind = check_kind(check)
            value = check[kind]
            if kind == "all_of":
                for v in value:
                    if normalize(v) not in norm_docs:
                        report.issues.append(LintIssue(task.id, f"all_of term not in docs: {v!r}"))
            elif kind == "any_of":
                if not any(normalize(v) in norm_docs for v in value):
                    report.issues.append(LintIssue(task.id, f"no any_of term in docs: {value}"))
            elif kind == "regex":
                if not re.search(str(value), norm_docs, re.IGNORECASE):
                    report.issues.append(LintIssue(task.id, f"regex matches nothing in docs: {value!r}"))
            elif kind == "number":
                if not _number_in(docs_text, float(value)):
                    report.issues.append(LintIssue(task.id, f"number not in docs: {_number_text(float(value))}"))
        for phrase in task.evidence:
            if normalize(phrase) not in norm_docs:
                report.issues.append(LintIssue(task.id, f"evidence not in docs: {phrase!r}"))
    return report
