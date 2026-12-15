# CIRCA User Guide

This guide covers every CIRCA workflow. For installation see the
[README](../README.md); for the knowledge file and its review lifecycle see
[KNOWLEDGE_FILE.md](KNOWLEDGE_FILE.md).

## 1. Set up

### GitHub CLI (optional)

GitHub features use your existing GitHub CLI login. CIRCA never reads, stores,
or prints the token.

```bash
gh --version          # install from https://cli.github.com if missing
gh auth login         # choose GitHub.com; HTTPS or SSH both work
gh auth status        # confirm you are logged in
```

The account needs read access to the repository's Actions logs. Local log and
JUnit analysis never needs GitHub.

### Initialize CIRCA

```bash
circa doctor                                   # report only; never changes files
circa init                                     # creates team/incidents.json if missing
circa init --knowledge path/to/incidents.json  # or choose the knowledge file
```

`circa doctor` reports the Python and CIRCA versions, Git, the GitHub CLI and its
login (by exit status only), the detected repository, the knowledge file
(`--knowledge PATH`, including its schema version), and whether Ollama and its
model are reachable. Ollama is checked by listing installed models, which runs
no model and uses no tokens. Missing GitHub or Ollama pieces are marked
`optional`; it exits 1 only when something breaks local analysis (unsupported
Python, or an invalid knowledge file).

`circa init` runs the same checks and creates an empty knowledge file
(`{"schema_version": 1, "incidents": []}`) only if the file does not exist. It
never overwrites an existing file, does not write any configuration, and is
safe to run again. It ends with the exact next commands to run. The knowledge
file is always passed explicitly with `--knowledge`; without it, only CIRCA's
packaged examples are matched and nothing is written.

## 2. Analyze a local log

```bash
circa analyze-log examples/demo_disk_full.log
circa analyze-log examples/demo_disk_full.log --knowledge team/incidents.json
```

`circa analyze-log` parses a raw log, fingerprints the failure, searches the
incident history, and prints the deterministic analysis. It never needs Ollama,
network access, or credentials, and never writes knowledge. A log without a
recognizable failure is reported as `unknown` instead of guessed:

```text
$ circa analyze-log examples/demo_insufficient_evidence.log
CIRCA Analysis Report
Category: unknown
Confidence: 0.00
Root cause: Insufficient deterministic evidence to identify a root cause.
...
```

**Input handling.** A missing file, a directory, or a binary file (one with NUL
bytes in its first 8 KiB) is a clear error with exit status 1. Bytes that are
not UTF-8 are replaced and a note is printed. A log larger than 50 MiB is
analyzed from its last 50 MiB, where CI tools report failures, with a note.

### Performance-threshold failures

`analyze-log` and `investigate-log` also attach a separate, deterministic
performance assessment when a log contains an explicit threshold violation (for
example `PERFORMANCE THRESHOLD VIOLATION`, or a latency/throughput line that says
it exceeds or violates a limit). A generic `AssertionError` is not treated as a
performance failure, and source code shown in diffs or lint output is ignored.

```bash
circa analyze-log examples/demo_performance_threshold.log
```

The assessment keeps three concepts separate: the failure type
(`performance_threshold_violation`), a candidate cause that is only a hypothesis
(`hardware_firmware_performance_drift` when firmware, driver, BIOS, or hardware
revision details appear; otherwise `possible_genuine_performance_regression` or
`undetermined`), and a recommended action (`performance_threshold_recalibration`).
Metric values, expected ranges, tolerances, units, and test names are reported
only when the log states them; anything absent is listed as missing evidence.
CIRCA never changes thresholds or baselines. The assessment does not change the
deterministic category or confidence.

## 3. Analyze a JUnit XML report

```bash
circa analyze-junit build/test-results/junit.xml
circa analyze-junit report.xml --json                 # the structured report
circa analyze-junit report.xml --report markdown
```

