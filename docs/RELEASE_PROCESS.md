# Release Process

This document covers the CI quality gate and how a CIRCA release is prepared.
The accounts, environments, and trusted publishing set-up behind publishing are
in [EXTERNAL_SETUP.md](EXTERNAL_SETUP.md); its section 8 is the step-by-step
publishing procedure.

## 1. CI quality gate

`.github/workflows/ci.yml` runs on every branch push, on pull requests, and on
demand. CI only reports problems and never formats, fixes, or commits files.
Ordinary checks do not need Ollama, embedding models, external LLM APIs,
credentials, or private infrastructure.

| Check name                             | What it enforces                                                                   |
| -------------------------------------- | ---------------------------------------------------------------------------------- |
| `Format (Prettier)`                    | Markdown, YAML, and JSON formatting (Prettier 3.9.9, check only)                   |
| `Lint (Ruff)`                          | `ruff check` and `ruff format --check` (Ruff 0.16.10, `pyproject.toml` settings)   |
| `Tests (Python 3.12)`                  | Full pytest suite with line and branch coverage; fails below 90%                   |
| `Tests (Python 3.13)`                  | Same suite on the newest supported interpreter                                     |
| `Type check (mypy)`                    | mypy 2.4.0 with the Pydantic plugin over `src/`                                    |
| `Security (Bandit)`                    | Python security lint of `src/`                                                     |
| `Security (pip-audit)`                 | Known vulnerabilities in the declared runtime dependencies                         |
| `Security (Gitleaks)`                  | Secrets anywhere in git history; findings are redacted in logs                     |
| `Release consistency`                  | Version references, changelog, and release tags agree with `pyproject.toml`        |
| `Workflows (actionlint + zizmor)`      | Workflow validity, shell scripts in `run:` steps, and Actions security issues      |
| `Package (build + install smoke test)` | Builds sdist and wheel, installs the wheel in a clean venv, runs the CLI and setup |

Third-party actions are pinned to full commit SHAs, downloaded binaries are
checksum-verified, every job has only `contents: read`, and checkouts do not
persist credentials.

The test suite is hermetic: `tests/conftest.py` clears `CIRCA_*` environment
variables and points Ollama at a closed local port, so a developer's shell
settings or a running Ollama server cannot change results. One test blocks
sockets entirely and runs every deterministic command, proving they need no
network.

### Reproducing CI checks locally

After `python -m pip install -e ".[dev]"`:

```bash
npx --yes prettier@3.9.9 --check "**/*.{md,yml,yaml,json}"
ruff check .
ruff format --check .
python -m pytest --cov --cov-report=term-missing
mypy
pipx run bandit==1.9.4 -c pyproject.toml -r src
pipx run pip-audit==2.10.1 --strict .
python scripts/check_release_consistency.py
python -m pip install build==1.6.1 && python -m build
```

Workflow and secret checks need the standalone tools: `actionlint`,
`pipx run zizmor==1.30.1 .github/workflows`, and `gitleaks git --redact .`.

### Enforcing the gate before merge

GitHub Actions reports status but does not block a merge by itself. To block
merging into `main`, add a branch ruleset (**Settings → Rules → Rulesets**) for
the default branch that requires a pull request, requires every status check in
the table above, requires branches to be up to date, and blocks force pushes.

## 2. Versioning

CIRCA follows [Semantic Versioning](https://semver.org). From 1.0.0 the
compatibility guarantees in
[KNOWLEDGE_FILE.md §5](KNOWLEDGE_FILE.md#5-compatibility-guarantees-1x) apply:
a patch release fixes bugs, a minor release may add commands, options, and
fields, and anything that breaks a guarantee requires a major release.

`project.version` in `pyproject.toml` is the only authoritative version.
`scripts/check_release_consistency.py` checks that the CHANGELOG's newest
heading, the README's install examples, and `docs/EXTERNAL_SETUP.md` agree with
it.

## 3. Preparing a release

1. **Branch.** Work on a release branch, for example `release/1.0.1`.
2. **Quality gate.** Run every check in section 1 locally; all must pass. Run
   `circa evaluate` and `circa benchmark` and compare with the previous release.
3. **Version and notes.** Set `project.version`, add the release to
   `CHANGELOG.md` (with upgrade notes for any behavior change), and update the
   README's install examples and `docs/EXTERNAL_SETUP.md`. Run
   `python scripts/check_release_consistency.py`.
4. **Package smoke test.** Build the sdist and wheel, then install **each** in a
   fresh virtual environment and run, with the network disabled if you can:

   ```bash
   circa --version
   circa analyze-log examples/demo_disk_full.log
   circa analyze-junit tests/fixtures/junit/pytest_failure.xml --report markdown
   circa compare tests/fixtures/compare/failed.log tests/fixtures/compare/passing.log
   circa init --knowledge /tmp/circa-smoke/incidents.json
   ```

5. **Release notes.** Draft the GitHub release notes from the CHANGELOG entry.
6. **Review and merge.** Open a pull request; merge only when every CI check
   passes on `main`.
7. **Tag and publish.** A maintainer tags the merged commit
   (`git tag -a v1.0.1 -m "CIRCA v1.0.1"`, then `git push origin v1.0.1`) and
   follows [EXTERNAL_SETUP.md §8](EXTERNAL_SETUP.md#8-release-and-publishing-procedure):
   publish to TestPyPI, verify the install, then publish to PyPI with the
   required reviewer's approval, and create the GitHub release.
8. **Verify.** After publishing, run
   `python scripts/check_release_consistency.py --online`.

Publishing to PyPI and creating a GitHub release are always done by a human
maintainer; PyPI never accepts the same version twice.
