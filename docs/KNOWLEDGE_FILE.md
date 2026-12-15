# Team Knowledge File

The packaged incidents and the retrieval evaluation dataset are synthetic and
read-only. A team records real, human-reviewed incidents in its own JSON file
(created by `circa init`, for example kept in a repository so every change is
reviewed in a pull request) and passes it explicitly with `--knowledge`.

```bash
circa analyze-log examples/demo_disk_full.log --knowledge team/incidents.json
```

Only `verified` incidents from the file are matched, alongside the packaged
ones. `analyze`, `analyze-log`, `analyze-junit`, and `compare` never write the
file; `investigate-log` only adds `pending_review` drafts to it; only
`circa knowledge` commands change it, after showing the change and asking for
confirmation.

## 1. Tutorial

Copy and paste from a clone's root; `demo-team.json` is a throwaway file. Steps
3–6 need a local Ollama model; without one, step 3 prints the deterministic
analysis, creates no draft, and there is nothing to review.

```bash
# 1–2. Known failure: a verified incident with a validated fix answers it, with no LLM call.
circa knowledge add examples/incident_draft.json --knowledge demo-team.json --yes
circa knowledge verify team-hardware-scratch-disk-001 --reviewer "Your Name" --knowledge demo-team.json --yes
circa investigate-log examples/demo_disk_full.log --knowledge demo-team.json

# 3–4. Unknown failure: one local LLM call; the diagnosis is saved as a pending_review draft.
circa investigate-log examples/demo_unknown_failure.log --knowledge demo-team.json --synthetic

# 5. Review: list, inspect, optionally edit, then approve (or reject).
circa knowledge list --pending --knowledge demo-team.json
circa knowledge show draft-06a3cf72d814 --knowledge demo-team.json
circa knowledge show draft-06a3cf72d814 --knowledge demo-team.json --json > draft.json
# ...edit draft.json, then:
circa knowledge update draft.json --knowledge demo-team.json --yes
circa knowledge verify draft-06a3cf72d814 --reviewer "Your Name" --knowledge demo-team.json --yes \
  --category infrastructure \
  --validation-method repeated_runs_passed \
  --validation-evidence "Synthetic example: 3 consecutive packaging runs passed after renewal"
# or: circa knowledge reject draft-06a3cf72d814 --reviewer "Your Name" --knowledge demo-team.json

# 6. The approved knowledge now answers the same failure, with no LLM call.
circa investigate-log examples/demo_unknown_failure.log --knowledge demo-team.json
```

The draft ID is derived from the failure's dedup fingerprint, so the same log
always gives the same ID. Drop `--synthetic` for real failures.

**Approving is not validating.** `circa knowledge verify` accepts the record as
reviewed knowledge. The fix becomes `validated` only when you supply
`--validation-method` and `--validation-evidence` describing validation you
actually did. A real (non-synthetic) incident cannot be approved without them.
A historical fix was validated for the recorded incident, not for your
environment; confirm it applies.

**Category review.** `draft_origin.category_source` records where a draft's
category came from: `deterministic`, `historical`, `llm` (the analyzer found
none), or `reviewer`. A draft whose category came from the LLM cannot be
approved until the reviewer confirms or corrects it with `--category`. CIRCA
sets this field itself and ignores edits to it.

## 2. Lifecycle

```text
pending_review ──(circa knowledge verify)──► verified ──(circa knowledge supersede)──► superseded
       └──────(circa knowledge reject)──► rejected
```

```bash
circa knowledge add examples/incident_draft.json --knowledge team/incidents.json
circa knowledge update revised_draft.json --knowledge team/incidents.json
circa knowledge verify INCIDENT-ID --reviewer "Reviewer Name" --knowledge team/incidents.json
circa knowledge supersede OLD-ID --by NEW-ID --knowledge team/incidents.json
circa knowledge reject INCIDENT-ID --reviewer "Reviewer Name" --knowledge team/incidents.json
circa knowledge show INCIDENT-ID --knowledge team/incidents.json [--json]
circa knowledge list --knowledge team/incidents.json [--pending]
circa knowledge validate team/incidents.json
circa knowledge migrate --knowledge team/incidents.json
```

- A draft is a human-written incident object; see the synthetic
  `examples/incident_draft.json`. `add` always stores it as `pending_review`
  and computes its deduplication fingerprint. Drafts may not set `status`,
  `fingerprints`, `reviewed_by`, `superseded_by`, `created`, or `updated`.
- Only `pending_review` incidents can be updated, approved, or rejected. A
  verified incident is replaced by adding a new incident and superseding the
  old one. Rejected drafts are kept for the record but never matched.
- Every write shows the record and asks for confirmation (or takes `--yes`),
  then writes atomically (temporary file, `fsync`, rename), keeping the file's
  permissions.
- **Concurrent writers.** A write refuses if the file changed since it was read
  (`changed since it was read; reload and retry`). On Linux and macOS, writers
  in the same directory also take an exclusive lock on that directory, so the
  check and the rename happen together. On Windows the change check alone
  protects the file.