CIRCA reads `<testsuites>`/`<testsuite>` reports from pytest
(`--junitxml`), Maven Surefire, Gradle, and other JUnit-style tools. For each
failed or errored test it extracts the test ID (`classname::name`), the error
type and message, a stack trace of at most 30 lines, and the location: the
`file` and `line` attributes when present, otherwise the first `path:line` or
Java `(File.java:N)` frame in the trace. Passed and skipped tests are counted.

The failed tests are then analyzed by the same deterministic engine as a log:
each becomes a `FAILED test_id (file:line) - Type: message` line followed by its
trace. Nothing is inferred beyond what the report says.

Reports are untrusted input:

- A report with a `DOCTYPE` or entity declaration is refused, so no entity
  (internal or external) is ever expanded and nothing is fetched.
- Reports over 20 MiB are not read; at most 200 failed tests are listed.
- Malformed XML and non-JUnit XML are clear errors (exit status 1).
- Credentials in messages and traces are redacted like log text.

## 4. Compare a failed run with a passing run

```bash
circa compare failed.log passing.log
circa compare failed-junit.xml passing-junit.xml --json
```

Each argument is a log or a JUnit XML report (detected from its content).
CIRCA reports:

- **Failure lines only in the failed run**, after normalizing timestamps, IDs,
  and other volatile values, so a timestamp change is not a difference.
- **Failing tests** (when both sides are JUnit reports): whether each one
  passed, also failed, or was not present in the passing run.
- **Version and environment differences** (when both sides are logs):
  dependency versions printed by pip (`Successfully installed`, `name==1.2`) and
  npm (`name@1.2.3`), tool versions (`Python 3.12.7`, `node v20.11.1`,
  `go version go1.22.4`, and others), and GitHub Actions runner set-up lines
  (runner version, image, image version).
- The deterministic analysis of the failed run.

Every difference is reported as a **correlation**: something that changed
between the runs, not a confirmed root cause. When the passing run also prints
failure lines, CIRCA notes that it may not be a clean baseline. `compare` is
deterministic, uses no CI-platform API, and never writes knowledge. To compare
GitHub Actions runs, save their logs first (for example
`gh run view RUN_ID --log > failed.log`).

## 5. Investigate a failure

`circa investigate-log` runs the whole workflow on one log (a file or a GitHub
Actions run):

1. The parser extracts failure lines; deterministic analysis runs as in
   `analyze-log`.
2. Verified historical incidents are checked first. If one has a validated fix
   and matches strongly, its root cause, fix, and validation evidence are
   returned and the LLM is **not** called. A strong match is either the same
   dedup fingerprint, or a keyword score of at least 4 that agrees with the
   deterministic category **and** whose recorded evidence lines all appear in
   this log after normalizing timestamps, IDs, and runner names. Keyword
   similarity alone is never presented as a known solution.
3. If the failure is already recorded in the team file, that record is shown,
   with no LLM call and no new draft. "Already recorded" means the same dedup
   fingerprint as any record, or a near duplicate of a `pending_review` or
   `rejected` draft.
4. Otherwise the optional local Ollama model is asked **once** for a structured
   diagnosis hypothesis. The prompt holds only extracted failure lines (at most
   3,000 characters, credentials redacted), the deterministic result, and up to
   three weak historical matches, never the raw log.
5. A useful diagnosis is saved to the `--knowledge` file as a `pending_review`
   draft. A draft requires a category (from the analyzer or, only when it found
   none, from the LLM), a root cause sharing at least two distinctive terms with
   the log, and at least one LLM quote that is part of an actual log line. A
   suggested fix or validation step that is unrelated to the log, would weaken a
   safeguard (disable, skip, bypass, `--force`, thresholds, baselines), or
   contains a destructive command (`rm -rf`, `mkfs`, `dd if=`, `curl … | sh`,
   `DROP TABLE`, `git reset --hard`) is left out of the draft and named in a
   note.

Without Ollama, or if the model's reply is invalid, CIRCA prints the
deterministic analysis with a note saying why, and saves no draft. Without
`--knowledge`, only the packaged incidents are used and nothing is written.

### GitHub Actions runs

Run these inside a checkout of the repository, or name the repository
explicitly (`OWNER/REPO` or `https://github.com/OWNER/REPO`).

