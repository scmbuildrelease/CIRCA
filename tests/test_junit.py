"""JUnit XML parsing: extraction, untrusted-input safety, and the analyze-junit command."""

import json
import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

from circa.cli import app
from circa.inputs import InputError
from circa.junit import (
    MAX_REPORTED_FAILURES,
    MAX_TRACE_LINES,
    JUnitError,
    junit_failure_log,
    looks_like_junit,
    parse_junit,
    read_junit,
)

runner = CliRunner()
FIXTURES = Path(__file__).parent / "fixtures" / "junit"
PYTEST = FIXTURES / "pytest_failure.xml"
JAVA = FIXTURES / "java_failure.xml"
PASSED = FIXTURES / "all_passed.xml"


def test_pytest_report_failures_errors_and_locations() -> None:
    report = read_junit(PYTEST)

    assert (report.tests, report.failures, report.errors, report.skipped) == (4, 1, 1, 1)
    assert report.passed_test_ids == ["tests.test_parser::test_parses_header"]
    failure, error = report.failed
    assert failure.test_id == "tests.test_parser::test_parses_footer"
    assert (failure.kind, failure.type, failure.file, failure.line) == (
        "failure",
        "AssertionError",
        "tests/test_parser.py",
        27,
    )
    assert failure.message == "AssertionError: assert 'v2' == 'v1'"
    assert "E       AssertionError: assert 'v2' == 'v1'" in failure.trace
    assert failure.suite == "pytest"
    # Without file/line attributes, the first location in the trace is used.
    assert (error.kind, error.file, error.line) == ("error", "tests/test_client.py", 14)


def test_java_frame_location_and_rendered_log() -> None:
    report = read_junit(JAVA)
    [failure] = report.failed

    assert (failure.file, failure.line) == ("DiskCache.java", 88)
    log = junit_failure_log(report)
    assert log.splitlines()[0] == (
        "FAILED com.example.CacheTest::loadsFromDisk (DiskCache.java:88) - "
        "java.io.IOException: java.io.IOException: No space left on device"
    )


def test_all_passed_report_has_no_failures() -> None:
    report = read_junit(PASSED)

    assert report.failed == [] and report.tests == 3 and len(report.passed_test_ids) == 3
    assert junit_failure_log(report) == ""


@pytest.mark.parametrize(
    "xml",
    [
        # Billion laughs: nested internal entities.
        (
            b'<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;&lol;&lol;">]>'
            b"<testsuite><testcase name='x'><failure>&lol2;</failure></testcase></testsuite>"
        ),
        # External entity (XXE).
        (
            b'<?xml version="1.0"?><!DOCTYPE t [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
            b"<testsuite><testcase name='x'><failure>&xxe;</failure></testcase></testsuite>"
        ),
        # External DTD.
        b'<!DOCTYPE testsuite SYSTEM "http://127.0.0.1:9/evil.dtd"><testsuite/>',
        # Parameter entity.
        b'<!DOCTYPE t [<!ENTITY % p SYSTEM "file:///etc/passwd"> %p;]><testsuite/>',
    ],
    ids=["billion-laughs", "xxe", "external-dtd", "parameter-entity"],
)
def test_dtds_and_entities_are_refused(xml: bytes) -> None:
    with pytest.raises(JUnitError, match="DOCTYPE"):
        parse_junit(xml)


@pytest.mark.parametrize(
    ("xml", "message"),
    [
        (b"", "malformed"),
        (b"<testsuite><testcase name='x'>", "malformed"),
        (b"<html><body/></html>", "not a JUnit XML report"),
        (b"<testsuite>&undefined;</testsuite>", "malformed"),
        (b"\x00\x01\x02", "malformed"),
    ],
    ids=["empty", "truncated", "not-junit", "undefined-entity", "binary"],
)
def test_malformed_input_is_a_clean_error(xml: bytes, message: str) -> None:
    with pytest.raises(JUnitError, match=message):
        parse_junit(xml)


