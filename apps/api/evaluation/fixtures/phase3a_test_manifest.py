"""Integrity and split-guard tests for the Phase 3A development dataset."""
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil

import pytest


@pytest.fixture
def validator(tmp_path, monkeypatch):
    source = Path(__file__).with_name("phase3a_validate_manifest.py")
    spec = importlib.util.spec_from_file_location("phase3a_validate_manifest", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    evaluation = tmp_path / "evaluation"
    fixtures = evaluation / "fixtures"
    fixtures.mkdir(parents=True)
    shutil.copy(source.parent.parent / "issue-report-v1.json", evaluation)
    for path in (module.MANIFEST, module.SPLITS, module.CHECKSUMS,
                 module.REVIEW_QUEUE, module.REVIEW_CHECKSUM):
        shutil.copy(path, fixtures)
        monkeypatch.setattr(module, {module.MANIFEST: "MANIFEST", module.SPLITS: "SPLITS",
                                    module.CHECKSUMS: "CHECKSUMS", module.REVIEW_QUEUE: "REVIEW_QUEUE",
                                    module.REVIEW_CHECKSUM: "REVIEW_CHECKSUM"}[path], fixtures / path.name)
    monkeypatch.setattr(module, "HERE", fixtures)
    monkeypatch.setattr(module, "EVALUATION", evaluation)
    return module


def rewrite_json(path, payload):
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def renew_split_checksum(module, monkeypatch):
    checksum = hashlib.sha256(module.SPLITS.read_bytes()).hexdigest()
    expected = dict(module.EXPECTED_CHECKSUMS)
    expected[module.SPLITS.name] = checksum
    monkeypatch.setattr(module, "EXPECTED_CHECKSUMS", expected)
    module.CHECKSUMS.write_text("".join(f"{value}  {key}\n" for key, value in expected.items()))


def renew_manifest_checksums(module, monkeypatch):
    manifest_hash = hashlib.sha256(module.MANIFEST.read_bytes()).hexdigest()
    splits = json.loads(module.SPLITS.read_text())
    splits["development"]["sha256"] = manifest_hash
    rewrite_json(module.SPLITS, splits)
    expected = {module.MANIFEST.name: manifest_hash,
                module.SPLITS.name: hashlib.sha256(module.SPLITS.read_bytes()).hexdigest()}
    monkeypatch.setattr(module, "EXPECTED_CHECKSUMS", expected)
    module.CHECKSUMS.write_text("".join(f"{value}  {key}\n" for key, value in expected.items()))


def test_frozen_development_manifest_is_complete_and_other_splits_are_empty(validator):
    result = validator.validate()
    assert result["development"] == 19
    assert result["developer_scored"] == 16
    assert result["validation"] == result["holdout"] == result["independent_labels"] == 0


def test_changed_query_is_rejected_by_frozen_checksum(validator):
    dataset = json.loads(validator.MANIFEST.read_text())
    dataset["cases"][0]["issue"]["title"] = "altered query"
    rewrite_json(validator.MANIFEST, dataset)
    with pytest.raises(ValueError, match="checksum_mismatch"):
        validator.validate()


def test_changed_checksum_file_does_not_redefine_frozen_dataset(validator):
    validator.CHECKSUMS.write_text("0" * 64 + "  " + validator.MANIFEST.name + "\n")
    with pytest.raises(ValueError, match="unexpected_checksum_manifest"):
        validator.validate()


def test_changed_relevance_cannot_be_disguised_as_inherited_labels(validator, monkeypatch):
    dataset = json.loads(validator.MANIFEST.read_text())
    dataset["cases"][0]["labels"][0]["start_line"] += 1
    rewrite_json(validator.MANIFEST, dataset)
    renew_manifest_checksums(validator, monkeypatch)
    with pytest.raises(ValueError, match="labels_mismatch"):
        validator.validate()


def test_duplicate_case_identity_is_rejected(validator, monkeypatch):
    dataset = json.loads(validator.MANIFEST.read_text())
    dataset["cases"][1]["case_id"] = dataset["cases"][0]["case_id"]
    rewrite_json(validator.MANIFEST, dataset)
    renew_manifest_checksums(validator, monkeypatch)
    with pytest.raises(ValueError, match="case_identity"):
        validator.validate()


def test_development_case_cannot_be_inserted_in_holdout(validator, monkeypatch):
    splits = json.loads(validator.SPLITS.read_text())
    splits["holdout"]["case_ids"] = [splits["development"]["case_ids"][0]]
    rewrite_json(validator.SPLITS, splits)
    renew_split_checksum(validator, monkeypatch)
    with pytest.raises(ValueError, match="unreviewed_cases_in_holdout"):
        validator.validate()


def test_review_queue_cannot_embed_predictions(validator, monkeypatch):
    queue = json.loads(validator.REVIEW_QUEUE.read_text())
    queue["predictions"] = ["fixture"]
    rewrite_json(validator.REVIEW_QUEUE, queue)
    checksum = hashlib.sha256(validator.REVIEW_QUEUE.read_bytes()).hexdigest()
    validator.REVIEW_CHECKSUM.write_text(f"{checksum}  {validator.REVIEW_QUEUE.name}\n")
    monkeypatch.setattr(validator, "EXPECTED_QUEUE_SHA256", checksum)
    with pytest.raises(ValueError, match="review_queue_fields"):
        validator.validate()