- Commands exit with status 1 on any validation error or declined write.

## 3. Schema rules

- `synthetic` records provenance; `status` records the lifecycle. Team records
  must state `status` explicitly.
- A real incident can be `verified` only with a `root_cause`, a `reviewed_by`
  reviewer, and a `fix` whose `validation_status` is `validated` with a
  `validation_method` and `validation_evidence`. Allowed methods are
  `reproduced_then_fixed`, `regression_test_added`, `repeated_runs_passed`
  (the evidence must state at least 3 runs), and `manual_verification`. A
  single successful retry is not a validation method.
- LLM output never validates a fix. `investigate-log` drafts store the LLM's
  hypothesis as `root_cause` and an `unvalidated` fix, marked by
  `draft_origin.ai_generated` and `draft_origin.llm_model`.
- `evidence` holds at most 10 single-line excerpts of at most 300 characters,
  never raw logs. Text containing a recognized credential is rejected rather
  than redacted.
- `superseded_by` must be set exactly when `status` is `superseded` and must
  name an incident in the same file. IDs may not repeat or collide with
  packaged incident IDs.

### Duplicate detection

- **Exact duplicates** share a deduplication fingerprint and are rejected. The
  fingerprint is a SHA-256 of the incident's `evidence` lines after lowercasing,
  collapsing whitespace, sorting, removing duplicates, and replacing volatile
  values (timestamps, UUIDs, hex addresses and hashes, temporary paths,
  durations, numeric runner suffixes, build/run/job/PID numbers). Exit codes,
  HTTP status codes, ports, versions, and module names are kept.
- **Near duplicates** are found with keyword scoring against every incident in
  the team file, including pending and superseded ones. A score of 4 or more is
  reported, and the write requires `--allow-similar`.

Files written by CIRCA are stable, sorted JSON but are not Prettier-formatted;
run Prettier on the file, or exclude it, if the repository checks formatting.
Lifecycle dates are recorded in UTC.

## 4. File format and schema versions

| Schema version | Written by          | Layout                                        |
| -------------- | ------------------- | --------------------------------------------- |
| 0 (legacy)     | CIRCA 0.1.0 – 0.3.0 | a JSON list of incidents                      |
| 1 (current)    | CIRCA 1.0.0         | `{"schema_version": 1, "incidents": [ ... ]}` |

```json
{
  "schema_version": 1,
  "incidents": []
}
```

- CIRCA 1.0 **reads both versions**. Ordinary writes (`add`, `update`, `verify`,
  `reject`, `supersede`, and drafts from `investigate-log`) **keep the version
  the file already has**, so a legacy file stays readable by CIRCA 0.x until you
  choose to migrate it.
- New files (`circa init`, or the first draft saved to a missing file) use the
  current version.
- A file with a **newer** schema version than this CIRCA supports is refused
  with `upgrade CIRCA to read it (the file was not changed)`. CIRCA never
  guesses at, or drops, fields it does not know. Unknown top-level fields and a
  non-integer `schema_version` are errors too.
- `circa knowledge validate` and `circa doctor` show the schema version and
  suggest migrating a legacy file.

### Migrating

```bash
circa knowledge validate team/incidents.json          # "schema version 0" plus a migrate hint
circa knowledge migrate --knowledge team/incidents.json
```

`migrate` shows what it will do and asks for confirmation (or takes `--yes`).
Then it:

1. writes a byte-exact backup next to the file,
   `incidents.json.schema0-YYYYMMDDTHHMMSSZ.bak`, never overwriting an existing
   backup;
2. writes the file in the current schema through the normal atomic,
   change-checked write;
3. reads the file back and checks that every incident is unchanged; if not, it
   restores the original bytes and fails.

Migration changes only the outer layout; no incident field is renamed or
removed. Running it again on a current file does nothing. After migrating,
CIRCA 0.x can no longer read the file; restore the backup to go back. Commit the
migrated file in its own pull request, and delete the backup once it is
reviewed.

## 5. Compatibility guarantees (1.x)

Within CIRCA 1.x:

- **Knowledge files.** Every 1.x release reads schema versions 0 and 1. A new
  schema version is introduced only with an explicit `circa knowledge migrate`
  path from the previous one, and ordinary commands never migrate a file
  silently. Incident fields may be added; existing fields keep their meaning.
- **CLI.** Existing commands, arguments, and options keep working, and exit
  status 1 continues to mean an error. Human-readable text output may be
  reworded; scripts should use `--json` or `--report json`.
- **JSON output.** `--json` output keeps its 0.x shape; fields may be added.
  The structured report (`--report json`) and `compare --json` carry a
  `schema_version`; fields may be added in a minor release, and renaming or
  removing a field increments the version.
- **Review safety.** Analysis commands never write knowledge, drafts are always
  `pending_review`, and nothing is marked verified or validated without a human
  reviewer.

A change that breaks one of these guarantees requires CIRCA 2.0.
