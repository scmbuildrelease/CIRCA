"""Human-reviewed lifecycle for a team's local historical-incident knowledge file.

The packaged synthetic incidents are read-only. Team knowledge lives in a
separate, explicitly supplied JSON file. Nothing in ordinary analysis writes it;
only the ``circa knowledge`` commands do, after explicit confirmation.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from .fingerprint import dedup_fingerprint
from .knowledge import find_similar_incident_matches, load_incidents
from .models import CIFailure, HistoricalIncident, IncidentFix, KeywordIncidentMatch
from .resources import data_path

# Version of the team knowledge file format. Version 1 is an object
# {"schema_version": 1, "incidents": [...]}; a bare JSON list is the legacy format
# (schema version 0) written by CIRCA 0.x, still read and written unchanged.
KNOWLEDGE_SCHEMA_VERSION = 1
LEGACY_SCHEMA_VERSION = 0
_SCHEMA_KEYS = frozenset({"schema_version", "incidents"})

# Keyword-overlap score (see knowledge._score) at or above which an incident is
# reported as a near duplicate. Several shared distinctive terms are required.
NEAR_DUPLICATE_MIN_SCORE = 4.0
# Fields a draft may not set: they are computed or changed only by lifecycle commands.
MANAGED_FIELDS = frozenset({"status", "fingerprints", "superseded_by", "reviewed_by", "created", "updated"})


class KnowledgeError(ValueError):
    """An invalid knowledge file, draft, or lifecycle transition."""


class DuplicateIncidentError(KnowledgeError):
    """A draft duplicates, or nearly duplicates, an existing team incident."""


@dataclass(frozen=True)
class KnowledgeFile:
    """Validated team incidents plus the digest of the bytes they were read from."""

    path: Path
    incidents: list[HistoricalIncident]
    digest: str | None  # ``None`` when the file does not exist yet.
    # The format the file was read in, kept when it is written; a new file uses the current one.
    schema_version: int = KNOWLEDGE_SCHEMA_VERSION


def _today() -> date:
    """Lifecycle dates are recorded in UTC so they do not depend on the reviewer's timezone."""

    return datetime.now(UTC).date()


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _packaged_ids() -> set[str]:
    return {incident.id for incident in load_incidents(data_path("incidents.json"))}


def validation_message(error: ValidationError) -> str:
    """Describe validation errors by field and message, without echoing input values."""

    return "; ".join(f"{'.'.join(map(str, item['loc'])) or 'record'}: {item['msg']}" for item in error.errors())


def check_incidents(incidents: Iterable[HistoricalIncident]) -> None:
    """Raise ``KnowledgeError`` for cross-record problems in one team file."""

    records = list(incidents)
    errors: list[str] = []
    ids = [incident.id for incident in records]
    packaged = _packaged_ids()
    errors += [f"duplicate incident ID '{item}'" for item in sorted({i for i in ids if ids.count(i) > 1})]
    errors += [f"incident ID '{item}' collides with a packaged incident" for item in sorted(set(ids) & packaged)]
    owners: dict[str, str] = {}
    for incident in records:
        for fingerprint in incident.fingerprints:
            if fingerprint in owners and owners[fingerprint] != incident.id:
                errors.append(f"incidents '{owners[fingerprint]}' and '{incident.id}' share a dedup fingerprint")
            owners.setdefault(fingerprint, incident.id)
        if incident.superseded_by is not None and incident.superseded_by not in ids:
            errors.append(f"incident '{incident.id}' is superseded by unknown incident '{incident.superseded_by}'")
    if errors:
        raise KnowledgeError("; ".join(errors))


