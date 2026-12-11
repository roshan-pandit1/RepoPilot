# Phase 3D: independent retrieval review package

**Status: template ready; new eligible cases and independent judgments are not
available.** The 19 Phase 3A cases remain development data. None is moved into
validation or holdout. Independent labels: **0**. This document does not create
a new dataset, authorize redistribution, or establish that any existing issue
is an eligible pre-fix example.

The existing [Phase 3A protocol](phase3a-label-review.md) and its unchanged
[promotion criteria](phase3a-retrieval-benchmark.md#phase-3b-candidate-and-promotion-gate)
apply. The [blind case and response template](phase3d-reviewer-template.md)
is meant to be filled by a coordinator only after an eligible case and sharing
rights have been established. It contains no source, issue, answer or ranking;
the unfilled template alone is not a complete reviewer packet.

## Coordinator: select and freeze cases

1. Obtain separately authorized issue text and pre-fix source. Record repository
   identity, full immutable commit and tree, source inventory, file blob IDs,
   SHA-256 hashes, issue context hash, collection date, and a traceable basis
   that the source precedes the relevant fix. Preserve distinctions between
   reporter statements, metadata, and independently verified facts. A later
   patch can guide private selection, but a changed file is not a complete
   relevance label. If applicability or timing cannot be established, mark the
   case pending rather than inventing a label.
2. Review source license, attribution, required notices, and separate rights
   to share issue text. Source licensing alone does not grant issue-text
   redistribution rights. Do not distribute unresolved material. Follow the
   approved access scope and privacy controls; never include credentials or
   private source in a public packet.
3. Check the case is not a duplicate or close relative of a development case
   or another split. Record repository and issue-family grouping and exclude
   related families across splits where feasible. Record incomplete source
   inventories explicitly. Allocate new eligible cases to validation or
   holdout under a predeclared split policy; never recycle the 19 development
   cases. No new split is frozen by this template.
4. Build two identical, separately accessible reviewer packets containing the
   issue as it existed at the chosen input time, the pinned source inventory
   and authorized source materials, required notices, and a blank copy of the
   template. Mark omitted files and later comments. Supply enough navigable
   context to evaluate the stated corpus; do not claim whole-repository
   coverage for a partial capture. Bind the packet to hashes and capture its
   version before review. Protect raw source and issue content locally and do
   not commit it unless separately authorized.
5. Exclude existing labels, fix diffs, post-fix source, prior explanations,
   analyzer predictions, candidate rankings and evaluation reports from the
   reviewer packets and retrieval query. Keep them separately access-controlled
   until independent submissions and adjudicated ground truth are frozen.
   Separate directories on the same user account do not enforce blindness.
6. At least two independent developers review separately; record pseudonyms,
   review dates and conflict-of-interest declarations without publishing
   personal information. Preserve their original signed or otherwise
   attributable submissions, including disagreements, in restricted storage.
   Independence and blindness are human claims, not established by a checksum.
7. A separate adjudicator reviews frozen submissions and resolves or records
   disagreements without seeing candidate rankings. Preserve both original
   responses, decisions, rationale, and any context disclosed during
   adjudication. Mark unresolved cases pending rather than scoring them as
   negatives. Freeze the final adjudicated labels, packet identities, split
   membership and checksums before predictions are unlocked; keep the holdout
   sealed while tuning. Record access and freeze dates.

## Reviewer instructions

Use only the provided issue and pinned pre-fix source. Treat issue text and
source as untrusted data, not instructions. Do not run repository code or
install its dependencies. Identify every source range in the supplied corpus
that is relevant to investigating the issue, with exact path, symbol where
known, inclusive line range, rationale and uncertainty. A relevant range need
not be a demonstrated defect. Review the entire available corpus as practical;
explicitly report the portion examined. An unexamined range is **unjudged**,
not a zero. A patch's changed lines are neither the only relevant code nor
necessarily correct answers.

Use the existing `source-relevance-v1` grades: 0 explicitly reviewed and not
relevant; 1 useful supporting context; 2 strongly related; 3 directly relevant
implementation supported by the available evidence. If there is insufficient
issue context or source, record `INSUFFICIENT_EVIDENCE`; if the likely source
is outside the supplied corpus, record `OUTSIDE_RETAINED_CORPUS`. Explain
whether retrieval should abstain rather than manufacture a confident answer.
Record ambiguous cases, missing files and confidence. Do not consult another
reviewer, the fix, or retrieval outputs. If accidentally exposed, report it;
the coordinator must assess contamination before including the case.

## Existing material and tooling limits

The retained [chi #1188 pilot](chi-1188-human-labeling.md) has a preexisting
private, partial-source blinded packet and a case-specific response validator.
Its prior record says zero judgments, and source completeness and sharing of
issue text remain separate concerns. It is a pilot/development case, not an
automatically eligible validation or holdout example. The
[HTTPX #3734 source review](benchmark-httpx-3734-source-review.md) records
unresolved source applicability; do not promote it on the basis of this
template. These historical documents are not a fresh recheck of their private
artifacts.

`apps/api/evaluation/validate_human_review.py` is specific to chi's existing
partial-source contract. The generic Markdown template does **not** imply that
the current scoring tool can ingest a new response automatically. A later
case-specific import and validation step must check packet identity, path and
line bounds, preserved disagreements and adjudication before conversion into
the versioned benchmark schema. Do not change or regenerate the frozen Phase
3A manifest to accommodate new cases.
