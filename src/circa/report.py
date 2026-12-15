"""Versioned, structured investigation reports in JSON and Markdown.

The report separates what CIRCA established deterministically, what verified team history
says, and what a local LLM only hypothesized. Its JSON layout is a compatibility contract:
fields may be added in a minor release; renaming or removing one increments
``REPORT_SCHEMA_VERSION``.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Literal

from pydantic import BaseModel, Field

from .junit import JUnitFailure, JUnitReport
from .models import AnalysisResult, CauseCategory, HistoricalIncident, PerformanceAssessment
from .pipeline import Investigation, InvestigationOutcome

REPORT_SCHEMA_VERSION = 1
ReportStatus = InvestigationOutcome


class Classification(BaseModel):
    """The deterministic classification; it is never changed by an LLM."""

    category: CauseCategory
    confidence: float
    root_cause: str
    owner: str
    fingerprint: str
    source: Literal["deterministic"] = "deterministic"


class HistoricalMatch(BaseModel):
    """A historical incident the analysis matched, with its review state."""

    id: str
    title: str | None = None
    status: str | None = None
    synthetic: bool | None = None
    match_reason: str | None = None
    validated_fix: str | None = None


class RecommendedAction(BaseModel):
    """One suggested next step and where it came from; ``verified`` only for a validated fix."""

    action: str
    source: Literal["deterministic", "historical_incident", "ai_hypothesis"]
    verified: bool = False


class AIHypothesis(BaseModel):
    """A local LLM's diagnosis: an unverified hypothesis, kept apart from the findings."""

    verified: Literal[False] = False
    model: str | None = None
    category: CauseCategory
    confidence: float
    root_cause: str
    suggested_fix: str | None = None
    validation_steps: list[str] = Field(default_factory=list)
    missing_evidence: list[str] = Field(default_factory=list)
    cited_evidence: list[str] = Field(default_factory=list)


class TestSummary(BaseModel):
    """Counts and failed tests from a JUnit XML report."""

    __test__ = False  # not a pytest test class

    tests: int
    failures: int
    errors: int
    skipped: int
    failed_tests: list[JUnitFailure] = Field(default_factory=list)
    truncated: bool = False


class Report(BaseModel):
    """One CIRCA investigation report (schema version ``REPORT_SCHEMA_VERSION``)."""

    schema_version: int = REPORT_SCHEMA_VERSION
    circa_version: str
    command: str
    source: str
    status: ReportStatus
    classification: Classification
    # Exact (redacted) log lines that state the failure.
    evidence: list[str] = Field(default_factory=list)
    # Why the deterministic analyzer reached its classification.
    analysis_evidence: list[str] = Field(default_factory=list)
    historical_matches: list[HistoricalMatch] = Field(default_factory=list)
    recommended_actions: list[RecommendedAction] = Field(default_factory=list)
    ai_hypothesis: AIHypothesis | None = None
    llm_called: bool = False
    tests: TestSummary | None = None
    performance_assessment: PerformanceAssessment | None = None
    notes: list[str] = Field(default_factory=list)


def _classification(analysis: AnalysisResult) -> Classification:
    return Classification(
        category=analysis.category,
        confidence=analysis.confidence,
        root_cause=analysis.root_cause,
        owner=analysis.owner,
        fingerprint=analysis.fingerprint,
    )


def _matches(analysis: AnalysisResult, incidents: Iterable[HistoricalIncident]) -> list[HistoricalMatch]:
    known = {incident.id: incident for incident in incidents}
    matches = []
    for incident_id in analysis.matched_incident_ids:
        incident = known.get(incident_id)
        matches.append(
            HistoricalMatch(id=incident_id)
            if incident is None
            else HistoricalMatch(
                id=incident_id,
                title=incident.title,
                status=incident.status,
                synthetic=incident.synthetic,
                match_reason="deterministic keyword match",
            )
        )
    return matches


def _tests(junit: JUnitReport | None) -> TestSummary | None:
    if junit is None:
        return None
    return TestSummary(
        tests=junit.tests,
        failures=junit.failures,
        errors=junit.errors,
        skipped=junit.skipped,
        failed_tests=junit.failed,
        truncated=junit.truncated,
    )