def knowledge_records(document: object, source: str | Path) -> tuple[int, list[object]]:
    """Return the schema version and incident records of a parsed knowledge document.

    A bare list is the legacy format (version 0). A newer version than this CIRCA knows is
    refused rather than guessed at, so an older CIRCA can never drop fields it does not know.
    """

    if isinstance(document, list):
        return LEGACY_SCHEMA_VERSION, document
    if not isinstance(document, dict) or "schema_version" not in document:
        raise KnowledgeError(
            f"{source} must contain a JSON list of incidents or an object with 'schema_version' and 'incidents'"
        )
    version = document["schema_version"]
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise KnowledgeError(f"{source}: 'schema_version' must be a positive integer")
    if version > KNOWLEDGE_SCHEMA_VERSION:
        raise KnowledgeError(
            f"{source} uses knowledge schema version {version}, but this CIRCA supports up to "
            f"{KNOWLEDGE_SCHEMA_VERSION}; upgrade CIRCA to read it (the file was not changed)"
        )
    unknown = sorted(set(document) - _SCHEMA_KEYS)
    if unknown:
        raise KnowledgeError(f"{source}: unknown top-level field(s): {', '.join(unknown)}")
    records = document.get("incidents")
    if not isinstance(records, list):
        raise KnowledgeError(f"{source}: 'incidents' must be a JSON list")
    return version, records


def load_knowledge(path: str | Path, *, must_exist: bool = True) -> KnowledgeFile:
    """Load and fully validate a team knowledge file in the current or the legacy format."""

    source = Path(path)
    if not source.exists():
        if must_exist:
            raise KnowledgeError(
                f"knowledge file not found: {source} (looked for {source.resolve()}); "
                f"create it with 'circa init --knowledge {source}' or pass the correct --knowledge PATH"
            )
        return KnowledgeFile(source, [], None)
    if not source.is_file():
        raise KnowledgeError(f"{source} is not a regular file")
    try:
        data = source.read_bytes()
    except OSError as error:
        raise KnowledgeError(f"could not read {source}: {error.strerror or error}") from error
    try:
        document = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise KnowledgeError(f"{source} is not valid UTF-8 JSON: {error}") from error
    version, records = knowledge_records(document, source)
    incidents: list[HistoricalIncident] = []
    for index, record in enumerate(records):
        # The model defaults status to "verified" for packaged data; team records
        # must state it so an omitted field can never skip review.
        if not isinstance(record, dict) or "status" not in record:
            raise KnowledgeError(f"{source} record {index}: every team incident must set an explicit 'status'")
        try:
            incidents.append(HistoricalIncident.model_validate(record))
        except ValidationError as error:
            raise KnowledgeError(f"{source} record {index}: {validation_message(error)}") from error
    check_incidents(incidents)
    return KnowledgeFile(source, incidents, _digest(data), version)


def load_analysis_incidents(knowledge_path: str | Path | None = None) -> list[HistoricalIncident]:
    """Return packaged incidents plus, if supplied, the team file's verified incidents."""

    team = load_knowledge(knowledge_path).incidents if knowledge_path is not None else []
    return analysis_incidents(team)


def analysis_incidents(team_incidents: Iterable[HistoricalIncident]) -> list[HistoricalIncident]:
    """Return packaged incidents plus the verified subset of already loaded team incidents."""

    return load_incidents(data_path("incidents.json")) + [item for item in team_incidents if item.status == "verified"]


def find_near_duplicates(probe: CIFailure, incidents: Iterable[HistoricalIncident]) -> list[KeywordIncidentMatch]:
    """Return team incidents of any status that share enough distinctive terms with ``probe``."""

    matches = find_similar_incident_matches(probe, incidents, limit=5, include_unverified=True)
    return [match for match in matches if match.score >= NEAR_DUPLICATE_MIN_SCORE]


def _incident_from_draft(draft: Mapping[str, Any], *, created: date | None, today: date) -> HistoricalIncident:
    managed = sorted(MANAGED_FIELDS & set(draft))
    if managed:
        raise KnowledgeError(f"drafts may not set managed field(s): {', '.join(managed)}")
    if not draft.get("evidence"):
        raise KnowledgeError("drafts require at least one sanitized evidence line for deduplication")
    record = {**draft, "status": "pending_review", "created": created or today, "updated": today}
    try:
        incident = HistoricalIncident.model_validate(record)
    except ValidationError as error:
        raise KnowledgeError(f"invalid draft: {validation_message(error)}") from error
    return incident.model_copy(update={"fingerprints": [dedup_fingerprint(incident.evidence)]})


