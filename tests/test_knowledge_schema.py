"""Knowledge file schema versions, migration, and write protection."""

import json
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from circa.cli import app
from circa.knowledge import load_incidents
from circa.knowledge_store import (
    KNOWLEDGE_SCHEMA_VERSION,
    LEGACY_SCHEMA_VERSION,
    KnowledgeError,
    _write_lock,
    add_incident,
    load_knowledge,
    migrate_knowledge,
    save_knowledge,
    serialize_incidents,
)

runner = CliRunner()
TEAM = Path("team/incidents.json")


def _draft(identifier: str = "team-disk-001") -> dict:
    return {
        "id": identifier,
        "title": "Scratch volume full on build workers",
        "category": "hardware",
        "summary": "The worker scratch volume filled up during linking.",
        "recommendation": "Prune stale build directories.",
        "synthetic": True,
        "evidence": ["[ERROR] linker output could not be written: no space left on device"],
    }


def _legacy(tmp_path: Path) -> Path:
    """A 0.x knowledge file: the repository's bare-list team file."""

    path = tmp_path / "team.json"
    path.write_bytes(TEAM.read_bytes())
    assert isinstance(json.loads(path.read_text()), list)
    return path


def test_legacy_list_is_read_as_schema_zero_and_kept_on_save(tmp_path: Path) -> None:
    path = _legacy(tmp_path)
    knowledge = load_knowledge(path)
    assert knowledge.schema_version == LEGACY_SCHEMA_VERSION

    incidents, _, _ = add_incident(knowledge, _draft())
    save_knowledge(knowledge, incidents)

    # Ordinary writes never change the format, so 0.x can still read the file.
    assert isinstance(json.loads(path.read_text()), list)
    assert load_knowledge(path).schema_version == LEGACY_SCHEMA_VERSION


def test_new_file_uses_the_current_schema(tmp_path: Path) -> None:
    path = tmp_path / "new.json"
    knowledge = load_knowledge(path, must_exist=False)
    incidents, _, _ = add_incident(knowledge, _draft())
    save_knowledge(knowledge, incidents)

    document = json.loads(path.read_text())
    assert document["schema_version"] == KNOWLEDGE_SCHEMA_VERSION
    assert [record["id"] for record in document["incidents"]] == ["team-disk-001"]
    assert load_knowledge(path).incidents == incidents


@pytest.mark.parametrize(
    ("document", "message"),
    [
        ({"schema_version": 99, "incidents": []}, "supports up to"),
        ({"schema_version": "1", "incidents": []}, "positive integer"),
        ({"schema_version": True, "incidents": []}, "positive integer"),
        ({"schema_version": 0, "incidents": []}, "positive integer"),
        ({"schema_version": 1}, "'incidents' must be a JSON list"),
        ({"schema_version": 1, "incidents": {}}, "'incidents' must be a JSON list"),
        ({"schema_version": 1, "incidents": [], "extra": 1}, "unknown top-level field"),
        ({"incidents": []}, "must contain a JSON list"),
        ("text", "must contain a JSON list"),
    ],
)
def test_invalid_or_newer_documents_are_refused_unchanged(tmp_path: Path, document: object, message: str) -> None:
    path = tmp_path / "team.json"
    path.write_text(json.dumps(document))
    before = path.read_bytes()

    with pytest.raises(KnowledgeError, match=message):
        load_knowledge(path)
    assert path.read_bytes() == before


def test_newer_schema_is_refused_by_every_reader(tmp_path: Path) -> None:
    path = tmp_path / "team.json"
    path.write_text(json.dumps({"schema_version": KNOWLEDGE_SCHEMA_VERSION + 1, "incidents": []}))

    for arguments in (
        ["knowledge", "validate", str(path)],
        ["knowledge", "list", "--knowledge", str(path)],
        ["analyze-log", "examples/demo_disk_full.log", "--knowledge", str(path)],
    ):
        result = runner.invoke(app, arguments)
        assert result.exit_code == 1, arguments
        assert "upgrade CIRCA" in result.output


def test_migration_keeps_every_incident_and_a_byte_exact_backup(tmp_path: Path) -> None:
    path = _legacy(tmp_path)
    original = path.read_bytes()
    knowledge = load_knowledge(path)

    backup = migrate_knowledge(knowledge, now=datetime(2026, 12, 13, 9, 30, tzinfo=UTC))

    assert backup.name == "team.json.schema0-20261213T093000Z.bak"
    assert backup.read_bytes() == original
    migrated = load_knowledge(path)
    assert migrated.schema_version == KNOWLEDGE_SCHEMA_VERSION
    assert sorted(migrated.incidents, key=lambda item: item.id) == sorted(knowledge.incidents, key=lambda item: item.id)
    # The backup is itself a valid legacy file.
    assert load_knowledge(backup).incidents == knowledge.incidents


