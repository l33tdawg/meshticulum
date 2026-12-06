# SPDX-License-Identifier: Apache-2.0
"""Normalize wheel ZIP metadata without changing member bytes or file modes."""
import argparse
import base64
import csv
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import tempfile
import zipfile


MIN_EPOCH = 315532800       # 1980-01-01T00:00:00Z, ZIP's earliest timestamp
MAX_EPOCH = 4354819199      # 2107-12-31T23:59:59Z, ZIP's latest representable range


def _safe_name(name):
    if not name or '\\' in name:
        raise ValueError('unsafe_archive_path')
    path = PurePosixPath(name)
    if path.is_absolute() or '..' in path.parts or not path.parts:
        raise ValueError('unsafe_archive_path')
    return str(path)


def _record_digest(raw):
    digest = base64.urlsafe_b64encode(hashlib.sha256(raw).digest()).rstrip(b'=')
    return 'sha256=' + digest.decode('ascii')


def _validated_members(archive):
    members = archive.infolist()
    names = set()
    files = {}
    for info in members:
        name = _safe_name(info.filename)
        if name in names:
            raise ValueError('duplicate_archive_path')
        names.add(name)
        if info.is_dir():
            raise ValueError('unsupported_directory_member')
        if info.flag_bits & 0x1:
            raise ValueError('encrypted_archive_member')
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise ValueError('unsupported_compression')
        if (info.external_attr >> 16) & 0o170000 == 0o120000:
            raise ValueError('unsupported_symlink')
        files[name] = archive.read(info)
    return members, files


def _validate_record(files):
    records = [name for name in files if name.endswith('.dist-info/RECORD')]
    if len(records) != 1:
        raise ValueError('wheel_record_missing_or_ambiguous')
    record_name = records[0]
    rows = list(csv.reader(io.StringIO(files[record_name].decode('utf-8'))))
    listed = set()
    for row in rows:
        if len(row) != 3:
            raise ValueError('wheel_record_malformed')
        name, digest, size = row
        _safe_name(name)
        if name in listed:
            raise ValueError('wheel_record_duplicate_path')
        listed.add(name)
        if name == record_name:
            if digest or size:
                raise ValueError('wheel_record_self_entry_invalid')
            continue
        if name not in files:
            raise ValueError('wheel_record_missing_member')
        if digest != _record_digest(files[name]):
            raise ValueError('wheel_record_digest_mismatch')
        if size != str(len(files[name])):
            raise ValueError('wheel_record_size_mismatch')
    expected = set(files)
    if listed != expected:
        raise ValueError('wheel_record_member_set_mismatch')
    rows.sort(key=lambda row: row[0])
    buffer = io.StringIO()
    csv.writer(buffer, lineterminator='\n').writerows(rows)
    return record_name, buffer.getvalue().encode('utf-8')


def _zip_info(name, source, epoch):
    instant = datetime.fromtimestamp(epoch, timezone.utc)
    zip_time = (
        instant.year,
        instant.month,
        instant.day,
        instant.hour,
        instant.minute,
        instant.second - (instant.second % 2),
    )
    target = zipfile.ZipInfo(name, date_time=zip_time)
    target.compress_type = source.compress_type
    target.external_attr = source.external_attr
    target.internal_attr = 0
    target.create_system = 3
    target.create_version = 20
    target.extract_version = 20
    target.extra = b''
    target.comment = b''
    return target


def normalize(source, destination, epoch):
    source, destination = Path(source), Path(destination)
    if not MIN_EPOCH <= epoch <= MAX_EPOCH:
        raise ValueError('source_date_epoch_out_of_range')
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)

    with zipfile.ZipFile(source) as incoming:
        members, files = _validated_members(incoming)
        record_name, canonical_record = _validate_record(files)
        canonical_files = dict(files)
        canonical_files[record_name] = canonical_record
        fd, temporary = tempfile.mkstemp(prefix='.wheel-', dir=destination.parent)
        try:
            with os.fdopen(fd, 'wb') as raw:
                with zipfile.ZipFile(raw, 'w', allowZip64=True) as outgoing:
                    by_name = {info.filename: info for info in members}
                    for name in sorted(canonical_files):
                        outgoing.writestr(
                            _zip_info(name, by_name[name], epoch),
                            canonical_files[name],
                        )
                raw.flush()
                os.fsync(raw.fileno())

            with zipfile.ZipFile(temporary) as check:
                _, normalized_files = _validated_members(check)
                if normalized_files != canonical_files:
                    raise ValueError('normalized_wheel_content_changed')
            # Publish only the complete local file and refuse an existing path.
            os.link(temporary, destination)
        finally:
            os.unlink(temporary)
    return {
        'source_date_epoch': epoch,
        'members': len(members),
        'source_sha256': hashlib.sha256(source.read_bytes()).hexdigest(),
        'normalized_sha256': hashlib.sha256(destination.read_bytes()).hexdigest(),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('destination', type=Path)
    parser.add_argument('--source-date-epoch', required=True, type=int)
    args = parser.parse_args()
    print(json.dumps(
        normalize(args.source, args.destination, args.source_date_epoch),
        sort_keys=True,
    ))


if __name__ == '__main__':
    main()
