# Evaluating CIRCA

CIRCA ships two read-only, deterministic measurements. Neither calls an LLM or
the network, and neither reads or writes a team knowledge file.

## 1. Classification evaluation

`circa evaluate` measures deterministic classification and diagnosis on the
labeled cases in `evaluation/cases.json` (sanitized real CI logs in
`evaluation/logs/` and synthetic log excerpts) plus the 35 legacy benchmark
cases as a baseline. Run it from a repository checkout; the dataset is not
shipped in the wheel.

```bash
circa evaluate
circa evaluate --json > evaluation-results.json
```

It reports, for each group of cases:

- category accuracy and the share classified `unknown`;
- false positives in the strict sense: expected `unknown` but given a category;
- wrong-category predictions among non-`unknown` predictions;
- first-match relevance and root-cause correctness (the root cause contains
  every labeled term);
- how often `investigate-log` would ask the optional LLM when deterministic
  analysis is already correct;

and, per category over all confirmed labels: support, precision, recall, false
positives (cases predicted as the category that belong to another one), and
false negatives (cases of the category predicted as something else). For
`unknown`, false positives are failures CIRCA declined to classify. Every rate
shows its denominator. Labels marked `pending_review` were assigned from log
evidence and are reported separately until a person confirms them.

### Results for 1.0.0

Measured with `circa evaluate` on this release's dataset (60 cases with
confirmed labels, 3 pending review):

| Category       | Support | Precision | Recall | FP  | FN  |
| -------------- | ------- | --------- | ------ | --- | --- |
| hardware       | 10      | 0.875     | 0.700  | 1   | 3   |
| software       | 18      | 1.000     | 0.833  | 0   | 3   |
| network        | 11      | 1.000     | 0.636  | 0   | 4   |
| infrastructure | 10      | 1.000     | 0.800  | 0   | 2   |
| unknown        | 11      | 0.500     | 1.000  | 11  | 0   |

Overall category accuracy is 48/60 (80.0%). No case expected to be `unknown`
was given a category (0/11), and 1 of 38 non-`unknown` predictions named the
wrong category. Most errors are failures CIRCA declined to classify.

How to read these numbers: most cases are synthetic, and only 4 confirmed
real-log cases exist, so they show how the rules behave on known failure shapes,
not production accuracy. CIRCA is designed to prefer `unknown` over a wrong
answer, which shows as high precision and lower recall.

### Adding cases

Add cases when real failures are understood, not to tune rules toward known
cases. Real logs must be sanitized excerpts (no credentials, customer data, or
private URLs) with their source noted in `label_note`; never commit a raw CI
log. Evaluation cases never become knowledge; add a real incident only through
`circa knowledge`.

The history of the real-log dataset and earlier accuracy work is in
[phase-21-real-world-accuracy.md](phase-21-real-world-accuracy.md),
[phase-23-real-world-dataset.md](phase-23-real-world-dataset.md),
[phase-24-evidence-preservation.md](phase-24-evidence-preservation.md), and
[phase-25-real-world-dataset-expansion.md](phase-25-real-world-dataset-expansion.md).

## 2. Retrieval benchmark

The packaged `circa/data/retrieval_evaluation.json` dataset contains only
synthetic cases. Labels identify historical incident IDs only when the local
incident dataset supports that relationship; ambiguous cases have no relevance
label and are excluded from Top-1, Recall@K, and MRR denominators.

```bash
circa benchmark
circa benchmark --top-k 5
```

The command always benchmarks keyword retrieval. Semantic and combined results
use the optional local Ollama embedding backend (`nomic-embed-text` by default)
when available. If it is unavailable, semantic metrics are marked unavailable
and combined results report keyword fallback. Top-1, Recall@K, and MRR use only
cases with known relevant incidents; the no-result rate uses evaluated cases and
coverage uses all dataset cases. It does not measure LLM token use.

## 3. Regression checks

Run both commands before and after a change to analysis code and report any
difference in the pull request (see [CONTRIBUTING.md](../CONTRIBUTING.md)).
