"""Cross-run comparison: differences are correlations, never root causes."""

import json
from pathlib import Path

from typer.testing import CliRunner

from circa.cli import app
from circa.compare import CORRELATION_NOTE, compare_runs, observed_versions

runner = CliRunner()
FIXTURES = Path(__file__).parent / "fixtures"
FAILED = FIXTURES / "compare" / "failed.log"
PASSING = FIXTURES / "compare" / "passing.log"
JUNIT_FAILED = FIXTURES / "junit" / "pytest_failure.xml"
JUNIT_PASSED = FIXTURES / "junit" / "all_passed.xml"


def _compare(failed: Path, passing: Path):
    return compare_runs(failed.read_text(), passing.read_text(), failed_source=failed.name, passing_source=passing.name)


def test_version_and_failure_differences_between_logs() -> None:
    comparison = _compare(FAILED, PASSING)

    changed = {(item.kind, item.name): (item.failed_run, item.passing_run) for item in comparison.version_differences}
    assert changed == {
        ("dependency", "numpy"): ("2.1.0", "2.0.2"),
        ("runner", "runner version"): ("2.321.0", "2.320.0"),
        ("runner", "runner image version"): ("20241201.1.0", "20241120.2.0"),
    }
    # Unchanged versions (python, requests) are not reported.
    assert ("tool", "python") not in changed and ("dependency", "requests") not in changed
    assert any("test_mean_dtype" in line for line in comparison.new_failure_lines)
    assert "dependency numpy changed from 2.0.2 (passing run) to 2.1.0 (failed run)" in comparison.correlations
    assert comparison.notes[-1] == CORRELATION_NOTE
    # Correlations never claim a cause.
    assert not any("root cause" in statement or "caused" in statement for statement in comparison.correlations)


def test_identical_runs_have_no_differences() -> None:
    comparison = _compare(FAILED, FAILED)

    assert comparison.version_differences == [] and comparison.new_failure_lines == []
    assert comparison.correlations == []


def test_volatile_timestamps_do_not_count_as_new_failures() -> None:
    passing = "2026-12-01T08:00:00Z ERROR: flaky cache warning at 0x7f3a\n"
    failed = "2026-12-02T09:30:00Z ERROR: flaky cache warning at 0x7f9b\nERROR: build failed\n"

    comparison = compare_runs(failed, passing, failed_source="f", passing_source="p")

    assert comparison.new_failure_lines == ["ERROR: build failed"]
    assert "The passing run also prints failure lines; it may not be a clean baseline." in comparison.notes


def test_junit_reports_compare_test_results() -> None:
    comparison = _compare(JUNIT_FAILED, JUNIT_PASSED)

    states = {item.test_id: item.in_passing_run for item in comparison.failing_tests}
    assert states == {"tests.test_parser::test_parses_footer": "passed", "tests.test_client::test_fetch": "passed"}
    assert any(statement.startswith("2 test(s) passed in the passing run") for statement in comparison.correlations)


def test_junit_against_a_log_states_the_limitation() -> None:
    comparison = _compare(JUNIT_FAILED, PASSING)

    assert {item.in_passing_run for item in comparison.failing_tests} == {"unknown"}
    assert any("test results are compared only when both are" in note for note in comparison.notes)


def test_observed_versions_patterns() -> None:
    log = (
        "Collecting torch==2.5.1\n"
        "added lodash@4.17.21\n"
        "+ @types/node@20.11.5\n"
        "node v20.11.1\n"
        "go version go1.22.4 linux/amd64\n"
        "user@example.com sent mail\n"
    )
    versions = observed_versions(log)

    assert versions[("dependency", "torch")] == "2.5.1"
    assert versions[("dependency", "lodash")] == "4.17.21"
    assert versions[("dependency", "@types/node")] == "20.11.5"
    assert versions[("tool", "node")] == "20.11.1"
    assert versions[("tool", "go")] == "1.22.4"
    assert not any(name == "user" for _, name in versions)


def test_credentials_are_redacted_from_both_runs() -> None:
    # Assembled at runtime so secret scanners do not flag the synthetic token.
    token = "ghp" + "_" + "abcdefghijklmnopqrstuvwxyz0123456789"
    failed = f"ERROR: upload failed with token={token}\n"
    comparison = compare_runs(failed, "ok\n", failed_source="f", passing_source="p")

    assert token not in comparison.model_dump_json()


def test_compare_command_text_and_json() -> None:
    text = runner.invoke(app, ["compare", str(FAILED), str(PASSING)])
    as_json = runner.invoke(app, ["compare", str(FAILED), str(PASSING), "--json"])

    assert text.exit_code == 0, text.output
    assert "Correlations (observed differences, not confirmed causes):" in text.stdout
    assert "- dependency numpy: 2.1.0 vs. 2.0.2" in text.stdout
    assert CORRELATION_NOTE in text.stderr
    document = json.loads(as_json.stdout)
    assert document["schema_version"] == 1 and document["failed_source"] == "failed.log"


def test_compare_command_errors(tmp_path: Path) -> None:
    missing = runner.invoke(app, ["compare", str(tmp_path / "absent.log"), str(PASSING)])
    hostile = tmp_path / "hostile.xml"
    hostile.write_text('<!DOCTYPE t [<!ENTITY x "y">]><testsuite>&x;</testsuite>')
    refused = runner.invoke(app, ["compare", str(hostile), str(PASSING)])

    assert missing.exit_code == 1 and "file not found" in missing.output
    assert refused.exit_code == 1 and "DOCTYPE" in refused.output