def test_huge_report_is_refused_without_reading(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("circa.junit.MAX_JUNIT_BYTES", 100)
    path = tmp_path / "big.xml"
    path.write_bytes(b"<testsuite>" + b" " * 200 + b"</testsuite>")

    with pytest.raises(InputError, match="not read"):
        read_junit(path)


def test_failures_and_traces_are_bounded() -> None:
    trace = "\n".join(f"frame {index}" for index in range(MAX_TRACE_LINES + 50))
    cases = "".join(
        f"<testcase classname='c' name='t{index}'><failure message='m'>{trace}</failure></testcase>"
        for index in range(MAX_REPORTED_FAILURES + 5)
    )
    report = parse_junit(f"<testsuite>{cases}</testsuite>".encode())

    assert report.failures == MAX_REPORTED_FAILURES + 5
    assert len(report.failed) == MAX_REPORTED_FAILURES and report.truncated
    assert len(report.failed[0].trace) == MAX_TRACE_LINES


def test_credentials_in_reports_are_redacted() -> None:
    # Assembled at runtime so secret scanners do not flag the synthetic values.
    npm_token = "npm" + "_" + "abcdefghijklmnop1234"
    bearer = "abcdef" + "1234567890xyz"
    xml = (
        f"<testsuite><testcase name='publish'><failure message='npm publish failed NPM_TOKEN={npm_token}'>"
        f"Authorization: Bearer {bearer}</failure></testcase></testsuite>"
    ).encode()
    report = parse_junit(xml)

    dumped = report.model_dump_json()
    assert npm_token not in dumped and bearer not in dumped
    assert "[REDACTED]" in dumped


def test_looks_like_junit() -> None:
    assert looks_like_junit(PYTEST.read_text())
    assert looks_like_junit("﻿  <testsuite name='x'/>")
    assert not looks_like_junit("ERROR: <testsuite> missing from build output")


def test_analyze_junit_text_output() -> None:
    result = runner.invoke(app, ["analyze-junit", str(JAVA)])

    assert result.exit_code == 0, result.output
    assert "Tests: 2 total, 1 failed, 0 errors, 0 skipped" in result.stdout
    assert "- failure: com.example.CacheTest::loadsFromDisk (DiskCache.java:88)" in result.stdout
    assert "Category: hardware" in result.stdout


def test_analyze_junit_structured_report() -> None:
    result = runner.invoke(app, ["analyze-junit", str(PYTEST), "--json"])

    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["schema_version"] == 1 and report["command"] == "analyze-junit"
    assert report["source"] == "pytest_failure.xml"
    assert report["status"] == "deterministic_only"
    assert [test["test_id"] for test in report["tests"]["failed_tests"]] == [
        "tests.test_parser::test_parses_footer",
        "tests.test_client::test_fetch",
    ]
    assert report["classification"]["source"] == "deterministic"
    assert "ai_hypothesis" not in report

    markdown = runner.invoke(app, ["analyze-junit", str(PYTEST), "--report", "markdown"])
    assert markdown.exit_code == 0 and "## Failed tests" in markdown.stdout


def test_analyze_junit_all_passed_and_errors(tmp_path: Path) -> None:
    passed = runner.invoke(app, ["analyze-junit", str(PASSED), "--json"])
    assert passed.exit_code == 0
    assert json.loads(passed.stdout)["status"] == "no_failure_evidence"

    hostile = tmp_path / "hostile.xml"
    hostile.write_bytes(b'<!DOCTYPE t [<!ENTITY x SYSTEM "file:///etc/passwd">]><testsuite>&x;</testsuite>')
    for path, message in (
        (hostile, "DOCTYPE"),
        (tmp_path / "absent.xml", "file not found"),
        (tmp_path, "not a regular file"),
    ):
        result = runner.invoke(app, ["analyze-junit", str(path)])
        assert result.exit_code == 1 and message in result.output, result.output
        assert result.exception is None or isinstance(result.exception, SystemExit)


def test_json_and_report_are_exclusive() -> None:
    result = runner.invoke(app, ["analyze-junit", str(PYTEST), "--json", "--report", "json"])

    # Typer may print the error in a colored, wrapped box (as on GitHub Actions); compare plain words.
    plain = " ".join(re.sub(r"[│╭╮╰╯─]", " ", re.sub(r"\x1b\[[0-9;]*m", "", result.output)).split())
    assert result.exit_code == 2 and "either --json or --report" in plain
    assert result.stdout.find("{") == -1  # no report was printed
