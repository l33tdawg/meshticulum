# SPDX-License-Identifier: Apache-2.0
"""Wheel metadata repeatability and content-preservation controls."""
import base64
import csv
import hashlib
import importlib.util
import io
from pathlib import Path
import zipfile

import pytest


SPEC = importlib.util.spec_from_file_location(
    'normalize_wheel',
    Path(__file__).resolve().parents[1] / 'tools/normalize_wheel.py',
)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def digest(raw):
    encoded = base64.urlsafe_b64encode(hashlib.sha256(raw).digest()).rstrip(b'=')
    return 'sha256=' + encoded.decode('ascii')


def wheel(path, entries, stamp, record_bytes=None):
    record = 'demo-1.0.dist-info/RECORD'
    if record_bytes is None:
        rows = [(name, digest(data), str(len(data))) for name, data, _ in entries]
        rows.append((record, '', ''))
        buffer = io.StringIO()
        csv.writer(buffer, lineterminator='\n').writerows(rows)
        record_bytes = buffer.getvalue().encode()
    complete = list(entries) + [(record, record_bytes, 0o644)]
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, data, mode in complete:
            info = zipfile.ZipInfo(name, date_time=stamp)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = mode << 16
            archive.writestr(info, data)


def contents(path):
    with zipfile.ZipFile(path) as archive:
        return {
            info.filename: (archive.read(info), info.external_attr >> 16)
            for info in archive.infolist()
        }


def test_repeated_wheels_normalize_to_identical_content_and_bytes(tmp_path):
    entries = [
        ('demo/tool.py', b'print(1)\n', 0o755),
        ('demo/LICENSE', b'license bytes', 0o644),
        ('demo/NOTICE', b'notice bytes', 0o644),
    ]
    first, second = tmp_path / 'first.whl', tmp_path / 'second.whl'
    wheel(first, entries, (2026, 1, 2, 3, 4, 6))
    wheel(second, list(reversed(entries)), (2030, 5, 6, 7, 8, 10))
    originals = first.read_bytes(), second.read_bytes()
    assert originals[0] != originals[1]

    one, two = tmp_path / 'one.whl', tmp_path / 'two.whl'
    MODULE.normalize(first, one, 1796520131)
    MODULE.normalize(second, two, 1796520131)

    record = 'demo-1.0.dist-info/RECORD'
    original_first = contents(first)
    original_second = contents(second)
    normalized = contents(one)
    assert one.read_bytes() == two.read_bytes()
    assert {
        name: value for name, value in normalized.items() if name != record
    } == {
        name: value for name, value in original_first.items() if name != record
    } == {
        name: value for name, value in original_second.items() if name != record
    }
    assert [info.filename for info in zipfile.ZipFile(one).infolist()] == sorted(
        normalized
    )
    assert (first.read_bytes(), second.read_bytes()) == originals


@pytest.mark.parametrize('names,reason', [
    (['demo/LICENSE', 'demo/LICENSE'], 'duplicate_archive_path'),
    (['demo/LICENSE', '../outside'], 'unsafe_archive_path'),
])
def test_invalid_archive_creates_no_reviewable_output(tmp_path, names, reason):
    source, result = tmp_path / 'bad.whl', tmp_path / 'result.whl'
    entries = [(name, b'x', 0o644) for name in names]
    if reason == 'duplicate_archive_path':
        with pytest.warns(UserWarning, match='Duplicate name'):
            wheel(source, entries, (2026, 1, 2, 3, 4, 6))
    else:
        wheel(source, entries, (2026, 1, 2, 3, 4, 6))
    with pytest.raises(ValueError, match=reason):
        MODULE.normalize(source, result, 1796520131)
    assert not result.exists()
    assert not list(tmp_path.glob('.wheel-*'))


def test_record_mismatch_is_refused(tmp_path):
    source, result = tmp_path / 'bad.whl', tmp_path / 'result.whl'
    record = 'demo-1.0.dist-info/RECORD'
    bad_record = f'demo/data,sha256=wrong,7\n{record},,\n'.encode()
    wheel(
        source,
        [('demo/data', b'correct', 0o644)],
        (2026, 1, 2, 3, 4, 6),
        record_bytes=bad_record,
    )
    with pytest.raises(ValueError, match='wheel_record_digest_mismatch'):
        MODULE.normalize(source, result, 1796520131)
    assert not result.exists()


def test_existing_output_and_input_are_never_overwritten(tmp_path):
    source, result = tmp_path / 'source.whl', tmp_path / 'result.whl'
    wheel(source, [('demo/LICENSE', b'license', 0o644)], (2026, 1, 2, 3, 4, 6))
    before = source.read_bytes()
    result.write_bytes(b'prior artifact')
    with pytest.raises(FileExistsError):
        MODULE.normalize(source, result, 1796520131)
    assert result.read_bytes() == b'prior artifact'
    assert source.read_bytes() == before
