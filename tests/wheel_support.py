"""Wheel fixtures with a PEP 427 file manifest."""

import base64
import csv
import hashlib
import io
from pathlib import Path
from zipfile import ZipFile


def write_record(
    wheel: ZipFile, dist_info: str, *, hash_algorithm: str = "sha256"
) -> None:
    record = f"{dist_info}/RECORD"
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    for member in wheel.infolist():
        if member.is_dir() or member.filename in {f"{record}.jws", f"{record}.p7s"}:
            continue
        data = wheel.read(member)
        digest = base64.urlsafe_b64encode(
            hashlib.new(hash_algorithm, data).digest()
        ).rstrip(b"=")
        writer.writerow(
            (member.filename, f"{hash_algorithm}={digest.decode('ascii')}", len(data))
        )
    writer.writerow((record, "", ""))
    wheel.writestr(record, output.getvalue())


def library_wheel(
    root: Path,
    *,
    tag: str = "py3-none-any",
    files: dict[str, str] | None = None,
    record: bytes | None = None,
    hash_algorithm: str = "sha256",
) -> Path:
    info = "sample_lib-1.0.dist-info"
    path = root / f"sample_lib-1.0-{tag}.whl"
    with ZipFile(path, "w") as wheel:
        wheel.writestr(
            f"{info}/METADATA",
            "Metadata-Version: 2.1\nName: sample-lib\nVersion: 1.0\n"
            "Keywords: auto-mas-library\nRequires-Dist: auto-mas-core>=0.1.0\n",
        )
        wheel.writestr(
            f"{info}/WHEEL", f"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: {tag}\n"
        )
        for name, data in (
            {"sample_lib/__init__.py": ""} if files is None else files
        ).items():
            wheel.writestr(name, data)
        if record is None:
            write_record(wheel, info, hash_algorithm=hash_algorithm)
        else:
            wheel.writestr(f"{info}/RECORD", record)
    return path
