# Phase 3A retrieval labels and review queue

The current dataset is **development only**. It reuses 19 RepoPilot-authored
synthetic scenarios against local commit `30705da4c044192cab4ac207e253ab8e8a1bd100`
and tree `beac4e3116133a810f679761e17a7441fa77c2d7`. These are source-location
exercises, not evidence of resolved bugs or a verified pre-fix revision. Authors
previously used this corpus during development, so independent review cannot
turn these cases into an uncontaminated holdout. Sixteen cases inherit positive
binary ranges; three remain unscored. Unlabeled chunks are **unknown**, not
negative. No case has an independently verified abstention expectation.

There are **zero independently reviewed labels**. Validation and held-out
splits are empty. Create future independently sourced and reviewed examples
from distinct issue families, preferably distinct repositories, then freeze
their identities and labels before loading predictions. Never promote this
development corpus into either split or use held-out results to tune retrieval.

## Versioned files

- `apps/api/evaluation/fixtures/phase3a-development-v1.json`: source identity,
  authored issue text, source-range labels, provenance and review status.
- `apps/api/evaluation/fixtures/phase3a-splits-v1.json`: development case IDs,
  manifest hash, and explicitly empty validation and holdout identities.
- `apps/api/evaluation/fixtures/phase3a-v1.sha256`: byte-level hashes of both.
- `apps/api/evaluation/fixtures/phase3a-review-queue-v1.json`: 19 review cases
  with source identity and issue context, without source labels or rankings.
  Its separate SHA-256 is in `phase3a-review-queue-v1.sha256`.
- `apps/api/evaluation/fixtures/phase3a_validate_manifest.py`: verifies the
  frozen files and checks exact agreement with the original local fixture.

Run `python3 apps/api/evaluation/fixtures/phase3a_validate_manifest.py` from
the repository root. The check reads local files only and does not execute
repository source. It detects changed fixture bytes, case identity, query,
labels and declared split membership; it does not prove independent reviewer
identity, absence of related cases elsewhere, or corpus completeness.

The manifest's `issue` field alone supplies the query; do not concatenate its
labels, rationales or expected results. Several original synthetic issue texts
were written with knowledge of source symbols. This is another reason their
scores are only a mechanics and regression signal. Each label specifies path,
symbol, inclusive lines and grade 1, preserving the original binary positive
judgment; no graded ordering or negative labels was invented. All labels are
marked `repo-developer-authored-existing-fixture` and
`pending_independent_review`. All expected abstention values are null.

## Blinded human-review process

1. Give each reviewer only the queue, the pinned authorized source snapshot,
   and the instructions. Do not provide this development manifest, previous
   reports, rankings, labels, rationales or code changes while they judge.
   This is an operational requirement; these files are not access-controlled
   merely because they are separate.
2. For every case, judge whether the issue provides enough evidence to locate
   relevant source. List all supportable paths, symbols and inclusive line
   ranges, grade relevance 0–3, and explain uncertainty and alternatives.
   Mark insufficient context rather than guessing. Distinguish a reviewed
   negative range from an unreviewed range. Record the exact source commit.
3. Capture a pseudonymous reviewer reference, date, case ID, judgments,
   abstention decision and rationale in a structured response file. Preserve
   independent responses; do not overwrite disagreement. An independent
   adjudicator should document and resolve disagreement before labels freeze.
4. Verify source and issue licensing and any redistribution restrictions
   before sharing material outside the authorized local environment. A
   repository code license alone does not establish rights to issue text.
   For actual historical defects, independently verify the selected revision
   precedes the fix. A changed file is a lead, not complete ground truth.
5. Freeze reviewed labels and split identities with checksums before evaluating
   rankings. Record reviewer identity and conflict-of-interest evidence under
   an appropriate privacy policy. Automated consistency checks cannot certify
   that a person is independent or that review was genuinely blinded.

Candidate categories requested for future coverage include logic, exception
handling, configuration, validation, incorrect calls, databases, dependencies,
cross-file relationships, ambiguous issues and insufficient evidence. The
existing developer-authored set is not represented as covering all of them.
Collect suitable locally authorized cases and genuine reviewers before making
category-level quality claims.
