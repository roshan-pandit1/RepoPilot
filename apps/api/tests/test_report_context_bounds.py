"""The total input budget stays bounded even for malformed source excerpts."""
from app.modules.investigation.report_model import (
    MAX_TEXT_BYTES, _bounded, build_package, sanitize_source,
)


def test_negative_or_exhausted_excerpt_budget_does_not_return_source():
    assert _bounded('source data', -1) == ''
    assert sanitize_source('def broken(', 0) == ''
    assert len(sanitize_source('def broken(', 3).encode()) <= 3


def test_bounded_projection_with_late_malformed_source():
    long_source = 'value = 1\n' * 200
    rows = [dict(chunk_id=f'{i:08d}-0000-4000-8000-000000000000', path=f'file{i}.py',
                 symbol=None, start_line=1, end_line=200, citation='local',
                 source_text=('def broken(' if i == 6 else long_source)) for i in range(8)]
    context = {'title': 't ' * 250, 'body': 'b ' * 1250,
               'labels': ['label ' * 20] * 10,
               'comments': [{'body': 'comment ' * 70}] * 3}
    result = build_package(investigation_id='job', repository_id=1, issue_id=2, issue_number=3,
        context=context, snapshot_id='snapshot', commit_sha='a' * 40, evidence=rows)
    total = sum(len(value.encode()) for value in
        [result.title, result.body, *result.labels, *result.comments,
         *(item.excerpt for item in result.evidence)])
    assert total <= MAX_TEXT_BYTES
    assert result.truncated
