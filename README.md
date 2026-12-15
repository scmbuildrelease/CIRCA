# CIRCA

**Continuous Integration Root Cause Analyzer**

CIRCA is a local command-line tool that reads a failed CI log or JUnit XML
report and tells you the likely cause (software, hardware, network,
infrastructure, or unknown), with the log lines that support it. It checks your
team's human-approved incident history first, so a failure you have already
solved is answered with the validated fix and no AI call.

```text
CI log / JUnit XML → failure evidence → deterministic analysis → verified team incidents
                                     → (optional) local LLM hypothesis → pending_review draft → human review
```

What CIRCA does **not** do:

- It does not fix, rerun, or change anything in your CI, never runs a suggested
  command, and never changes thresholds or baselines.
- It does not send logs anywhere: no cloud service, no telemetry. The optional
  LLM is a local Ollama server.
- It does not decide what is true on its own. AI output is only a hypothesis,
  and a fix counts as validated only with evidence a human reviewer supplies.
- It does not fetch runs from CI systems other than GitHub Actions (github.com).
  Logs and JUnit reports from any CI system can be analyzed as local files.
- It does not guarantee a diagnosis. When the evidence is weak it says
  `unknown`.

## Key features

- **Deterministic first.** Classification comes from rules and matching against
  incident history. It works offline, with no AI service.
- **Verified history first.** A strong match to a human-verified incident with a
  validated fix is returned as a known solution, without calling an LLM.
- **JUnit XML.** Failed tests, messages, stack traces, and locations are read
  from JUnit reports (pytest, Maven/Gradle, and others) and analyzed.
- **Run comparison.** Compare a failed run with a passing one: new failure
  lines, newly failing tests, and changed dependency, tool, and runner versions,
  reported as correlations, never as confirmed causes.
- **Structured reports.** A versioned JSON or Markdown report keeps the
  deterministic classification, history, recommended actions, and any AI
  hypothesis clearly apart.
- **GitHub Actions.** List a repository's failed runs, pick one, and
  investigate it.
