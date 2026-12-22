"""Bounded native file input. Hub never renders, extracts or executes these documents."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

DOCUMENT_TYPES = {
    ".pdf": "application/pdf",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
EXTENSIONS = {
    **{v: k for k, v in DOCUMENT_TYPES.items()},
    "image/jpeg": ".jpg",
    "image/png": ".png",
}


def document_type(name: str, mime: str) -> str | None:
    expected = DOCUMENT_TYPES.get(Path(name).suffix.casefold())
    return expected if mime in ("", "application/octet-stream", expected) else None


def matches(data: bytes, mime: str) -> bool:
    if mime == "image/jpeg":
        return data.startswith(b"\xff\xd8\xff")
    if mime == "image/png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if mime == "application/pdf":
        return data.startswith(b"%PDF-") and b"%%EOF" in data[-1024:]
    if mime != DOCUMENT_TYPES[".xlsx"] or not data.startswith(b"PK\x03\x04"):
        return False
    # Bound central directory work before ZipFile allocates its member list.
    if data.count(b"PK\x01\x02") > 2048:
        return False
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = set()
            size = 0
            for entry in archive.infolist():
                name = entry.filename
                size += entry.file_size
                if (
                    name in names
                    or name.startswith("/")
                    or "\\" in name
                    or ".." in name.split("/")
                    or ":" in name
                    or name != entry.orig_filename
                    or entry.flag_bits & 1
                    or entry.compress_type not in {zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED}
                    or name.lower().endswith(".bin")
                    or name.lower().startswith(("xl/externallinks/", "xl/macrosheets/"))
                    or size > 64 * 1024 * 1024
                    or len(names) >= 2048
                ):
                    return False
                names.add(name)
            return {"[Content_Types].xml", "xl/workbook.xml"}.issubset(names) and any(
                n.startswith("xl/worksheets/") and n.endswith(".xml") for n in names
            )
    except (ValueError, zipfile.BadZipFile, NotImplementedError, OverflowError, OSError):
        return False
