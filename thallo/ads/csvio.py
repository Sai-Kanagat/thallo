# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Spend CSV in, safe CSV out. A file is untrusted: it is parsed whole and refused whole, errors name a
line and a column and never quote a cell, and nothing in it can name a budget, a state or a new campaign.

Header, exactly (any order): date, campaign_id, currency, spend, impressions, clicks. The last two
columns may be empty or left out; a missing number stays missing, never zero."""
from __future__ import annotations

import csv
import hashlib
import io
import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

MAX_BYTES = 1024 * 1024
MAX_ROWS = 5000
MAX_CELL = 120
MAX_AGE = timedelta(days=730)
REQUIRED = frozenset({"date", "campaign_id", "currency", "spend"})
OPTIONAL = frozenset({"impressions", "clicks"})
_ID = re.compile(r"[A-Za-z0-9_:-]{1,64}", re.A)
_MONEY = re.compile(r"[0-9]{1,8}(\.[0-9]{1,4})?", re.A)
_COUNT = re.compile(r"[0-9]{1,12}", re.A)
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", re.A)


class CsvRefused(ValueError):
    pass


@dataclass(frozen=True)
class SpendRow:
    day: date
    campaign_external_id: str
    spend: Decimal
    impressions: int | None
    clicks: int | None


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def parse_cells(raw: dict[str, Any], *, currency: str, today: date, where: str) -> SpendRow:
    """One row, from a file or a platform pull. Same rules for both."""
    def bad(column: str) -> CsvRefused:
        return CsvRefused(f"{where}: {column} is not valid")

    cells = {k: "" if v is None else str(v).strip() for k, v in raw.items()}
    if any(len(v) > MAX_CELL for v in cells.values()):
        raise CsvRefused(f"{where}: a cell is too long")
    if not _DATE.fullmatch(cells.get("date", "")):
        raise bad("date")
    try:
        day = date.fromisoformat(cells["date"])
    except ValueError:
        raise bad("date") from None
    if day > today or day < today - MAX_AGE:
        raise CsvRefused(f"{where}: the date is in the future or over two years old")
    if not _ID.fullmatch(cells.get("campaign_id", "")):
        raise bad("campaign_id")
    if cells.get("currency", "") != currency:
        raise CsvRefused(f"{where}: currency must be {currency}")
    if not _MONEY.fullmatch(cells.get("spend", "")):
        raise bad("spend")
    counts: list[int | None] = []
    for column in ("impressions", "clicks"):
        text = cells.get(column, "")
        if text and not _COUNT.fullmatch(text):
            raise bad(column)
        counts.append(int(text) if text else None)
    return SpendRow(day, cells["campaign_id"], Decimal(cells["spend"]), counts[0], counts[1])


def check_unique(rows: list[SpendRow]) -> None:
    if len({(r.day, r.campaign_external_id) for r in rows}) != len(rows):
        raise CsvRefused("a campaign appears twice on the same day")


def parse_spend(data: bytes, *, currency: str, today: date) -> list[SpendRow]:
    if len(data) > MAX_BYTES:
        raise CsvRefused("the file is over 1 MB")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise CsvRefused("the file is not UTF-8 text") from None
    if "\x00" in text:
        raise CsvRefused("the file is not plain text")
    out: list[SpendRow] = []
    try:
        reader = csv.reader(io.StringIO(text, newline=""), strict=True)
        header = [h.strip().lower() for h in next(reader, [])]
        if len(set(header)) != len(header) or not set(header) >= REQUIRED or set(header) - REQUIRED - OPTIONAL:
            raise CsvRefused("the header must be date, campaign_id, currency, spend, and if known impressions, clicks")
        for n, cells in enumerate(reader, start=2):
            if not cells:
                continue
            if len(out) >= MAX_ROWS:
                raise CsvRefused(f"the file has more than {MAX_ROWS} rows")
            if len(cells) != len(header):
                raise CsvRefused(f"row {n}: wrong number of columns")
            out.append(parse_cells(dict(zip(header, cells, strict=True)), currency=currency, today=today,
                                   where=f"row {n}"))
    except csv.Error:
        raise CsvRefused("the file is not well-formed CSV") from None
    if not out:
        raise CsvRefused("the file has no rows")
    check_unique(out)
    return out


def safe_cell(value: Any) -> str:
    """No spreadsheet reads an exported cell as a formula, leading spaces included."""
    text = "" if value is None else str(value)
    text = re.sub(r"[\x00-\x1f\x7f]", " ", text)
    return "'" + text if text.lstrip()[:1] in ("=", "+", "-", "@", "＝", "＋", "－", "＠") else text


def write_csv(header: list[str], rows: list[list[Any]]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(header)
    for row in rows:
        w.writerow([safe_cell(v) for v in row])
    return buf.getvalue()


__all__ = ["MAX_BYTES", "MAX_ROWS", "CsvRefused", "SpendRow", "check_unique", "digest", "parse_cells", "parse_spend",
           "safe_cell", "write_csv"]
