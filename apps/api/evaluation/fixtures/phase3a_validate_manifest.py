"""Validate the frozen development manifest and its explicit empty splits.

Run from any directory: ``python3 path/to/phase3a_validate_manifest.py``.
This checks fixture consistency; it cannot establish human independence, full
judgment coverage, or whether related issues exist in an external dataset.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
EVALUATION = HERE.parent
MANIFEST = HERE / "phase3a-development-v1.json"
SPLITS = HERE / "phase3a-splits-v1.json"
CHECKSUMS = HERE / "phase3a-v1.sha256"
REVIEW_QUEUE = HERE / "phase3a-review-queue-v1.json"
REVIEW_CHECKSUM = HERE / "phase3a-review-queue-v1.sha256"
EXPECTED_CHECKSUMS = {
    "phase3a-development-v1.json": "848b40ccc78e8321f081690956f0249651d78a7ca1300d0c62560a1b1d9f4a00",
    "phase3a-splits-v1.json": "ede4bc63a9fc958f4f49f1ede5fe7f8d338129692a6bcae36a3cccd3eda5b71c",
}
EXPECTED_QUEUE_SHA256 = "d1e54f49d60a56b6fd849bb37c95579b3a410096e113ac6067ab22420b44bed5"


def require(condition: bool, error: str) -> None:
    if not condition:
        raise ValueError(error)


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def validate() -> dict:
    checks = {}
    for line in CHECKSUMS.read_text(encoding="utf-8").splitlines():
        expected, name = line.split("  ", 1)
        require(name not in checks and name in (MANIFEST.name, SPLITS.name), "unknown_checksum")
        checks[name] = expected
    require(checks == EXPECTED_CHECKSUMS, "unexpected_checksum_manifest")
    require(all(digest(HERE / name) == value for name, value in checks.items()), "checksum_mismatch")
    dataset = json.loads(MANIFEST.read_text(encoding="utf-8"))
    splits = json.loads(SPLITS.read_text(encoding="utf-8"))
    require(dataset["version"] == "phase3a-retrieval-development-v1", "dataset_version")
    require(splits["version"] == "phase3a-splits-v1", "split_version")
    require(dataset["dataset_id"] == splits["dataset_id"], "dataset_identity")
    require(dataset["independent_labels"] == 0, "invalid_independent_label_claim")
    require(splits["development"]["manifest"] == MANIFEST.name, "manifest_reference")
    require(splits["development"]["sha256"] == checks[MANIFEST.name], "split_manifest_digest")
    original_path = EVALUATION / "issue-report-v1.json"
    require(digest(original_path) == dataset["source_fixture"]["sha256"], "source_fixture_digest")
    original = json.loads(original_path.read_text(encoding="utf-8"))
    require(dataset["source"]["commit"] == original["commit_sha"], "source_commit")
    require(dataset["source"]["tree"] == original["source_tree_sha"], "source_tree")
    require(dataset["source"]["repository"] == original["repository"], "source_repository")

    cases = dataset["cases"]
    originals = {case["issue_id"]: case for case in original["cases"]}
    require(len(originals) == len(original["cases"]) == len(cases), "case_count")
    case_ids = [case["case_id"] for case in cases]
    require(len(set(case_ids)) == len(case_ids) and set(case_ids) == set(originals), "case_identity")
    require(splits["development"]["case_ids"] == case_ids, "development_identity")
    require(not splits["validation"]["case_ids"] and not splits["holdout"]["case_ids"],
            "unreviewed_cases_in_holdout")
    queue_digest, queue_name = REVIEW_CHECKSUM.read_text(encoding="utf-8").strip().split("  ", 1)
    require(queue_name == REVIEW_QUEUE.name and queue_digest == EXPECTED_QUEUE_SHA256
            and digest(REVIEW_QUEUE) == queue_digest,
            "review_queue_digest")
    queue = json.loads(REVIEW_QUEUE.read_text(encoding="utf-8"))
    require(set(queue) == {"version", "dataset_id", "source", "review_status", "cases"},
            "review_queue_fields")
    require(queue["review_status"] == "pending"
            and queue["version"] == "phase3a-review-queue-v1"
            and queue["dataset_id"] == dataset["dataset_id"]
            and queue["source"] == dataset["source"], "review_queue_identity")
    require(queue["cases"] == [{"case_id": case["case_id"], "issue": case["issue"],
                                "review_scope": case["review_scope"]} for case in cases],
            "review_queue_context")
    for case in cases:
        source = originals[case["case_id"]]
        require(case["split"] == "development", "case_split")
        require(case["category"] == source["category"], "case_category")
        require(case["issue"] == {"title": source["title"], "description": source["body"],
                                  "traceback": None}, "query_mismatch")
        expected = [{**label, "grade": 1} for label in source["relevance"]]
        require(case["labels"] == expected, "labels_mismatch")
        require(case["eligible_for_developer_scoring"] == source["score_retrieval"], "score_scope")
        require(case["expected_abstention"] is None, "invented_abstention")
        require(case["judgment_scope"] == "incomplete", "judgment_scope")
        require(case["label_provenance"] == "repo-developer-authored-existing-fixture",
                "label_provenance")
        require(case["label_review_status"] == "pending_independent_review", "review_status")
    return {"development": len(cases), "validation": 0, "holdout": 0,
            "developer_scored": sum(case["eligible_for_developer_scoring"] for case in cases),
            "independent_labels": 0, "manifest_sha256": checks[MANIFEST.name],
            "split_sha256": checks[SPLITS.name], "review_queue_sha256": queue_digest}


if __name__ == "__main__":
    print(json.dumps(validate(), sort_keys=True))
