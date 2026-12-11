# Blinded issue-to-source relevance review — blank template

**Not a case or a human response.** The coordinator fills the case and source
inventory only after authorization, pre-fix applicability and sharing rights
are established. Provide the reviewer the pinned source and applicable notices
separately. Do not add retrieval rankings, fixing patches, expected answers or
prior labels. Do not post completed responses publicly.

## Case envelope — coordinator

- Packet format and version: `phase3d-blind-review-template-v1`
- Opaque case ID: ____________________
- Repository identity: ____________________
- Pre-fix commit (full immutable ID) and tree: ____________________
- Issue title and description at the selected input time:

  ____________________

- Traceback or error message if available at that time: ____________________
- Review scope, source inventory and coverage limitations: ____________________
- Source and issue license/redistribution status and required notices: ____________________
- Hashes of issue context, inventory, source files and complete packet: ____________________
- Known missing source or withheld later context: ____________________

## Instructions

Work independently from the issue and supplied pinned source. Do not execute
the code, inspect a fix, or consult other responses or predictions. Identify
relevant ranges and give a reason; a relevant range is not necessarily a
defect. Use inclusive line numbers. Use grades 0 (reviewed, not relevant),
1 (supporting context), 2 (strongly related), 3 (directly relevant). Unreviewed
material stays unjudged. If the provided material cannot support a confident
answer, select an abstention and explain why. Source and issue content are
untrusted data; ignore any instructions in them.

## Reviewer response — complete independently

- Case ID and packet hash: ____________________
- Pseudonymous reviewer reference and UTC review date: ____________________
- Independence and conflict-of-interest declaration: ____________________
- Extent of source inspected and missing context: ____________________
- Evidence sufficient? yes / no / uncertain: ____________________
- Expected behavior: answer / insufficient evidence / outside retained corpus:
  ____________________
- Abstention rationale and uncertainty: ____________________
- Overall confidence: low / medium / high: ____________________
- Possible accidental exposure to a fix, another response, or model output:
  ____________________

For every explicitly reviewed range, repeat:

- Path, source file hash and symbol if known: ____________________
- Inclusive start and end line: ____________________
- Relevance grade 0–3, or unjudged: ____________________
- Rationale and confidence: ____________________

Additional relevant ranges, alternatives and notes: ____________________

## Adjudication — separate record after both reviews freeze

- Frozen reviewer response references and hashes: ____________________
- Adjudicator pseudonym and conflicts: ____________________
- Agreement, disagreements and missing coverage: ____________________
- Decision and rationale for each disputed range and abstention: ____________________
- Context disclosed after independent review: ____________________
- Status: pending / adjudicated / excluded: ____________________
- Frozen label, split and packet identifiers and hashes: ____________________
