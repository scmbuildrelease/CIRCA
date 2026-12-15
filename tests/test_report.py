"""Structured reports: one schema for JSON and Markdown, AI output kept apart and unverified."""

import json
from pathlib import Path
from unittest.mock import patch

from typer.testing import CliRunner

from circa.cli import app
from circa.models import LLMDiagnosis
from circa.pipeline import analyze_log, investigate_log, log_evidence
from circa.report import (
    REPORT_SCHEMA_VERSION,
    render_markdown,
    report_from_analysis,
    report_from_investigation,
)

runner = CliRunner()
EXAMPLES = Path(__file__).parents[1] / "examples"
DISK_LOG = EXAMPLES / "demo_disk_full.log"
UNKNOWN_LOG = EXAMPLES / "demo_unknown_failure.log"
INSUFFICIENT_LOG = EXAMPLES / "demo_insufficient_evidence.log"
SIGNTOOL_LINE = "2026-10-24T09:30:07Z [ERROR] signtool rejected bundle: certificate chain expired on 2026-10-23"
REQUIRED_FIELDS = {
    "schema_version",
    "circa_version",
    "command",
    "source",
    "status",
    "classification",
    "evidence",
    "historical_matches",
    "recommended_actions",
    "llm_called",
    "notes",
}


class FakeProvider:
    model = "qwen2.5:1.5b"

    def __init__(self, diagnosis: LLMDiagnosis | None = None, **_: object) -> None:
        self.diagnosis = diagnosis

    def diagnose(self, prompt: str) -> LLMDiagnosis | None:
        return self.diagnosis


def _diagnosis() -> LLMDiagnosis:
    return LLMDiagnosis(
        category="infrastructure",
        confidence=0.6,
        root_cause="Hypothesis: the signing certificate chain expired before packaging.",
        evidence=[SIGNTOOL_LINE],
        suggested_fix="Renew the signing certificate chain on the signing service.",
        validation_steps=["Re-run packaging and confirm the bundle is signed."],
        missing_evidence=["Certificate expiry details."],
    )


def test_analyze_log_report_has_the_documented_fields() -> None:
    result = runner.invoke(app, ["analyze-log", str(DISK_LOG), "--report", "json"])

    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert REQUIRED_FIELDS <= set(report)
    assert report["schema_version"] == REPORT_SCHEMA_VERSION
    assert report["command"] == "analyze-log" and report["source"] == "demo_disk_full.log"
    assert report["status"] == "deterministic_only"
    assert report["classification"] == report["classification"] | {"category": "hardware", "source": "deterministic"}
    assert report["recommended_actions"][0]["source"] == "deterministic"
    assert report["recommended_actions"][0]["verified"] is False
    assert report["historical_matches"] and all("title" in match for match in report["historical_matches"])


def test_existing_json_output_is_unchanged() -> None:
    """--json keeps the 0.x AnalysisResult shape; the report is opt-in."""

    result = runner.invoke(app, ["analyze-log", str(DISK_LOG), "--json"])

    assert json.loads(result.stdout) == json.loads(analyze_log(DISK_LOG.read_text()).model_dump_json())


def test_no_failure_evidence_status() -> None:
    log = "2026-10-24T09:30:02Z [INFO] all good\n"
    report = report_from_analysis(
        analyze_log(log), command="analyze-log", source="x", circa_version="1.0.0", has_failure_evidence=False
    )

    assert report.status == "no_failure_evidence"


def test_ai_hypothesis_is_separate_unverified_and_names_the_model() -> None:
    investigation = investigate_log(UNKNOWN_LOG.read_text(), [], FakeProvider(_diagnosis()), source_name="ci.log")
    report = report_from_investigation(investigation, command="investigate-log", source="ci.log", circa_version="1.0.0")

    assert report.status == "new_diagnosis" and report.llm_called
    hypothesis = report.ai_hypothesis
    assert hypothesis is not None and hypothesis.verified is False
    assert hypothesis.model == "qwen2.5:1.5b"
    assert hypothesis.root_cause.startswith("Hypothesis:")
    # The deterministic classification is not replaced by the hypothesis.
    assert report.classification.category == investigation.analysis.category
    assert report.classification.root_cause == investigation.analysis.root_cause
    ai_actions = [action for action in report.recommended_actions if action.source == "ai_hypothesis"]
    assert ai_actions and not any(action.verified for action in ai_actions)

    markdown = render_markdown(report)
    assert "## AI hypothesis (unverified)" in markdown
    assert "(qwen2.5:1.5b)" in markdown
    assert "*(AI suggestion, unverified)*" in markdown