```bash
circa runs                                    # recent failed runs (default 10)
circa runs scmbuildrelease/CIRCA --limit 5    # explicit repository, 1–100 runs
circa runs --json                             # machine-readable

circa investigate-log --knowledge team/incidents.json            # choose a failed run
circa investigate-log --repo scmbuildrelease/CIRCA --knowledge team/incidents.json
circa investigate-log https://github.com/scmbuildrelease/CIRCA/actions/runs/39988949831 \
  --knowledge team/incidents.json --json
circa investigate-log 39988949831 --knowledge team/incidents.json   # run ID; repository detected
```

- `circa runs` uses `gh run list --status failure`. It analyzes nothing, calls
  no LLM, and never reads or writes knowledge.
- Without a run, `investigate-log` lists the failed runs (on stderr, so `--json`
  output stays clean) and asks for a number. Without a terminal it does not
  prompt: it exits 1 and prints the command to pass a run ID instead.
- A selected run's failed-step logs are fetched with
  `gh run view RUN_ID --repo OWNER/REPO --log-failed` (no shell, prompts
  disabled, 120-second timeout) and analyzed exactly like a local file.

**Repository detection.** When no repository is given, CIRCA reads the current
checkout's remotes with `git remote -v` and accepts github.com remotes
(`https://`, `git@github.com:`, and `ssh://` forms). If remotes point to
different GitHub repositories, it stops and asks you to pass `OWNER/REPO`. Other
hosts (GitLab, GitHub Enterprise) are not supported. Remote URLs are never
printed, because they can contain credentials.

## 6. Output formats

| Option                    | Commands                                          | Output                                         |
| ------------------------- | ------------------------------------------------- | ---------------------------------------------- |
| (none)                    | all                                               | Human-readable text; control sequences removed |
| `--json`                  | `analyze`, `analyze-log`, `investigate-log`, …    | The command's own JSON, unchanged since 0.x    |
| `--report json\|markdown` | `analyze-log`, `analyze-junit`, `investigate-log` | The structured report below                    |

`--json` and `--report` cannot be combined. For `analyze-junit`, `--json` is the
structured report. Notes and warnings go to stderr, so stdout stays one
document.

### Structured report (schema version 1)

| Field                             | Meaning                                                                                               |
| --------------------------------- | ----------------------------------------------------------------------------------------------------- |
| `schema_version`                  | `1`. Fields may be added in minor releases; renaming or removing one increments it                    |
| `circa_version`                   | The CIRCA version that wrote the report                                                               |
| `command`, `source`               | The command and the log, report, or run it read                                                       |
| `status`                          | `no_failure_evidence`, `deterministic_only`, `known_solution`, `existing_record`, or `new_diagnosis`  |
| `classification`                  | Deterministic `category`, `confidence`, `root_cause`, `owner`, `fingerprint`; `source: deterministic` |
| `evidence`                        | Exact (redacted) log lines that state the failure, at most 10                                         |
| `analysis_evidence`               | Why the analyzer reached its classification                                                           |
| `historical_matches`              | Matched incidents with `title`, `status`, `synthetic`, `match_reason`, and any `validated_fix`        |
| `recommended_actions`             | Each with `source` (`deterministic`, `historical_incident`, `ai_hypothesis`) and `verified`           |
| `ai_hypothesis`                   | Only when a local LLM answered: `verified: false`, `model`, category, root cause, suggested fix, …    |
| `llm_called`                      | Whether a local model actually ran                                                                    |
| `tests`                           | JUnit counts and failed tests (`analyze-junit`)                                                       |
| `performance_assessment`, `notes` | As in the text output                                                                                 |

`verified` is `true` only for a fix validated by a human reviewer on a verified
incident. AI suggestions are always `verified: false`. CIRCA never runs any
recommended action.

The Markdown report escapes Markdown and HTML characters in text from logs and
puts log lines only inside fenced code blocks whose fence is longer than any
backtick run in the log, so it can be pasted into a pull request or a GitHub
Actions job summary safely.