def report_from_analysis(
    analysis: AnalysisResult,
    *,
    command: str,
    source: str,
    circa_version: str,
    has_failure_evidence: bool,
    log_evidence: Iterable[str] = (),
    incidents: Iterable[HistoricalIncident] = (),
    junit: JUnitReport | None = None,
    notes: Iterable[str] = (),
) -> Report:
    """Build a report from deterministic analysis alone (``analyze-log``, ``analyze-junit``)."""

    return Report(
        circa_version=circa_version,
        command=command,
        source=source,
        status="deterministic_only" if has_failure_evidence else "no_failure_evidence",
        classification=_classification(analysis),
        evidence=list(log_evidence),
        analysis_evidence=analysis.evidence,
        historical_matches=_matches(analysis, incidents),
        recommended_actions=[RecommendedAction(action=analysis.recommendation, source="deterministic")],
        tests=_tests(junit),
        performance_assessment=analysis.performance_assessment,
        notes=list(notes),
    )


def report_from_investigation(
    investigation: Investigation,
    *,
    command: str,
    source: str,
    circa_version: str,
    incidents: Iterable[HistoricalIncident] = (),
    junit: JUnitReport | None = None,
    notes: Iterable[str] = (),
) -> Report:
    """Build a report from ``investigate-log``: history first, then any unverified AI hypothesis."""

    analysis = investigation.analysis
    matches = _matches(analysis, incidents)
    actions: list[RecommendedAction] = []
    incident = investigation.matched_incident
    if incident is not None:
        fix = incident.fix
        validated = investigation.outcome == "known_solution" and fix is not None
        entry = HistoricalMatch(
            id=incident.id,
            title=incident.title,
            status=incident.status,
            synthetic=incident.synthetic,
            match_reason=investigation.match_reason,
            validated_fix=fix.description if validated and fix is not None else None,
        )
        matches = [entry, *(match for match in matches if match.id != incident.id)]
        if validated and fix is not None:
            actions.append(RecommendedAction(action=fix.description, source="historical_incident", verified=True))
    actions.append(RecommendedAction(action=analysis.recommendation, source="deterministic"))
    hypothesis = None
    diagnosis = investigation.diagnosis
    if diagnosis is not None:
        hypothesis = AIHypothesis(
            model=investigation.llm_model,
            category=diagnosis.category,
            confidence=diagnosis.confidence,
            root_cause=diagnosis.root_cause,
            suggested_fix=diagnosis.suggested_fix,
            validation_steps=diagnosis.validation_steps,
            missing_evidence=diagnosis.missing_evidence,
            cited_evidence=diagnosis.evidence,
        )
        if diagnosis.suggested_fix:
            actions.append(RecommendedAction(action=diagnosis.suggested_fix, source="ai_hypothesis"))
    return Report(
        circa_version=circa_version,
        command=command,
        source=source,
        status=investigation.outcome,
        classification=_classification(analysis),
        evidence=investigation.evidence,
        analysis_evidence=analysis.evidence,
        historical_matches=matches,
        recommended_actions=actions,
        ai_hypothesis=hypothesis,
        llm_called=investigation.llm_called,
        tests=_tests(junit),
        performance_assessment=analysis.performance_assessment,
        notes=[*investigation.notes, *notes],
    )


_MARKDOWN_SPECIAL = str.maketrans({character: f"\\{character}" for character in "\\`*_[]<>|#!"})


def _md(text: str) -> str:
    """Inline Markdown text: special characters escaped, kept on one line."""

    return " ".join(text.split()).translate(_MARKDOWN_SPECIAL)


def _code_block(lines: list[str]) -> list[str]:
    """A fenced block longer than any backtick run inside, so log text cannot close it."""

    fence = "`" * max(3, _longest_backticks(lines) + 1)
    return [fence + "text", *lines, fence]


def _longest_backticks(lines: list[str]) -> int:
    longest = 0
    for line in lines:
        run = 0
        for character in line:
            run = run + 1 if character == "`" else 0
            longest = max(longest, run)
    return longest