def test_known_solution_reports_the_validated_fix_as_verified(tmp_path: Path) -> None:
    path = tmp_path / "team.json"
    draft = EXAMPLES / "incident_draft.json"
    assert runner.invoke(app, ["knowledge", "add", str(draft), "--knowledge", str(path), "--yes"]).exit_code == 0
    verify = ["knowledge", "verify", "team-hardware-scratch-disk-001", "--knowledge", str(path)]
    assert runner.invoke(app, [*verify, "--reviewer", "reviewer", "--yes"]).exit_code == 0

    with patch("circa.cli.OllamaProvider", return_value=FakeProvider(None)):
        result = runner.invoke(app, ["investigate-log", str(DISK_LOG), "--knowledge", str(path), "--report", "json"])

    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["status"] == "known_solution" and report["llm_called"] is False
    first = report["historical_matches"][0]
    assert first["id"] == "team-hardware-scratch-disk-001" and first["status"] == "verified"
    verified = [action for action in report["recommended_actions"] if action["verified"]]
    assert [action["source"] for action in verified] == ["historical_incident"]


def test_investigate_log_markdown_report_never_saves_without_knowledge() -> None:
    with patch("circa.cli.OllamaProvider", return_value=FakeProvider(_diagnosis())):
        result = runner.invoke(app, ["investigate-log", str(UNKNOWN_LOG), "--report", "markdown"])

    assert result.exit_code == 0, result.output
    assert result.stdout.startswith("# CIRCA Investigation Report")
    assert "Draft not saved: pass --knowledge PATH" in result.stderr


def test_markdown_escapes_log_text_and_fences_it() -> None:
    log = (
        "2026-10-24T09:30:07Z [ERROR] build failed: <script>alert(1)</script> ![x](http://127.0.0.1:9/p.png)\n"
        "2026-10-24T09:30:07Z [ERROR] ```\n# Injected heading\n"
    )
    report = report_from_analysis(
        analyze_log(log),
        command="analyze-log",
        source="<b>x</b>.log",
        circa_version="1.0.0",
        has_failure_evidence=True,
        log_evidence=log_evidence(log),
    )
    markdown = render_markdown(report)

    assert "<script>" not in markdown.replace("```text", "").split("## Evidence")[0]
    assert "\\<b\\>x\\</b\\>.log" in markdown
    evidence = markdown.split("## Evidence\n\n", 1)[1]
    assert evidence.startswith("````text\n")  # longer than the ``` inside the log
    assert "\n````\n" in evidence


def test_markdown_lists_performance_and_notes() -> None:
    log = (EXAMPLES / "demo_performance_threshold.log").read_text()
    report = report_from_analysis(
        analyze_log(log),
        command="analyze-log",
        source="perf.log",
        circa_version="1.0.0",
        has_failure_evidence=True,
        notes=["a note"],
    )
    markdown = render_markdown(report)

    assert "## Performance assessment (hypothesis)" in markdown
    assert "## Notes\n\n- a note" in markdown


def test_report_secret_redaction() -> None:
    # Assembled at runtime so secret scanners do not flag the synthetic token.
    token = "npm" + "_" + "abcdefghijklmnop1234567890"
    log = f"2026-10-24T09:30:07Z [ERROR] npm publish failed with NPM_TOKEN={token}\n"
    path_report = runner.invoke(app, ["analyze-log", "-", "--report", "json"])
    assert path_report.exit_code != 0  # "-" is not a file
    report = report_from_analysis(
        analyze_log(log), command="analyze-log", source="x", circa_version="1.0.0", has_failure_evidence=True
    )

    assert token not in report.model_dump_json()
    assert token not in render_markdown(report)