## 7. Use CIRCA in CI

CIRCA can run as a step after a failing job, entirely inside the runner:

```yaml
- name: Explain the failure
  if: failure()
  run: |
    python -m pip install circa-ci
    circa analyze-junit test-results/junit.xml --report markdown >> "$GITHUB_STEP_SUMMARY"
```

This needs no token, no network beyond installing the package, and no Ollama.
`analyze-*` commands never write knowledge, so the step changes nothing in the
repository. Use `investigate-log` with `--knowledge` only where a person will
review the drafts it adds.

## 8. Optional local LLM with Ollama

Ollama is used only by `investigate-log` for failures that verified history
cannot answer (plus the explicit `--llm`, `--llm-classify`, and
`--semantic-retrieve` options of `analyze`). Everything else works without it.

```bash
# Install Ollama from https://ollama.com, start it, then pull a model:
ollama pull llama3.2
circa doctor                                   # "Ollama: ... model llama3.2 installed"

# Or use another installed model or server:
export CIRCA_LLM_MODEL=qwen2.5:1.5b            # default: llama3.2
export CIRCA_OLLAMA_URL=http://localhost:11434 # default shown
```

Each new failure costs at most one local model call, with a prompt of failure
lines capped at 3,000 characters. The model's name and tag (for example
`qwen2.5:1.5b`) are recorded in the report's `ai_hypothesis.model` and in a
draft's `draft_origin.llm_model`.

## 9. Piloting on real logs

Evaluate diagnosis quality on sanitized real logs in an ignored `pilot/`
directory, so nothing is committed or written to team knowledge:

```bash
mkdir -p pilot && cp team/incidents.json pilot/knowledge.json   # isolated copy; never the original
# Copy each sanitized log into pilot/ (no secrets, customer data, or private URLs).
circa investigate-log pilot/failure.log --knowledge pilot/knowledge.json --report json > pilot/failure.json
circa knowledge list --pending --knowledge pilot/knowledge.json
```

Keep automated fields (`status`, `classification`, `llm_called`, `evidence`)
separate from human judgment (was the hypothesis correct, confirmed by a
postmortem, fix commit, or owner). Do not run `knowledge verify` in a pilot
unless a reviewer actually validated the fix, and never run a suggested fix from
the output. Do not report accuracy from a handful of logs.

## 10. Troubleshooting

| Message                                                              | Fix                                                                             |
| -------------------------------------------------------------------- | ------------------------------------------------------------------------------- |
| `file not found` / `not a regular file`                              | Check the path                                                                  |
| `... looks like a binary file, not a text CI log`                    | Pass the text log, not an archive or artifact                                   |
| `JUnit XML with a DOCTYPE or entity declaration is not accepted`     | Generate the report without a DTD; JUnit reporters do not need one              |
| `malformed JUnit XML` / `not a JUnit XML report`                     | The file is truncated or not a JUnit report; check the test step's output path  |
| `GitHub CLI 'gh' was not found`                                      | Install from https://cli.github.com, then `gh auth login`                       |
| `the GitHub CLI is not authenticated; run 'gh auth login'`           | Run `gh auth login`; check with `gh auth status`                                |
| `returned no failed-step logs`                                       | The run succeeded, is still running, or its logs expired                        |
| `not inside a Git repository` / `no Git remote points to github.com` | Pass `OWNER/REPO` (or `--repo OWNER/REPO`)                                      |
| `Git remotes name different GitHub repositories`                     | Pass the one you mean: `circa runs OWNER/REPO`                                  |
| `knowledge file not found: PATH`                                     | Create it with `circa init --knowledge PATH`, or fix the path                   |
| `uses knowledge schema version N, but this CIRCA supports up to M`   | The file was migrated by a newer CIRCA; upgrade CIRCA                           |
| `... changed since it was read; reload and retry`                    | Another process wrote the file; run the command again                           |
| `Local LLM unavailable or returned an invalid response (...)`        | Optional; the note says why. Start Ollama or pull the model; analysis still ran |

`circa doctor` summarizes the environment in one place.