def test_migration_round_trip_is_stable(tmp_path: Path) -> None:
    path = _legacy(tmp_path)
    migrate_knowledge(load_knowledge(path))
    migrated = load_knowledge(path)

    assert serialize_incidents(migrated.incidents) == path.read_text(encoding="utf-8")
    assert serialize_incidents(migrated.incidents, LEGACY_SCHEMA_VERSION) == TEAM.read_text(encoding="utf-8")


def test_migration_refuses_current_missing_changed_and_existing_backup(tmp_path: Path) -> None:
    path = _legacy(tmp_path)
    knowledge = load_knowledge(path)
    now = datetime(2026, 12, 13, tzinfo=UTC)

    path.write_bytes(path.read_bytes() + b"\n")
    with pytest.raises(KnowledgeError, match="changed since it was read"):
        migrate_knowledge(knowledge, now=now)

    knowledge = load_knowledge(path)
    backup = path.with_name("team.json.schema0-20261213T000000Z.bak")
    backup.write_text("earlier backup")
    with pytest.raises(KnowledgeError, match="already exists"):
        migrate_knowledge(knowledge, now=now)
    assert backup.read_text() == "earlier backup"
    assert load_knowledge(path).schema_version == LEGACY_SCHEMA_VERSION

    migrate_knowledge(knowledge)
    with pytest.raises(KnowledgeError, match="nothing to migrate"):
        migrate_knowledge(load_knowledge(path))
    with pytest.raises(KnowledgeError, match="not found"):
        migrate_knowledge(load_knowledge(tmp_path / "absent.json", must_exist=False))


def test_migrate_command_confirms_backs_up_and_is_idempotent(tmp_path: Path) -> None:
    path = _legacy(tmp_path)
    original = path.read_bytes()

    declined = runner.invoke(app, ["knowledge", "migrate", "--knowledge", str(path)], input="n\n")
    assert declined.exit_code == 1 and path.read_bytes() == original
    assert not list(tmp_path.glob("*.bak"))

    accepted = runner.invoke(app, ["knowledge", "migrate", "--knowledge", str(path)], input="y\n")
    assert accepted.exit_code == 0, accepted.output
    [backup] = tmp_path.glob("*.bak")
    assert backup.read_bytes() == original
    assert f"knowledge schema version {KNOWLEDGE_SCHEMA_VERSION}" in accepted.stdout

    again = runner.invoke(app, ["knowledge", "migrate", "--knowledge", str(path), "--yes"])
    assert again.exit_code == 0 and "nothing to migrate" in again.stdout
    assert len(list(tmp_path.glob("*.bak"))) == 1


def test_validate_reports_schema_and_suggests_migration(tmp_path: Path) -> None:
    path = _legacy(tmp_path)

    legacy = runner.invoke(app, ["knowledge", "validate", str(path)])
    assert "schema version 0" in legacy.stdout and "circa knowledge migrate" in legacy.stderr

    runner.invoke(app, ["knowledge", "migrate", "--knowledge", str(path), "--yes"])
    current = runner.invoke(app, ["knowledge", "validate", str(path)])
    assert f"schema version {KNOWLEDGE_SCHEMA_VERSION}" in current.stdout and "migrate" not in current.stderr


def test_packaged_loader_reads_both_formats(tmp_path: Path) -> None:
    legacy = _legacy(tmp_path)
    versioned = tmp_path / "versioned.json"
    versioned.write_text(serialize_incidents(load_knowledge(legacy).incidents))

    assert load_incidents(versioned) == load_incidents(legacy)


def test_saves_in_one_directory_are_serialized(tmp_path: Path) -> None:
    """A second writer waits for the directory lock instead of racing the first."""

    events: list[str] = []

    def second_writer() -> None:
        with _write_lock(tmp_path):
            events.append("second")

    with _write_lock(tmp_path):
        thread = threading.Thread(target=second_writer)
        thread.start()
        time.sleep(0.2)
        events.append("first done")
    thread.join(timeout=5)

    assert events == ["first done", "second"]


def test_save_keeps_the_existing_file_permissions(tmp_path: Path) -> None:
    path = _legacy(tmp_path)
    path.chmod(0o644)
    knowledge = load_knowledge(path)
    incidents, _, _ = add_incident(knowledge, _draft())
    save_knowledge(knowledge, incidents)

    assert path.stat().st_mode & 0o777 == 0o644


def test_unreadable_or_directory_knowledge_path_is_a_clear_error(tmp_path: Path) -> None:
    with pytest.raises(KnowledgeError, match="not a regular file"):
        load_knowledge(tmp_path)
