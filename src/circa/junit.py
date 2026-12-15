"""Deterministic extraction of failed tests from JUnit XML reports.

Reports are untrusted input. They are parsed with the standard library's expat parser
with every DTD refused before it is read, so no entity (internal or external) is ever
expanded. Size, failure count, and stack trace length are bounded.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

# Bandit B407/B405: expat is used directly and a DOCTYPE aborts parsing (see _parse), so the
# XML attacks that rely on DTDs (entity expansion, external entities) cannot occur.
from xml.parsers import expat  # nosec B407

from pydantic import BaseModel, Field

from .inputs import InputError, read_bounded_bytes
from .redaction import redact_secrets

MAX_JUNIT_BYTES = 20 * 1024 * 1024
MAX_REPORTED_FAILURES = 200
MAX_TRACE_LINES = 30
MAX_TRACE_CHARS = 3000
MAX_MESSAGE_CHARS = 500
# "path/to/file.py:42" or a Java frame "(File.java:42)"; the first one names the location.
_LOCATION = re.compile(r"(?P<file>[\w./\\-]*\w\.\w{1,8})[:(\"', ]+(?:line )?(?P<line>\d+)")


class JUnitError(InputError):
    """A file that is not a well-formed, safe JUnit XML report."""


class JUnitFailure(BaseModel):
    """One failed or errored test case, with its location and a bounded stack trace."""

    test_id: str = Field(min_length=1)
    name: str
    classname: str | None = None
    suite: str | None = None
    kind: Literal["failure", "error"]
    type: str | None = None
    message: str | None = None
    file: str | None = None
    line: int | None = None
    trace: list[str] = Field(default_factory=list)


class JUnitReport(BaseModel):
    """Counts and failed tests of one JUnit XML report; all text is redacted."""

    tests: int = 0
    failures: int = 0
    errors: int = 0
    skipped: int = 0
    failed: list[JUnitFailure] = Field(default_factory=list)
    passed_test_ids: list[str] = Field(default_factory=list)
    truncated: bool = False


class _Builder:
    """Collects test cases from expat events; only JUnit elements are interpreted."""

    def __init__(self) -> None:
        self.report = JUnitReport()
        self.suites: list[str | None] = []
        self.case: dict[str, str] | None = None
        self.outcome: dict[str, str] | None = None  # the failure/error element of the current case
        self.outcome_kind: str | None = None
        self.skipped = False
        self.text: list[str] = []
        self.seen_root = False

    def start(self, tag: str, attributes: dict[str, str]) -> None:
        if not self.seen_root:
            if tag not in ("testsuites", "testsuite"):
                raise JUnitError(f"not a JUnit XML report: root element is <{tag[:40]}>")
            self.seen_root = True
        if tag == "testsuite":
            self.suites.append(attributes.get("name"))
        elif tag == "testcase":
            self.case, self.outcome, self.outcome_kind, self.skipped = attributes, None, None, False
        elif self.case is not None and tag in ("failure", "error") and self.outcome is None:
            self.outcome, self.outcome_kind, self.text = attributes, tag, []
        elif self.case is not None and tag == "skipped":
            self.skipped = True

    def data(self, text: str) -> None:
        if self.outcome is not None and sum(map(len, self.text)) < MAX_TRACE_CHARS * 2:
            self.text.append(text)

    def end(self, tag: str) -> None:
        if tag == "testsuite" and self.suites:
            self.suites.pop()
        elif tag == "testcase" and self.case is not None:
            self._finish_case(self.case)
            self.case = None

    def _finish_case(self, case: dict[str, str]) -> None:
        report = self.report
        name = case.get("name") or "unnamed"
        classname = case.get("classname") or None
        test_id = f"{classname}::{name}" if classname else name
        report.tests += 1
        if self.skipped and self.outcome is None:
            report.skipped += 1
            return
        if self.outcome is None:
            report.passed_test_ids.append(test_id)
            return
        if self.outcome_kind == "error":
            report.errors += 1
        else:
            report.failures += 1
        if len(report.failed) >= MAX_REPORTED_FAILURES:
            report.truncated = True
            return
        report.failed.append(_failure(case, self.outcome, self.outcome_kind or "failure", self.text, self.suites))


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


def _failure(
    case: dict[str, str], outcome: dict[str, str], kind: str, text: list[str], suites: list[str | None]
) -> JUnitFailure:
    trace = [line.rstrip() for line in "".join(text).strip("\n").splitlines() if line.strip()]
    trace = [_clip(line, MAX_MESSAGE_CHARS) for line in trace[:MAX_TRACE_LINES]]
    message = " ".join((outcome.get("message") or "").split()) or None
    file, line = case.get("file") or None, case.get("line")
    if file is None:
        located = next((match for item in trace if (match := _LOCATION.search(item))), None)
        if located is not None:
            file, line = located.group("file"), located.group("line")
    name = case.get("name") or "unnamed"
    classname = case.get("classname") or None
    return JUnitFailure(
        test_id=f"{classname}::{name}" if classname else name,
        name=name,
        classname=classname,
        suite=next((suite for suite in reversed(suites) if suite), None),
        kind="error" if kind == "error" else "failure",
        type=outcome.get("type") or None,
        message=_clip(message, MAX_MESSAGE_CHARS) if message else None,
        file=file,
        line=int(line) if line and line.isdigit() else None,
        trace=trace,
    )


def _refuse_dtd(*_: object) -> int:
    raise JUnitError("JUnit XML with a DOCTYPE or entity declaration is not accepted")


def parse_junit(data: bytes) -> JUnitReport:
    """Parse JUnit XML bytes; malformed or DTD-bearing XML raises ``JUnitError``."""

    builder = _Builder()
    parser = expat.ParserCreate()
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    parser.StartDoctypeDeclHandler = _refuse_dtd
    parser.EntityDeclHandler = _refuse_dtd
    parser.ExternalEntityRefHandler = _refuse_dtd
    parser.StartElementHandler = builder.start
    parser.EndElementHandler = builder.end
    parser.CharacterDataHandler = builder.data
    try:
        parser.Parse(data, True)
    except expat.ExpatError as error:
        raise JUnitError(f"malformed JUnit XML: {expat.errors.messages.get(error.code, 'parse error')}") from None
    if not builder.seen_root:
        raise JUnitError("not a JUnit XML report: no root element")
    # Credentials are redacted once, for every string the report carries.
    return JUnitReport.model_validate_json(redact_secrets(builder.report.model_dump_json()))


def read_junit(path: Path) -> JUnitReport:
    """Read and parse a JUnit XML report from a local file."""

    return parse_junit(read_bounded_bytes(path, MAX_JUNIT_BYTES, "JUnit XML"))


def looks_like_junit(text: str) -> bool:
    """Whether decoded text appears to be a JUnit XML document rather than a log."""

    head = text.lstrip("﻿ \t\r\n")[:2000]
    return head.startswith("<") and ("<testsuite" in head or "<testsuites" in head)


def junit_failure_log(report: JUnitReport) -> str:
    """Render failed tests as log lines the deterministic engine reads.

    Each test becomes a ``FAILED``/``ERROR`` line naming the test, its location, the error
    type, and message, followed by its bounded stack trace. Nothing is inferred.
    """

    lines: list[str] = []
    for failure in report.failed:
        location = f" ({failure.file}{f':{failure.line}' if failure.line else ''})" if failure.file else ""
        kind = "ERROR" if failure.kind == "error" else "FAILED"
        detail = ": ".join(part for part in (failure.type, failure.message) if part)
        lines.append(f"{kind} {failure.test_id}{location}{f' - {detail}' if detail else ''}")
        lines.extend(failure.trace)
    return "\n".join(lines)