- **Optional local AI.** For new failures only, a local
  [Ollama](https://ollama.com) model is asked once for a hypothesis, saved as a
  `pending_review` draft.
- **Human approval.** Drafts never become verified knowledge until a reviewer
  approves them. The team knowledge file is versioned, with an explicit,
  backed-up migration.
- **Safe with untrusted input.** Credentials are redacted before analysis,
  terminal control sequences are removed before display, XML entities are never
  expanded, and oversized or binary inputs are handled cleanly.

## Quick start

Install the package `circa-ci` (the command is `circa`) and analyze a saved CI
log. No GitHub, Ollama, or network access is needed after installation:

```bash
python3 -m pip install circa-ci
circa doctor                              # check prerequisites (changes nothing)
circa analyze-log path/to/ci.log          # deterministic analysis of any CI log
circa analyze-junit path/to/report.xml    # failed tests from a JUnit XML report
circa compare failed.log passing.log      # what changed since the last passing run
```

Investigate GitHub Actions failures with your team's incident history:

```bash
gh auth login                       # once; needed only for GitHub Actions runs
cd path/to/your/repository          # a checkout with a github.com remote
circa init                          # create team/incidents.json if missing
circa runs                          # list recent failed runs
circa investigate-log --knowledge team/incidents.json   # choose one and investigate it
```

To see the whole workflow in a few minutes, follow
[docs/INTERVIEW_DEMO.md](https://github.com/scmbuildrelease/CIRCA/blob/main/docs/INTERVIEW_DEMO.md).

## Installation

| Requirement                                          | Needed for                                       |
| ---------------------------------------------------- | ------------------------------------------------ |
| Python 3.12 or 3.13 (**required**)                   | everything                                       |
| [Git](https://git-scm.com) (optional)                | installing from GitHub; detecting the repository |
| [GitHub CLI](https://cli.github.com) `gh` (optional) | listing and fetching GitHub Actions runs         |
| [Ollama](https://ollama.com) (optional)              | AI diagnosis drafts for new failures             |

CIRCA's only Python dependencies are Pydantic and Typer. It is published on
PyPI as **`circa-ci`**; the name `circa` on PyPI belongs to an unrelated
project. The command and the Python import name are both `circa`.

```bash
python3 -m venv .venv && . .venv/bin/activate
python -m pip install circa-ci        # latest release, currently 1.0.0
circa --version
```

Other ways to install:

```bash
# A tagged release from GitHub
python -m pip install "git+https://github.com/scmbuildrelease/CIRCA.git@v1.0.0"

# From a clone: the latest main, plus the example logs used in the tutorial and demos
git clone https://github.com/scmbuildrelease/CIRCA.git && python -m pip install ./CIRCA

# From a built wheel
python -m pip install build==1.6.1 && python -m build   # in the clone; writes dist/
python -m pip install dist/circa_ci-1.0.0-py3-none-any.whl
```

Upgrading from 0.x? Read the upgrade notes in
[CHANGELOG.md](https://github.com/scmbuildrelease/CIRCA/blob/main/CHANGELOG.md).
Existing knowledge files keep working unchanged.

## Commands

| Command                                        | Purpose                                                                                  |
| ---------------------------------------------- | ---------------------------------------------------------------------------------------- |
| `circa --version`                              | Print the installed version                                                              |
| `circa doctor [--knowledge PATH]`              | Check prerequisites; changes nothing                                                     |
| `circa init [--knowledge PATH]`                | Check prerequisites; create an empty knowledge file if missing                           |
| `circa analyze-log LOG`                        | Deterministic analysis of a raw log; never writes knowledge                              |
| `circa analyze-junit REPORT.xml`               | Deterministic analysis of a JUnit XML report's failed tests; never writes knowledge      |
| `circa compare FAILED PASSING`                 | Differences between a failed and a passing run (logs or JUnit XML)                       |
| `circa investigate-log [SOURCE]`               | Investigate a log file, run URL, run ID, or (no source) a chosen failed run              |
| `circa runs [OWNER/REPO] [--limit N] [--json]` | List recent failed GitHub Actions runs                                                   |
| `circa analyze FAILURE.json`                   | Analyze a structured failure (optional `--llm`, `--llm-classify`, `--semantic-retrieve`) |
| `circa knowledge …`                            | `add`, `update`, `verify`, `reject`, `supersede`, `show`, `list`, `validate`, `migrate`  |
| `circa evaluate [--dataset PATH] [--json]`     | Measure deterministic classification on labeled failures                                 |
| `circa benchmark [--top-k N]`                  | Measure retrieval quality on the synthetic evaluation dataset                            |

`analyze-log`, `analyze-junit`, and `investigate-log` accept
`--report json` or `--report markdown` for the structured report. Every command
has `--help`.

## Architecture

```text
log file ─┐                                                     ┌─ verified incident? → known solution (no LLM)
JUnit XML ┼─► junit / log_parser ─► analyzer + knowledge ─► pipeline ─┼─ already recorded?  → existing record (no LLM)
gh run ───┘   (redacted first)       (deterministic)                  └─ otherwise          → one local LLM call → pending_review draft
                                                                │
                                                     report (JSON / Markdown)
```

Deterministic analysis is the authority: the LLM never changes the category,
never verifies a fix, and is never needed. See
[docs/ARCHITECTURE.md](https://github.com/scmbuildrelease/CIRCA/blob/main/docs/ARCHITECTURE.md).

## Example

With the tutorial's verified incident in `demo-team.json`, a repeat of the same
disk-full failure is answered from verified history, with no LLM call:

```text
$ circa investigate-log examples/demo_disk_full.log --knowledge demo-team.json --report markdown
# CIRCA Investigation Report

- **Status:** known_solution
- **Source:** demo\_disk\_full.log
- **Category:** hardware (confidence 0.95, deterministic)
- **Owner:** hardware-ops
- **Fingerprint:** `8d765a3ffda765b075f77658080166de73d6c627774e276bf5d8ae38b6a0bacd`
- **LLM called:** no
...
## Recommended actions

- Re-enabled the nightly scratch cleanup job and added a disk-usage alert at 85%. *(validated fix from a verified incident)*
- Prune stale build directories on the worker and confirm the nightly cleanup job runs. *(deterministic recommendation)*
```

These examples and their incidents are synthetic. CIRCA's results are limited by
the available log evidence and incident data; they are not a claim of
production diagnosis accuracy.

## Documentation

| Guide                                                                                         | Contents                                                                   |
| --------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------- |
| [User guide](https://github.com/scmbuildrelease/CIRCA/blob/main/docs/USER_GUIDE.md)           | Setup, every workflow, reports, JUnit, comparison, Ollama, troubleshooting |
| [Knowledge file](https://github.com/scmbuildrelease/CIRCA/blob/main/docs/KNOWLEDGE_FILE.md)   | Review lifecycle, schema, versions, migration, compatibility guarantees    |
| [Architecture](https://github.com/scmbuildrelease/CIRCA/blob/main/docs/ARCHITECTURE.md)       | Modules, deterministic engine, AI diagnosis, redaction, untrusted input    |
| [Evaluation](https://github.com/scmbuildrelease/CIRCA/blob/main/docs/EVALUATION.md)           | Classification and retrieval metrics, and how to read them                 |
| [Release process](https://github.com/scmbuildrelease/CIRCA/blob/main/docs/RELEASE_PROCESS.md) | CI quality gate, reproducing it locally, and cutting a release             |
| [External setup](https://github.com/scmbuildrelease/CIRCA/blob/main/docs/EXTERNAL_SETUP.md)   | PyPI, GitHub environments, and trusted publishing for maintainers          |
| [Security](https://github.com/scmbuildrelease/CIRCA/blob/main/SECURITY.md)                    | Reporting vulnerabilities, redaction, and handling knowledge files         |

## Development

```bash
git clone https://github.com/scmbuildrelease/CIRCA.git && cd CIRCA
python -m pip install -e ".[dev]"
python -m pytest
```

See [CONTRIBUTING.md](https://github.com/scmbuildrelease/CIRCA/blob/main/CONTRIBUTING.md)
for the full set of checks and pull request expectations. CIRCA is licensed
under the Apache License 2.0.
