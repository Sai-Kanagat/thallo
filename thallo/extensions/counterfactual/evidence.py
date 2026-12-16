# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Plain rules for what counts as public, dated evidence. No model, no clock, no network.

An item is kept only when all of these hold. They are checked here, whatever the provider was told:
- its address is https, has no login part, no query string, and a public-looking host (no address
  literal, no reserved or private suffix);
- it has a publication date that parses and is strictly before the cut-off, and is not older than WINDOW_DAYS
  before it (`fetched_at` is not a publication date and is never used for this);
- it has text, and it is not a copy of an item already kept (same address, or same text).

A sentence that names a date on or after the cut-off is removed before anything is stored. This scan is a heuristic
for ISO dates, "Month [day,] year" in English and Italian, and bare years. A year equal to the cut-off year
is dropped unless a full date beside it proves it earlier. Other date notations are not recognised.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

WINDOW_DAYS = 730
MAX_TEXT = 8000
MAX_ITEMS = 20
MIN_SENTENCE, MAX_SENTENCE = 40, 300
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_URL = re.compile(r"^https://([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+)"
                  r"(/[^\s#?@]{0,240})?$")
_RESERVED_TLD = {"local", "internal", "localhost", "lan", "home", "corp", "invalid", "test", "example", "arpa",
                 "intranet", "private"}
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MONTHS = ("january february march april may june july august september october november december "
           "gennaio febbraio marzo aprile maggio giugno luglio agosto settembre ottobre novembre dicembre").split()
_MONTH_NO = {m: (i % 12) + 1 for i, m in enumerate(_MONTHS)} | {m[:3]: (i % 12) + 1 for i, m in enumerate(_MONTHS)}
_MONTH_DATE = re.compile(r"\b(?:(\d{1,2})(?:st|nd|rd|th)?\s+)?(" + "|".join(sorted(_MONTH_NO, key=len, reverse=True))
                         + r")\.?(?:\s+(\d{1,2})(?:st|nd|rd|th)?,?)?\s+((?:19|20)\d{2})\b", re.I)
_ISO_IN_TEXT = re.compile(r"\b((?:19|20)\d{2})-(\d{2})-(\d{2})\b")
_YEAR = re.compile(r"\b(?:19|20)\d{2}\b")
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")


def clean(text: Any, limit: int) -> str:
    return _CONTROL.sub(" ", str(text)).strip()[:limit]


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def parse_url(raw: Any) -> tuple[str, str] | None:
    """(normalised address, host) for a public https address, else None."""
    if not isinstance(raw, str) or len(raw) > 300:
        return None
    m = _URL.match(raw.strip().lower())
    if m is None:
        return None
    host = m.group(1)
    labels = host.split(".")
    if labels[-1] in _RESERVED_TLD or re.fullmatch(r"[0-9.]+", host) or labels[-1].isdigit():
        return None
    path = (m.group(2) or "").rstrip("/")
    return f"https://{host}{path}", host


def parse_day(raw: Any) -> date | None:
    if isinstance(raw, date) and not hasattr(raw, "hour"):
        return raw
    if isinstance(raw, str) and _ISO_DATE.match(raw):
        try:
            return date.fromisoformat(raw)
        except ValueError:
            return None
    return None


def leaks(sentence: str, cut_off: date) -> bool:
    """True when the sentence may speak of a time on or after the cut-off."""
    proved: list[tuple[int, int]] = []  # spans of dates proved earlier
    for m in _ISO_IN_TEXT.finditer(sentence):
        try:
            if date(int(m[1]), int(m[2]), int(m[3])) >= cut_off:
                return True
        except ValueError:
            return True
        proved.append(m.span())
    for m in _MONTH_DATE.finditer(sentence):
        day_s, mon, year = m[1] or m[3], _MONTH_NO[m[2].lower()], int(m[4])
        if (year, mon) > (cut_off.year, cut_off.month):
            return True
        if (year, mon) == (cut_off.year, cut_off.month) and (not day_s or int(day_s) >= cut_off.day):
            return True
        proved.append(m.span())
    for m in _YEAR.finditer(sentence):
        y = int(m.group())
        if y > cut_off.year:
            return True
        if y == cut_off.year and not any(a <= m.start() < b for a, b in proved):
            return True
    return False


@dataclass(frozen=True)
class Kept:
    url: str
    host: str
    published_on: date
    fetched_at: str
    text: str


def screen(items: Any, cut_off: date) -> tuple[list[Kept], dict[str, int]]:
    """(kept items, a count of why the others were dropped). Oldest first, so the result never depends
    on the order a provider answered in."""
    dropped: dict[str, int] = {}

    def drop(why: str) -> None:
        dropped[why] = dropped.get(why, 0) + 1

    valid: list[Kept] = []
    oldest = cut_off - timedelta(days=WINDOW_DAYS)
    rows = list(items) if isinstance(items, (list, tuple)) else []
    for it in rows[:MAX_ITEMS * 3]:
        if not isinstance(it, dict):
            drop("malformed")
            continue
        parsed = parse_url(it.get("url"))
        if parsed is None:
            drop("bad_url")
            continue
        day = parse_day(it.get("published_on"))
        if day is None:
            drop("undated")
            continue
        if day >= cut_off:
            drop("after_cut_off")
            continue
        if day < oldest:
            drop("too_old")
            continue
        parts = [p.strip() for p in _SENTENCE_SPLIT.split(clean(it.get("text", ""), MAX_TEXT)) if p.strip()]
        safe = [p for p in parts if not leaks(p, cut_off)]
        if len(safe) < len(parts):
            dropped["leaking_sentence"] = dropped.get("leaking_sentence", 0) + len(parts) - len(safe)
        text = " ".join(safe)  # a sentence that names a later time is never stored, not just never quoted
        if not text:
            drop("no_text")
            continue
        valid.append(Kept(parsed[0], parsed[1], day, clean(it.get("fetched_at", ""), 40), text))
    kept: list[Kept] = []
    seen_url: set[str] = set()
    seen_text: set[str] = set()
    for k in sorted(valid, key=lambda k: (k.published_on, k.url, sha(k.text))):
        digest = sha(k.text)
        if k.url in seen_url or digest in seen_text:
            drop("duplicate")
            continue
        seen_url.add(k.url)
        seen_text.add(digest)
        kept.append(k)
    out = kept[:MAX_ITEMS]
    return out, dropped


def sentences(text: str, cut_off: date) -> list[tuple[int, int]]:
    """Spans (start, end) of whole sentences that may become claims: right length, no leaking date."""
    spans, pos = [], 0
    for part in _SENTENCE_SPLIT.split(text):
        start = text.find(part, pos) if part else pos
        if not part:
            continue
        pos = start + len(part)
        lead = len(part) - len(part.lstrip())
        s, e = start + lead, start + len(part.rstrip())
        if MIN_SENTENCE <= e - s <= MAX_SENTENCE and not leaks(text[s:e], cut_off):
            spans.append((s, e))
    return spans


__all__ = ["MAX_ITEMS", "WINDOW_DAYS", "Kept", "clean", "leaks", "parse_day", "parse_url", "screen", "sentences", "sha"]