def _check_duplicates(incident: HistoricalIncident, others: list[HistoricalIncident], allow_similar: bool) -> list[str]:
    """Reject exact duplicates; return near-duplicate warnings or reject them unless allowed."""

    fingerprint = incident.fingerprints[0]
    exact = [other.id for other in others if fingerprint in other.fingerprints]
    if exact:
        raise DuplicateIncidentError(f"duplicate of existing incident '{exact[0]}' (same dedup fingerprint)")
    probe = CIFailure(
        failure_text=" ".join([incident.title, incident.summary, *incident.keywords, *incident.evidence]),
        environment=incident.environment,
        category=incident.category,
    )
    # Pending and superseded knowledge is compared too, so a fix is not re-added unknowingly.
    similar = [f"{match.incident.id} (keyword score {match.score:g})" for match in find_near_duplicates(probe, others)]
    if similar and not allow_similar:
        raise DuplicateIncidentError(
            f"possible duplicate of: {', '.join(similar)}; update that incident, or pass --allow-similar if distinct"
        )
    return [f"similar to {item}" for item in similar]


def add_incident(
    knowledge: KnowledgeFile, draft: Mapping[str, Any], *, allow_similar: bool = False, today: date | None = None
) -> tuple[list[HistoricalIncident], HistoricalIncident, list[str]]:
    """Return the updated incident list with a new ``pending_review`` incident."""

    incident = _incident_from_draft(draft, created=None, today=today or _today())
    if any(other.id == incident.id for other in knowledge.incidents) or incident.id in _packaged_ids():
        raise KnowledgeError(f"incident ID '{incident.id}' already exists; use 'circa knowledge update'")
    warnings = _check_duplicates(incident, knowledge.incidents, allow_similar)
    return [*knowledge.incidents, incident], incident, warnings


def update_incident(
    knowledge: KnowledgeFile, draft: Mapping[str, Any], *, allow_similar: bool = False, today: date | None = None
) -> tuple[list[HistoricalIncident], HistoricalIncident, list[str]]:
    """Replace a ``pending_review`` incident's content; it stays pending review."""

    existing = _find(knowledge, str(draft.get("id", "")))
    if existing.status != "pending_review":
        raise KnowledgeError(
            f"incident '{existing.id}' is {existing.status}; only pending_review incidents can be updated. "
            "Add a new incident and supersede this one instead."
        )
    incident = _incident_from_draft(draft, created=existing.created, today=today or _today())
    if existing.draft_origin is not None and incident.draft_origin is not None:
        # The category source is recorded by CIRCA, never taken from the edited JSON.
        source = "reviewer" if incident.category != existing.category else existing.draft_origin.category_source
        incident = incident.model_copy(
            update={"draft_origin": incident.draft_origin.model_copy(update={"category_source": source})}
        )
    others = [other for other in knowledge.incidents if other.id != existing.id]
    warnings = _check_duplicates(incident, others, allow_similar)
    return _replace(knowledge, incident), incident, warnings


