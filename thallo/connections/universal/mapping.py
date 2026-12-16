# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Allowlisted field maps and formula-safe CSV round trips for universal connectors."""
from __future__ import annotations

import csv
import io
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

MAX_BYTES = 1_048_576
MAX_ROWS = 5_000
MAX_CELL = 16_384

# These are record fields only. Workflow authority, credentials, tenant selectors,
# and transport destinations are intentionally outside the mapping vocabulary.
SAFE_FIELDS = frozenset({
    "external_id", "name", "email", "phone", "company", "lifecycle_stage", "source",
    "created_at", "updated_at", "amount", "currency",
})
_HEADER = re.compile(r"[A-Za-z][A-Za-z0-9 _.-]{0,63}\Z", re.ASCII)
_FORMULA_START = ("=", "+", "-", "@", "＝", "＋", "－", "＠")
_FORBIDDEN_SOURCE_TOKENS = frozenset({
    "access", "api", "approval", "budget", "consent", "credential", "destination", "endpoint", "key",
    "password", "passwd", "secret", "signing", "spend", "tenant", "token", "uri", "url", "webhook",
})


class CsvRefused(ValueError):
    """The CSV is malformed, unsafe, oversized, or incompatible with its map."""


@dataclass(frozen=True)
class FieldMapping:
    source: str
    target: str


@dataclass(frozen=True)
class SafeMapping:
    """An explicit source-header to canonical-field mapping."""

    fields: tuple[FieldMapping, ...]

    def __post_init__(self) -> None:
        if not self.fields:
            raise ValueError("a field mapping cannot be empty")
        sources: set[str] = set()
        targets: set[str] = set()
        for field in self.fields:
            if (not isinstance(field, FieldMapping) or not isinstance(field.source, str)
                    or not _HEADER.fullmatch(field.source)):
                raise ValueError("source headers must be simple column names")
            source_tokens = set(re.findall(r"[a-z0-9]+", field.source.lower()))
            if source_tokens & _FORBIDDEN_SOURCE_TOKENS:
                raise ValueError("authority, secret, and transport fields cannot be mapped")
            if field.target not in SAFE_FIELDS:
                raise ValueError(f"unsupported target field: {field.target}")
            if field.source in sources:
                raise ValueError(f"source header is mapped more than once: {field.source}")
            if field.target in targets:
                raise ValueError(f"target field is mapped more than once: {field.target}")
            sources.add(field.source)
            targets.add(field.target)

    @classmethod
    def build(cls, fields: Mapping[str, str]) -> SafeMapping:
        pairs: list[FieldMapping] = []
        for source, target in fields.items():
            pairs.append(FieldMapping(source, target))
        return cls(tuple(pairs))

    @property
    def headers(self) -> tuple[str, ...]:
        return tuple(field.source for field in self.fields)

    def targets(self) -> dict[str, str]:
        return {field.source: field.target for field in self.fields}


def _dangerous(value: str) -> bool:
    return value.lstrip()[:1] in _FORMULA_START


def _encode_cell(value: Any) -> str:
    text = "" if value is None else str(value)
    if len(text) > MAX_CELL:
        raise CsvRefused("a cell is too long")
    if text.startswith("'") or _dangerous(text):
        return "'" + text
    return text


def _decode_cell(value: str) -> str:
    if value.startswith("''"):
        return value[1:]
    if value.startswith("'") and _dangerous(value[1:]):
        return value[1:]
    return value


def import_csv(data: bytes, mapping: SafeMapping) -> list[dict[str, str]]:
    """Parse all rows or refuse the whole file. Imported cells remain untrusted strings."""
    if len(data) > MAX_BYTES:
        raise CsvRefused("the file is over 1 MB")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise CsvRefused("the file is not UTF-8 text") from None
    if "\x00" in text:
        raise CsvRefused("the file is not plain text")
    try:
        reader = csv.reader(io.StringIO(text, newline=""), strict=True)
        headers = next(reader, [])
        if not headers or len(headers) != len(set(headers)) or tuple(headers) != mapping.headers:
            raise CsvRefused("CSV headers must exactly match the configured source fields and order")
        output: list[dict[str, str]] = []
        targets = mapping.targets()
        for line, row in enumerate(reader, start=2):
            if not row:
                continue
            if len(output) >= MAX_ROWS:
                raise CsvRefused(f"the file has more than {MAX_ROWS} rows")
            if len(row) != len(headers):
                raise CsvRefused(f"row {line} has the wrong number of columns")
            if any(len(cell) > MAX_CELL for cell in row):
                raise CsvRefused(f"row {line} contains a cell that is too long")
            output.append({targets[header]: _decode_cell(cell) for header, cell in zip(headers, row, strict=True)})
        return output
    except csv.Error:
        raise CsvRefused("the file is not well-formed CSV") from None


def export_csv(rows: Sequence[Mapping[str, Any]], mapping: SafeMapping) -> bytes:
    """Export canonical records using the exact configured headers, with spreadsheet safety."""
    if len(rows) > MAX_ROWS:
        raise CsvRefused(f"the export has more than {MAX_ROWS} rows")
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(mapping.headers)
    for row in rows:
        unknown = set(row) - SAFE_FIELDS
        if unknown:
            raise CsvRefused("a record contains fields outside the safe field vocabulary")
        writer.writerow([_encode_cell(row.get(field.target)) for field in mapping.fields])
    data = buf.getvalue().encode("utf-8")
    if len(data) > MAX_BYTES:
        raise CsvRefused("the export is over 1 MB")
    return data


__all__ = ["MAX_BYTES", "MAX_CELL", "MAX_ROWS", "SAFE_FIELDS", "CsvRefused", "FieldMapping", "SafeMapping",
           "export_csv", "import_csv"]