def render_markdown(report: Report) -> str:
    """Render a report as Markdown; log text appears only inside fenced code blocks."""

    result = report.classification
    out = [
        "# CIRCA Investigation Report",
        "",
        f"- **Status:** {report.status}",
        f"- **Source:** {_md(report.source)}",
        f"- **Category:** {result.category} (confidence {result.confidence:.2f}, deterministic)",
        f"- **Owner:** {_md(result.owner)}",
        f"- **Fingerprint:** `{result.fingerprint}`",
        f"- **LLM called:** {'yes' if report.llm_called else 'no'}",
        "",
        "## Root cause (deterministic)",
        "",
        _md(result.root_cause),
        "",
        "## Evidence",
        "",
    ]
    out += _code_block(report.evidence) if report.evidence else ["No recognized failure lines."]
    if report.analysis_evidence:
        out += ["", "Deterministic reasoning:", ""]
        out += [f"- {_md(item)}" for item in report.analysis_evidence]
    if report.tests is not None:
        tests = report.tests
        out += [
            "",
            "## Failed tests",
            "",
            f"{tests.tests} tests: {tests.failures} failed, {tests.errors} errors, {tests.skipped} skipped.",
            "",
        ]
        for failure in tests.failed_tests:
            location = f" ({_md(failure.file)}{f':{failure.line}' if failure.line else ''})" if failure.file else ""
            detail = ": ".join(part for part in (failure.type, failure.message) if part)
            out.append(f"- {failure.kind}: {_md(failure.test_id)}{location}{f' — {_md(detail)}' if detail else ''}")
        if tests.truncated:
            out.append("- (more failed tests were not listed)")
    out += ["", "## Historical matches", ""]
    if not report.historical_matches:
        out.append("None.")
    for match in report.historical_matches:
        state = ", ".join(
            part for part in (match.status, "synthetic" if match.synthetic else None, match.match_reason) if part
        )
        title = f": {_md(match.title)}" if match.title else ""
        out.append(f"- {_md(match.id)}{title}{f' ({_md(state)})' if state else ''}")
        if match.validated_fix:
            out.append(f"  - Validated fix: {_md(match.validated_fix)}")
    out += ["", "## Recommended actions", ""]
    labels = {
        "deterministic": "deterministic recommendation",
        "historical_incident": "validated fix from a verified incident",
        "ai_hypothesis": "AI suggestion, unverified",
    }
    for action in report.recommended_actions:
        out.append(f"- {_md(action.action)} *({labels[action.source]})*")
    out.append("")
    out.append("CIRCA never runs these actions; a person decides whether they apply.")
    hypothesis = report.ai_hypothesis
    if hypothesis is not None:
        out += [
            "",
            "## AI hypothesis (unverified)",
            "",
            (
                f"> Generated by a local LLM ({_md(hypothesis.model or 'unknown model')}). "
                "It is a hypothesis, not a finding, and does not change the deterministic category."
            ),
            "",
            f"- **Suggested category:** {hypothesis.category} (confidence {hypothesis.confidence:.2f})",
            f"- **Candidate root cause:** {_md(hypothesis.root_cause)}",
        ]
        out += [f"- **Validation step:** {_md(step)}" for step in hypothesis.validation_steps]
        out += [f"- **Missing evidence:** {_md(item)}" for item in hypothesis.missing_evidence]
        if hypothesis.cited_evidence:
            out += ["", "Cited log lines:", "", *_code_block(hypothesis.cited_evidence)]
    if report.performance_assessment is not None:
        assessment = report.performance_assessment
        out += [
            "",
            "## Performance assessment (hypothesis)",
            "",
            f"- **Candidate cause:** {assessment.candidate_cause}",
            f"- **Recommendation:** {_md(assessment.recommendation)}",
        ]
    if report.notes:
        out += ["", "## Notes", ""]
        out += [f"- {_md(note)}" for note in report.notes]
    out += ["", f"<sub>CIRCA {_md(report.circa_version)}, report schema {report.schema_version}</sub>", ""]
    return "\n".join(out)