def verify_incident(
    knowledge: KnowledgeFile,
    incident_id: str,
    *,
    reviewer: str,
    validation: tuple[str, str] | None = None,
    category: str | None = None,
    today: date | None = None,
) -> tuple[list[HistoricalIncident], HistoricalIncident]:
    """Move a ``pending_review`` incident to ``verified`` if it meets the schema rules.

    ``validation`` is the reviewer's own ``(method, evidence)`` for the existing
    fix. Approval alone never marks a fix validated. ``category`` confirms or
    corrects the category; it is required when the LLM chose it.
    """

    existing = _find(knowledge, incident_id)
    if existing.status != "pending_review":
        raise KnowledgeError(f"incident '{incident_id}' is {existing.status}; only pending_review can be verified")
    if not reviewer.strip():
        raise KnowledgeError("a reviewer name is required")
    origin = existing.draft_origin
    if category is None and origin is not None and origin.category_source == "llm":
        raise KnowledgeError(
            f"the category '{existing.category}' of '{incident_id}' was suggested by the LLM; "
            "confirm or correct it with --category"
        )
    record = existing.model_dump() | {"status": "verified", "reviewed_by": reviewer, "updated": today or _today()}
    if category is not None:
        record["category"] = category
        if origin is not None:
            record["draft_origin"] = origin.model_dump() | {"category_source": "reviewer"}
    try:
        if validation is not None:
            if existing.fix is None:
                raise KnowledgeError(f"incident '{incident_id}' has no fix to validate; add one with an update")
            method, evidence = validation
            fix = existing.fix.model_dump() | {
                "validation_status": "validated",
                "validation_method": method,
                "validation_evidence": evidence,
            }
            record["fix"] = IncidentFix.model_validate(fix)
        incident = HistoricalIncident.model_validate(record)
    except ValidationError as error:
        raise KnowledgeError(f"cannot verify '{incident_id}': {validation_message(error)}") from error
    return _replace(knowledge, incident), incident


def reject_incident(
    knowledge: KnowledgeFile, incident_id: str, *, reviewer: str, today: date | None = None
) -> tuple[list[HistoricalIncident], HistoricalIncident]:
    """Archive a ``pending_review`` incident as ``rejected``; it is kept but never matched."""

    existing = _find(knowledge, incident_id)
    if existing.status != "pending_review":
        raise KnowledgeError(f"incident '{incident_id}' is {existing.status}; only pending_review can be rejected")
    if not reviewer.strip():
        raise KnowledgeError("a reviewer name is required")
    incident = existing.model_copy(update={"status": "rejected", "reviewed_by": reviewer, "updated": today or _today()})
    return _replace(knowledge, incident), incident


def supersede_incident(
    knowledge: KnowledgeFile, incident_id: str, *, by: str, today: date | None = None
) -> tuple[list[HistoricalIncident], HistoricalIncident]:
    """Mark a verified incident ``superseded`` by another verified incident."""

    existing = _find(knowledge, incident_id)
    replacement = _find(knowledge, by)
    if existing.status != "verified":
        raise KnowledgeError(f"incident '{incident_id}' is {existing.status}; only verified can be superseded")
    if replacement.status != "verified" or replacement.id == existing.id:
        raise KnowledgeError(f"replacement '{by}' must be a different, verified incident")
    incident = existing.model_copy(update={"status": "superseded", "superseded_by": by, "updated": today or _today()})
    return _replace(knowledge, incident), incident


def _find(knowledge: KnowledgeFile, incident_id: str) -> HistoricalIncident:
    match = next((incident for incident in knowledge.incidents if incident.id == incident_id), None)
    if match is None:
        raise KnowledgeError(f"incident '{incident_id}' not found in {knowledge.path}")
    return match


def _replace(knowledge: KnowledgeFile, incident: HistoricalIncident) -> list[HistoricalIncident]:
    return [incident if other.id == incident.id else other for other in knowledge.incidents]


def serialize_incidents(incidents: Iterable[HistoricalIncident], schema_version: int = KNOWLEDGE_SCHEMA_VERSION) -> str:
    """Return stable JSON: incidents sorted by ID, unset optional fields omitted.

    ``schema_version`` 0 writes the legacy bare list, so a 0.x file stays readable by 0.x.
    """

    records = [incident.model_dump(mode="json", exclude_none=True) for incident in incidents]
    ordered = sorted(records, key=lambda record: record["id"])
    document: object = (
        ordered if schema_version == LEGACY_SCHEMA_VERSION else {"schema_version": schema_version, "incidents": ordered}
    )
    return json.dumps(document, indent=2, ensure_ascii=False) + "\n"


