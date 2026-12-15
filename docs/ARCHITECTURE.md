# CIRCA Architecture

CIRCA is a small Python package (`src/circa/`) whose only runtime dependencies
are Pydantic and Typer. Everything runs locally; the optional LLM is a local
Ollama server.

```text
log file ─┐
JUnit XML ┼─► inputs / junit / log_parser ─► analyzer + knowledge ─► pipeline.investigate_log
gh run ───┘   (github_runs)                   (deterministic)         │
                                                                      ├─ verified incident? → known solution (no LLM)
                                                                      ├─ already recorded?  → existing record (no LLM)
                                                                      └─ otherwise          → one local LLM call → pending_review draft
                                                                      │
                                                              report (JSON / Markdown)
```

## 1. Modules

| Module                                             | Responsibility                                                                   |
| -------------------------------------------------- | -------------------------------------------------------------------------------- |
| `cli.py`                                           | Typer commands; safe terminal output; error handling                             |
| `inputs.py`                                        | Reading local files: size limits, binary detection, tolerant UTF-8 decoding      |
| `junit.py`                                         | Safe JUnit XML parsing (expat, DTDs refused) into failed tests and failure lines |
| `log_parser.py`                                    | Extracting failure lines and nearby context from raw logs                        |
| `analyzer.py`, `knowledge.py`, `fingerprint.py`    | Deterministic classification, incident matching, and fingerprints                |
| `performance.py`                                   | Deterministic performance-threshold assessment                                   |
| `pipeline.py`                                      | `analyze_log` and the `investigate_log` workflow; draft safety checks            |
| `compare.py`                                       | Differences between a failed and a passing run                                   |
| `report.py`                                        | The versioned structured report and its Markdown rendering                       |
| `llm.py`, `prompts.py`, `hybrid.py`, `semantic.py` | Optional local Ollama client, bounded prompts, hybrid scoring, local embeddings  |
| `knowledge_store.py`                               | Team knowledge file: schema versions, lifecycle, atomic locked writes, migration |
| `redaction.py`                                     | Fail-closed credential redaction                                                 |
| `github_runs.py`                                   | `gh run list` / `gh run view` calls and repository detection                     |
| `doctor.py`, `evaluation.py`, `benchmark.py`       | Environment checks; classification evaluation; retrieval benchmark               |

## 2. Deterministic engine

The deterministic engine is the authority for every result.

1. **Extraction** (`log_parser.py`). Lines with a failure signal (`error`,
   `failed`, `exception`, `traceback`, `timeout`, `connection refused`,
   `no space left`, `out of memory`, quality-gate summaries, and similar) are
   selected with a small context window. Source code printed by tools (diff
   hunks, Bandit snippets) is excluded, and repeated informational lines are
   dropped. A JUnit report's failed tests are rendered as failure lines first.
2. **Explicit errors** (`analyzer.py`). Errors that name their own cause, such
   as a dependency resolution failure, compiler error, `ModuleNotFoundError`, a
   test assertion, or a formatter or linter summary, give a specific software
   root cause and recommendation, ordered by pipeline stage, unless the log also
   states an explicit environment error (such as a full disk that made a test
   fail).
3. **Incident matching and scoring** (`knowledge.py`, `analyzer.py`).
   Distinctive keywords are matched against packaged synthetic incidents and
   the team's verified incidents. A team incident takes part only when all of
   its recorded evidence appears in the log, including at least one distinctive
   line. Each category is scored from its matching incidents' keyword and
   environment overlap plus direct category keywords (`disk`, `oom`, `dns`,
   `runner`, …).
4. **Evidence threshold.** The best-scoring category is reported only with at
   least two distinctive keywords shared with a matching incident (generic CI
   words such as `test` or `exit` do not count) or two direct category
   keywords. Otherwise the result is `unknown` with confidence 0. This favors
   `unknown` over a weak guess.
5. **Fingerprints** (`fingerprint.py`). A failure fingerprint identifies the
   analysis; a dedup fingerprint over normalized evidence lines identifies
   repeat failures across runs.

The same input always gives the same output. No network, model, or clock is
consulted.

## 3. AI diagnosis

The LLM is optional and local. It is used only by `investigate-log`, only when
verified history cannot answer and the failure is not already recorded, and at
most once per investigation.

