"""Deterministic graders.

A task's `grade` is a list of checks. The answer passes when every check
passes. Matching ignores case and runs of whitespace.

Check shapes (YAML):
    - all_of: ["lead technical writer"]
    - any_of: ["pinecone"]
    - none_of: ["sonnet"]
    - regex: "feb(ruary)?\\s+2026"
    - number: 89
      tolerance: 0

Each check reads the final answer: the text after the last "ANSWER:" line the
model writes ("**ANSWER**:" and "Final answer:" count too). A reply with no
such line fails. The checks still run on the whole reply, so the result line
shows what they would have found, and it records that the line was missing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

GRADER_TYPES = ("all_of", "any_of", "none_of", "regex", "number")

_ANSWER_LINE = re.compile(
    r"^[\s>*_#`-]*(?:final\s+)?answer[*_`]*\s*[:：]\s*(.*)$", re.IGNORECASE | re.MULTILINE
)
_NUMBER = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?")


def normalize(text: str) -> str:
    """Lowercase, fold curly quotes, and collapse every run of whitespace."""
    text = text.replace("’", "'").replace("‘", "'")
    text = text.replace("“", '"').replace("”", '"')
    return " ".join(text.casefold().split())


def extract_final_answer(reply: str) -> tuple[str, bool]:
    """Return (answer, found). The answer is the text after the last ANSWER: marker."""
    matches = list(_ANSWER_LINE.finditer(reply or ""))
    if not matches:
        return (reply or "").strip(), False
    last = matches[-1]
    rest = last.group(1).strip(" *_`")
    if not rest:
        # "ANSWER:" alone on a line, with the answer on the next line.
        tail = reply[last.end():].strip().splitlines()
        rest = tail[0].strip() if tail else ""
    return rest.strip(" *_`"), True


def numbers_in(text: str) -> list[float]:
    out = []
    for m in _NUMBER.finditer(text):
        raw = m.group(0).replace(",", "")
        try:
            out.append(float(raw))
        except ValueError:
            continue
    return out


@dataclass
class CheckResult:
    kind: str
    passed: bool
    detail: str


@dataclass
class GradeResult:
    passed: bool
    final_answer: str
    answer_line_found: bool
    checks: list[CheckResult] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "final_answer": self.final_answer,
            "answer_line_found": self.answer_line_found,
            "checks": [c.__dict__ for c in self.checks],
        }


def check_kind(check: dict[str, Any]) -> str:
    if not isinstance(check, dict):
        raise ValueError(f"A check must be a mapping, got {check!r}")
    kinds = [k for k in GRADER_TYPES if k in check]
    if len(kinds) != 1:
        raise ValueError(f"A check needs exactly one of {GRADER_TYPES}, got {sorted(check)}")
    return kinds[0]


def validate_check(check: dict[str, Any]) -> None:
    """Raise ValueError (or re.error) if a check is malformed. Used by lint and run."""
    kind = check_kind(check)
    value = check[kind]
    if kind in ("all_of", "any_of", "none_of"):
        if not isinstance(value, list) or not value or not all(isinstance(v, str) and v.strip() for v in value):
            raise ValueError(f"{kind} needs a non-empty list of strings")
    elif kind == "regex":
        re.compile(str(value), re.IGNORECASE)
    elif kind == "number":
        float(value)
        float(check.get("tolerance", 0))


def run_check(check: dict[str, Any], answer: str) -> CheckResult:
    kind = check_kind(check)
    value = check[kind]
    norm = normalize(answer)
    if kind == "all_of":
        missing = [v for v in value if normalize(v) not in norm]
        return CheckResult(kind, not missing, f"missing {missing}" if missing else "all present")
    if kind == "any_of":
        hit = [v for v in value if normalize(v) in norm]
        return CheckResult(kind, bool(hit), f"found {hit}" if hit else "none present")
    if kind == "none_of":
        hit = [v for v in value if normalize(v) in norm]
        return CheckResult(kind, not hit, f"found forbidden {hit}" if hit else "none present")
    if kind == "regex":
        ok = re.search(str(value), norm, re.IGNORECASE) is not None
        return CheckResult(kind, ok, "matched" if ok else "no match")
    # number: the first number in the answer must be within tolerance.
    target = float(value)
    tol = float(check.get("tolerance", 0))
    nums = numbers_in(answer)
    if not nums:
        return CheckResult(kind, False, "no number in answer")
    first = nums[0]
    ok = abs(first - target) <= tol
    return CheckResult(kind, ok, f"first number {first:g}, expected {target:g} +/- {tol:g}")


def grade(checks: list[dict[str, Any]], reply: str) -> GradeResult:
    answer, found = extract_final_answer(reply)
    results = [run_check(c, answer) for c in checks]
    return GradeResult(
        passed=found and bool(results) and all(r.passed for r in results),
        final_answer=answer,
        answer_line_found=found,
        checks=results,
    )