@contextmanager
def _write_lock(directory: Path) -> Iterator[None]:
    """Hold an exclusive advisory lock on ``directory`` while a knowledge file is replaced.

    Two CIRCA processes saving files in one directory are serialized, so the
    changed-since-read check and the replace happen together. Where directory locks are
    unavailable (Windows), the changed-since-read check alone protects the file.
    """

    if sys.platform == "win32":  # pragma: no cover - exercised only on Windows
        yield
        return
    import fcntl

    descriptor = os.open(directory, os.O_RDONLY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)  # closing the descriptor releases the lock


def _write_atomically(path: Path, text: str) -> None:
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if path.exists():
            # Keep the existing file's permissions rather than mkstemp's private default.
            os.chmod(temporary, path.stat().st_mode & 0o7777)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def save_knowledge(
    knowledge: KnowledgeFile, incidents: list[HistoricalIncident], *, schema_version: int | None = None
) -> None:
    """Atomically write ``incidents``, refusing if the file changed since it was loaded.

    The file keeps the schema version it was read in unless ``schema_version`` is given;
    only ``circa knowledge migrate`` passes one.
    """

    check_incidents(incidents)
    path = knowledge.path
    version = knowledge.schema_version if schema_version is None else schema_version
    path.parent.mkdir(parents=True, exist_ok=True)
    with _write_lock(path.parent):
        current = _digest(path.read_bytes()) if path.exists() else None
        if current != knowledge.digest:
            raise KnowledgeError(f"{path} changed since it was read; reload and retry")
        _write_atomically(path, serialize_incidents(incidents, version))


def _by_id(incident: HistoricalIncident) -> str:
    return incident.id


def migrate_knowledge(knowledge: KnowledgeFile, *, now: datetime | None = None) -> Path:
    """Rewrite a legacy knowledge file in the current schema, keeping a byte-exact backup.

    The backup is written first and never overwrites an existing file. After the write the
    file is read back, and its incidents must equal the originals; otherwise the original
    bytes are restored and ``KnowledgeError`` is raised. Returns the backup path.
    """

    if knowledge.digest is None:
        raise KnowledgeError(f"knowledge file not found: {knowledge.path}")
    if knowledge.schema_version >= KNOWLEDGE_SCHEMA_VERSION:
        raise KnowledgeError(
            f"{knowledge.path} already uses knowledge schema version {knowledge.schema_version}; nothing to migrate"
        )
    path = knowledge.path
    original = path.read_bytes()
    if _digest(original) != knowledge.digest:
        raise KnowledgeError(f"{path} changed since it was read; reload and retry")
    stamp = (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%SZ")
    backup = path.with_name(f"{path.name}.schema{knowledge.schema_version}-{stamp}.bak")
    try:
        with backup.open("xb") as handle:  # "x" never overwrites an earlier backup
            handle.write(original)
            handle.flush()
            os.fsync(handle.fileno())
    except FileExistsError as error:
        raise KnowledgeError(f"backup {backup} already exists; retry in a moment") from error
    except OSError as error:
        raise KnowledgeError(f"could not write backup {backup}: {error.strerror or error}") from error
    save_knowledge(knowledge, knowledge.incidents, schema_version=KNOWLEDGE_SCHEMA_VERSION)
    migrated = load_knowledge(path)
    before = [incident.model_dump(mode="json") for incident in sorted(knowledge.incidents, key=_by_id)]
    after = [incident.model_dump(mode="json") for incident in sorted(migrated.incidents, key=_by_id)]
    if migrated.schema_version != KNOWLEDGE_SCHEMA_VERSION or before != after:  # pragma: no cover - defensive
        _write_atomically(path, original.decode("utf-8"))
        raise KnowledgeError(f"migration check failed; {path} was restored from {backup}")
    return backup
