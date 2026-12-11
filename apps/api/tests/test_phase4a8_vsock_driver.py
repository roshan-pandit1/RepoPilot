"""Small checks for the offline guest diagnostic's evidence parser."""
import sys

import pytest

from evaluation import phase4a8_vsock_driver as driver


@pytest.mark.parametrize(
    ('output', 'expected'),
    [
        (b'RP4A8_VALID=PASS\n', True),
        (b'noise\r\nRP4A8_VALID=PASS\r\nmore\r\n', True),
        (b"# print('RP4A8_VALID=PASS')\r\n", False),
        (b'RP4A8_VALID=PASS-but-not-really\n', False),
        (b'RP4A8_VALID=FAIL\n', False),
    ],
)
def test_result_marker_must_be_a_complete_guest_line(output, expected):
    assert driver._line_present(output, b'RP4A8_VALID=PASS') is expected


def test_existing_evidence_directory_is_never_reused(tmp_path, monkeypatch):
    evidence = tmp_path / 'existing'
    evidence.mkdir()
    marker = evidence / 'keep'
    marker.write_text('keep')
    monkeypatch.setattr(sys, 'argv', ['driver', '/binary', '/kernel', '/image', str(evidence)])
    with pytest.raises(FileExistsError):
        driver.main()
    assert marker.read_text() == 'keep'
