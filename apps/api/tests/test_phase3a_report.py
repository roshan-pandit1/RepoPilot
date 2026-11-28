"""Contract tests use a fabricated capture, never a measured retrieval run."""
import copy
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from app.modules.ingestion.citations import github_citation
from app.modules.investigation.query_builder import build_queries_for_version
from evaluation import phase3a_report


@pytest.fixture
def capture():
    data = json.loads(phase3a_report.MANIFEST.read_text(encoding="utf-8"))
    source = data["source"]
    records = []
    for index, case in enumerate(data["cases"]):
        issue = case["issue"]
        queries = build_queries_for_version("terms-v2", issue["title"], issue["description"][:4000], [], 3)
        items = []
        if index == 0:
            label = case["labels"][0]
            item = {"rank": 1, "chunk_id": "fixture", "path": label["path"],
                    "symbol": label["symbol"], "start_line": label["start_line"],
                    "end_line": label["end_line"], "commit_sha": source["commit"],
                    "citation_valid": True}
            item["url"] = github_citation(source["repository"], source["commit"], item["path"],
                                          item["start_line"], item["end_line"])
            items.append(item)
        records.append({"id": case["case_id"], "queries": [
            {"id": q.id, "sha256": hashlib.sha256(q.text.encode()).hexdigest()} for q in queries],
            "items": items, "retrieval_status": "ready" if items else "no_matches" if queries
            else "no_usable_queries", "latency_ms": 1.0})
    root = Path(__file__).resolve().parents[3]
    files = ("app/modules/investigation/query_builder.py", "app/modules/investigation/retrieval.py",
             "app/modules/investigation/ranking.py", "app/modules/ingestion/keyword_search.py",
             "app/modules/ingestion/code_chunking.py")
    return {"version": "phase3a-terms-v2-capture-v1", "dataset_sha256": data["source_fixture"]["sha256"],
        "dataset_split": "development", "source_commit": source["commit"], "source_tree_sha": source["tree"],
        "repository": source["repository"], "configuration": {"query_version": "terms-v2", "query_limit": 3,
            "per_query_limit": 10, "evidence_limit": 20, "statement_timeout_seconds": 3},
        "cases": records, "citation_checks": {"valid": 1, "invalid": 0},
        "implementation_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip(),
        "implementation_sha256": {name: hashlib.sha256((root / "apps/api" / name).read_bytes()).hexdigest()
                                  for name in files},
        "snapshot_files": 1, "snapshot_chunks": 1, "label_provenance": "developer-authored; in-sample"}


def encode(value):
    return json.dumps(value, sort_keys=True).encode()


def test_mock_capture_scores_known_labels_with_provenance_and_no_independence_claim(capture):
    report = phase3a_report.evaluate(encode(capture))
    assert report["independent_labels"] == report["heldout_cases"] == 0
    assert report["metrics"]["cases"] == len(capture["cases"])
    assert report["all_returned_citations"] == {"valid": 1, "invalid": 0}
    assert report["cases"][0]["recall"]["1"] == 1
    assert report["cases"][0]["actual_abstention"] is None


@pytest.mark.parametrize("field", ["source_commit", "source_tree_sha", "repository", "dataset_sha256", "dataset_split"])
def test_wrong_frozen_source_provenance_is_rejected(capture, field):
    capture[field] = "incorrect"
    with pytest.raises(ValueError, match="capture_provenance_mismatch"):
        phase3a_report.evaluate(encode(capture))


@pytest.mark.parametrize("change", ["missing", "duplicate", "unknown"])
def test_wrong_case_set_is_rejected(capture, change):
    if change == "missing":
        capture["cases"].pop()
    elif change == "duplicate":
        capture["cases"][-1] = copy.deepcopy(capture["cases"][0])
    else:
        capture["cases"][0]["id"] = "not-a-frozen-case"
    with pytest.raises(ValueError, match="capture_case_set_mismatch"):
        phase3a_report.evaluate(encode(capture))


def test_wrong_query_hash_is_rejected(capture):
    capture["cases"][0]["queries"][0]["sha256"] = "0" * 64
    with pytest.raises(ValueError, match="capture_query_mismatch"):
        phase3a_report.evaluate(encode(capture))


@pytest.mark.parametrize("change", ["url", "commit_sha", "citation_valid"])
def test_incorrect_citation_is_rejected(capture, change):
    capture["cases"][0]["items"][0][change] = "incorrect" if change != "citation_valid" else False
    with pytest.raises(ValueError, match="capture_citation_mismatch"):
        phase3a_report.evaluate(encode(capture))


def test_output_path_is_never_overwritten(capture, tmp_path, monkeypatch):
    source = tmp_path / "capture.json"
    output = tmp_path / "output.json"
    source.write_bytes(encode(capture))
    output.write_bytes(b"existing user data")
    monkeypatch.setattr(sys, "argv", ["phase3a_report", str(source), str(output)])
    with pytest.raises(FileExistsError):
        phase3a_report.main()
    assert output.read_bytes() == b"existing user data"


def test_implementation_hash_mismatch_is_rejected(capture):
    path = next(iter(capture["implementation_sha256"]))
    capture["implementation_sha256"][path] = "0" * 64
    with pytest.raises(ValueError, match="implementation"):
        phase3a_report.evaluate(encode(capture))


@pytest.mark.parametrize("change", ["nonexistent_path", "out_of_range"])
def test_valid_url_must_still_match_pinned_source(capture, change):
    item = capture["cases"][0]["items"][0]
    if change == "nonexistent_path":
        item["path"] = "not-a-real-source-file.py"
    else:
        item["start_line"] = item["end_line"] = 1_000_000
    item["url"] = github_citation(capture["repository"], capture["source_commit"], item["path"],
                                  item["start_line"], item["end_line"])
    with pytest.raises(ValueError, match="citation|source"):
        phase3a_report.evaluate(encode(capture))
