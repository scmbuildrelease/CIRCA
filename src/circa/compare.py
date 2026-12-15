"""Compare a failed CI run with a passing one, deterministically and without CI-platform APIs.

Each side is a local CI log or JUnit XML report. Differences in failure lines, failing tests,
and versions or environment lines the logs print are reported as correlations observed
between the two runs, never as confirmed root causes.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Literal

from pydantic import BaseModel, Field

from .fingerprint import normalize_volatile_text
from .junit import JUnitReport, junit_failure_log, looks_like_junit, parse_junit
from .log_parser import failure_evidence_lines, record_text
from .models import AnalysisResult
from .pipeline import analyze_log
from .redaction import redact_secrets

COMPARISON_SCHEMA_VERSION = 1
MAX_LISTED = 25
CORRELATION_NOTE = (
    "These are differences observed between the two runs. They may correlate with the failure; "
    "none is a confirmed root cause."
)

VersionKind = Literal["dependency", "tool", "runner"]
# Dependency versions printed by package managers.
_PIP_INSTALLED = re.compile(r"\bSuccessfully installed (?P<packages>.+)$")
_PINNED = re.compile(r"(?<![\w.-])(?P<name>[A-Za-z][\w.-]*)==(?P<version>\d[\w.+!-]*)")
_NPM_PACKAGE = re.compile(r"(?<![\w/@.-])(?P<name>@?[a-z][\w.-]*(?:/[\w.-]+)?)@(?P<version>\d+\.\d+\.\d+[\w.+-]*)\b")
# Tool versions printed by setup steps or "--version" output.
_TOOL = re.compile(
    r"^\s*(?P<name>python|node|npm|yarn|pnpm|java|openjdk|javac|go|gcc|g\+\+|clang|rustc|cargo|cmake|bazel|"
    r"docker|gradle|maven|mvn|dotnet|ruby|pip|pytest|terraform|kubectl|helm)"
    r"(?:\s+version)?:?\s+(?:go)?v?(?P<version>\d+(?:\.\d+)+[\w.+-]*)",
    re.IGNORECASE,
)
# GitHub Actions runner set-up lines: "Current runner version: '2.321.0'", "Image: ubuntu-22.04".
_RUNNER = re.compile(
    r"^\s*(?P<name>Current runner version|Runner version|Image|Image Release|Version|Operating System)"
    r"\s*:\s*'?(?P<version>[^'\s][^']*?)'?\s*$"
)

_RUNNER_NAMES = {
    "current runner version": "runner version",
    "image": "runner image",
    "image release": "runner image release",
    "version": "runner image version",
    "operating system": "operating system",
}


class VersionDifference(BaseModel):
    """A version or environment value that differs between the runs."""

    kind: VersionKind
    name: str
    failed_run: str | None = None
    passing_run: str | None = None


class TestDifference(BaseModel):
    """A test that fails in the failed run, and what the passing run says about it."""

    __test__ = False  # not a pytest test class

    test_id: str
    in_passing_run: Literal["passed", "also_failed", "not_present", "unknown"]


class RunComparison(BaseModel):
    """Deterministic differences between a failed run and a passing run."""

    schema_version: int = COMPARISON_SCHEMA_VERSION
    failed_source: str
    passing_source: str
    failed_analysis: AnalysisResult
    new_failure_lines: list[str] = Field(default_factory=list)
    failing_tests: list[TestDifference] = Field(default_factory=list)
    version_differences: list[VersionDifference] = Field(default_factory=list)
    correlations: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


def observed_versions(log: str) -> dict[tuple[VersionKind, str], str]:
    """Return ``{(kind, name): version}`` for versions the log prints; the last mention wins."""

    found: dict[tuple[VersionKind, str], str] = {}
    for raw in log.splitlines():
        line = record_text(raw).strip()
        if installed := _PIP_INSTALLED.search(line):
            for package in installed.group("packages").split():
                name, _, version = package.rpartition("-")
                if name and version[:1].isdigit():
                    found["dependency", name.lower()] = version
            continue
        for match in _PINNED.finditer(line):
            found["dependency", match.group("name").lower()] = match.group("version")
        for match in _NPM_PACKAGE.finditer(line):
            found["dependency", match.group("name").lower()] = match.group("version")
        if tool := _TOOL.match(line):
            found["tool", tool.group("name").lower()] = tool.group("version")
        if runner := _RUNNER.match(line):
            name = runner.group("name").lower()
            found["runner", _RUNNER_NAMES.get(name, name)] = runner.group("version").strip()
    return found


def _version_differences(failed: str, passing: str) -> list[VersionDifference]:
    before, after = observed_versions(passing), observed_versions(failed)
    return [
        VersionDifference(kind=key[0], name=key[1], failed_run=after.get(key), passing_run=before.get(key))
        for key in sorted(set(before) | set(after))
        if before.get(key) != after.get(key)
    ]


def _normalized(lines: Iterable[str]) -> set[str]:
    return {normalize_volatile_text(record_text(line).strip()) for line in lines if line.strip()}


def _new_failure_lines(failed: str, passing: str) -> list[str]:
    seen_in_passing = _normalized(passing.splitlines())
    return [
        line
        for line in failure_evidence_lines(failed)
        if normalize_volatile_text(record_text(line).strip()) not in seen_in_passing
    ]


def _failing_tests(failed: JUnitReport | None, passing: JUnitReport | None) -> list[TestDifference]:
    if failed is None:
        return []
    passing_failed = {item.test_id for item in passing.failed} if passing else set()
    passing_passed = set(passing.passed_test_ids) if passing else set()

    def state(test_id: str) -> Literal["passed", "also_failed", "not_present", "unknown"]:
        if passing is None:
            return "unknown"
        if test_id in passing_failed:
            return "also_failed"
        return "passed" if test_id in passing_passed else "not_present"

    return [TestDifference(test_id=item.test_id, in_passing_run=state(item.test_id)) for item in failed.failed]


def _side(text: str) -> tuple[str, JUnitReport | None]:
    """Return the log text of one side; JUnit XML becomes its failed-test lines."""

    if looks_like_junit(text):
        report = parse_junit(text.encode("utf-8"))
        return junit_failure_log(report), report
    return redact_secrets(text), None


def _correlations(comparison: RunComparison) -> list[str]:
    statements = []
    for difference in comparison.version_differences:
        if difference.failed_run and difference.passing_run:
            statements.append(
                f"{difference.kind} {difference.name} changed from {difference.passing_run} (passing run) "
                f"to {difference.failed_run} (failed run)"
            )
        elif difference.failed_run:
            statements.append(
                f"{difference.kind} {difference.name} {difference.failed_run} appears only in the failed run"
            )
        else:
            statements.append(
                f"{difference.kind} {difference.name} {difference.passing_run} appears only in the passing run"
            )
    newly = [item.test_id for item in comparison.failing_tests if item.in_passing_run == "passed"]
    if newly:
        statements.append(f"{len(newly)} test(s) passed in the passing run and fail now: {', '.join(newly[:5])}")
    if comparison.new_failure_lines:
        statements.append(f"{len(comparison.new_failure_lines)} failure line(s) appear only in the failed run")
    return statements[:MAX_LISTED]


def compare_runs(failed_text: str, passing_text: str, *, failed_source: str, passing_source: str) -> RunComparison:
    """Compare two runs' artifacts; both are redacted before anything reads them."""

    failed_log, failed_junit = _side(failed_text)
    passing_log, passing_junit = _side(passing_text)
    notes: list[str] = []
    if (failed_junit is None) != (passing_junit is None):
        notes.append("One side is a JUnit report and the other a log; test results are compared only when both are.")
    if not failure_evidence_lines(failed_log):
        notes.append("The failed run shows no recognized failure lines.")
    if failure_evidence_lines(passing_log) and passing_junit is None and failed_junit is None:
        notes.append("The passing run also prints failure lines; it may not be a clean baseline.")
    comparison = RunComparison(
        failed_source=redact_secrets(failed_source),
        passing_source=redact_secrets(passing_source),
        failed_analysis=analyze_log(failed_log),
        new_failure_lines=_new_failure_lines(failed_log, passing_log)[:MAX_LISTED],
        failing_tests=_failing_tests(failed_junit, passing_junit)[:MAX_LISTED],
        # A JUnit report prints no versions, so they are compared only between two logs.
        version_differences=(
            _version_differences(failed_log, passing_log)[:MAX_LISTED] if failed_junit is passing_junit is None else []
        ),
        notes=notes,
    )
    comparison.correlations = _correlations(comparison)
    comparison.notes.append(CORRELATION_NOTE)
    return comparison