- **Bounded input.** The prompt holds extracted failure lines (at most 3,000
  characters, already redacted), the deterministic result when it is not
  `unknown`, and up to three weak historical references, never the raw log. The
  log is presented as data under a `Log lines:` heading.
- **Structured output.** Ollama is asked for JSON (`format: json`,
  temperature 0) and the reply is validated with Pydantic. An invalid reply is
  discarded with a note.
- **Hypothesis, not finding.** Root cause, suggested fix, validation steps, and
  missing evidence are kept in separate fields. The report puts them under
  `ai_hypothesis` with `verified: false` and the model name; the deterministic
  `classification` is never replaced.
- **Checks before a draft.** The deterministic category wins whenever it is not
  `unknown`. The root cause must share at least two distinctive terms with the
  log; at least one cited line must be part of an actual log line; generated
  text containing a credential blocks the draft. Suggestions that are unrelated
  to the log, would weaken a safeguard, or contain a destructive command are
  dropped and named in a note.
- **Prompt injection.** Text in a log that tells the model to change the
  category, mark something verified, or run a command cannot do so: the
  category rules above apply, drafts are always `pending_review` with an
  `unvalidated` fix, only a human reviewer's options can validate a fix, and
  CIRCA never executes anything a model suggests.

## 4. Untrusted input

CI logs, JUnit reports, GitHub names, and model output are untrusted.

- **Redaction first.** A log is redacted when `analyze_log` or
  `investigate_log` receives it; JUnit reports are redacted after parsing; a
  `CIFailure` redacts its text and environment when it is created. Everything
  after that point sees only redacted text. Output is redacted again as a safety
  net. Redaction fails closed: if it cannot complete, the command stops with
  exit status 1 and nothing reads the original text.
- **Terminal output.** Escape sequences (colors, cursor movement, title and
  hyperlink changes), control characters other than tab and newline, and
  bidirectional-override characters are removed before display.
- **Markdown output.** Markdown and HTML characters are escaped in inline text,
  and log lines appear only inside fenced code blocks that the log cannot close.
- **XML.** JUnit reports are parsed with expat directly. A `DOCTYPE`, entity
  declaration, or external entity reference aborts parsing, so neither entity
  expansion ("billion laughs") nor external entities (XXE) can occur. Size,
  failure count, and trace length are bounded.
- **Files.** Binary files are refused, undecodable bytes are replaced, and logs
  over 50 MiB are read from their end.
- **Subprocesses.** `gh` and `git` are run with argument lists (no shell),
  prompts disabled, and timeouts. Their errors are redacted and never quote
  input values.

### Secrets redaction

`redaction.py` replaces recognized credential values with `[REDACTED]` and keeps
the rest of the message, for example `NPM_TOKEN=[REDACTED]` or
`https://ci-bot:[REDACTED]@git.example.com`. One compiled pattern is applied in
a single pass, using only the standard library.

Recognized: GitHub (classic and fine-grained), GitLab, Slack, npm, PyPI, Google,
and OpenAI/Anthropic-style tokens; AWS access key IDs; JSON Web Tokens;
`Authorization` headers and bearer tokens; passwords in URLs;
`--password`/`--token`-style options; assignments whose name ends in a
credential word (`password`, `secret`, `token`, `api_key`, `access_key`,
`private_key`); and PEM private keys from `BEGIN` through `END`.

Deliberately not redacted: values already masked (`***`, `[REDACTED]`,
`<redacted>`); variable references such as `$TOKEN` or `${{ secrets.TOKEN }}`;
values shorter than four characters and Python type hints such as
`password: str`; `Bearer` followed by a word without a digit; and high-entropy
strings with no recognizable name or prefix (commit SHAs, checksums), which
cannot be told apart from secrets without many false positives.

Detection is pattern-based, not complete. Secrets split across lines and
credential formats not listed above are not found. Review logs before sharing
them, and keep Gitleaks in CI.

## 5. Knowledge storage

Team knowledge is one JSON file, read and validated in full on every command.
Writes are atomic (temporary file, `fsync`, rename), refuse if the file changed
since it was read, and hold a directory lock on Linux and macOS. The file has a
schema version; see [KNOWLEDGE_FILE.md](KNOWLEDGE_FILE.md). JSON was kept as the
storage format: a team file holds tens to hundreds of reviewed incidents, is
reviewed in pull requests, and needs no database.
