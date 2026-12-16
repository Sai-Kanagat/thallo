# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""The public receipts page. Private by default; publishing is a person's act.

Flow: `draft` writes one private row per target for a month (figures from `targets`, five plain
fields). A person calls `approve`, then `publish` (both HumanOnlyAction.APPROVE: no machine, no API
token, no imported row can do either; the contract has no separate publish action and may not be
changed here). `render_page` takes receipt rows and renders ONLY the published ones, reading only
label, value_text, sample_size, method, verdict and note. It never receives a lead, person,
message or media row, and every value is HTML-escaped.

Changing a figure (re-drafting) sends an approved or published row back to draft. A published
row whose text no longer matches its approved hash is refused at publish and left out of the page.
"""
from __future__ import annotations

from collections.abc import Iterable
from html import escape
from typing import Any

from thallo.contracts.actors import Actor, SessionVerifier, require_human
from thallo.contracts.clock import Clock
from thallo.contracts.enums import HumanOnlyAction
from thallo.contracts.ids import new_id
from thallo.reports import targets as tg
from thallo.reports.records import ReceiptState, ReportReceipt, Verdict, private_looking, receipt_hash


class ReceiptError(ValueError):
    pass


def draft(tx: Any, clock: Clock, period: str, targets: list[tg.Target] | None = None) -> list[ReportReceipt]:
    """Write or refresh the month's private rows. Never publishes. Changed text resets to draft."""
    items = targets if targets is not None else tg.compute(tx, clock.now(), period)
    out = []
    for t in items:
        note = t.note if t.note and not private_looking(t.note) else None
        note = note[:300] if note else None
        label, value = t.name[:120], t.value_text[:120]
        digest = receipt_hash(period, t.key, label, value, t.n, t.method, t.verdict.value, note)
        existing = tx.list_all(ReportReceipt, period=period, target=t.key)
        if existing:
            row = existing[0]
            if row.content_sha256 == digest:
                out.append(row)
                continue
            tx.update(ReportReceipt, row.id, label=label, value_text=value, sample_size=t.n, method=t.method,
                      verdict=t.verdict, note=note, state=ReceiptState.DRAFT, content_sha256=digest,
                      approved_by=None, approved_at=None, published_by=None, published_at=None,
                      withdrawn_by=None, withdrawn_at=None)
            out.append(tx.get(ReportReceipt, row.id))
            continue
        out.append(tx.insert(ReportReceipt(id=new_id(clock), created_at=clock.now(), tenant_id=tx.tenant_id,
                                           period=period, target=t.key, label=label, value_text=value,
                                           sample_size=t.n, method=t.method[:400], verdict=t.verdict, note=note,
                                           content_sha256=digest)))
    return out


def _load(tx: Any, receipt_id: str) -> ReportReceipt:
    row = tx.get(ReportReceipt, receipt_id)
    if row is None:
        raise ReceiptError("no such receipt")
    return row


def _transition(tx: Any, row: ReportReceipt, from_state: ReceiptState, shown_sha256: str, **fields: Any) -> None:
    """One conditional change: only while the row is still in `from_state` AND still has the hash the person was
    shown. A redraft, or a second person acting, makes this refuse (as thallo/measure/decide.py does)."""
    repo = getattr(tx, "repo", tx)
    if hasattr(repo, "execute"):  # Postgres: one UPDATE ... WHERE state and hash still match
        from psycopg import sql

        sets = sql.SQL(", ").join(sql.SQL("{} = %s").format(sql.Identifier(k)) for k in fields)
        cur = repo.execute(
            sql.SQL("UPDATE report_receipt SET {} WHERE id = %s AND state = %s AND content_sha256 = %s").format(sets),
            [v.value if isinstance(v, ReceiptState) else v for v in fields.values()]
            + [row.id, from_state.value, shown_sha256])
        changed = cur.rowcount == 1
    else:  # memory: one check and set with no other writer between the two
        now_row = tx.get(ReportReceipt, row.id)
        changed = (now_row is not None and now_row.state is from_state and now_row.content_sha256 == shown_sha256
                   and tx.update(ReportReceipt, row.id, **fields))
    if not changed:
        raise ReceiptError("the receipt changed or was already acted on; look at it again")


def approve(tx: Any, clock: Clock, receipt_id: str, *, content_sha256: str, actor: Actor,
            verifier: SessionVerifier) -> ReportReceipt:
    """`content_sha256` is the hash of the text the person was shown; a different current hash refuses."""
    human = require_human(actor, HumanOnlyAction.APPROVE, verifier=verifier, tenant_id=tx.tenant_id)
    row = _load(tx, receipt_id)
    if row.state is not ReceiptState.DRAFT:
        raise ReceiptError(f"only a draft can be approved; this one is {row.state.value}")
    if row.content_sha256 != content_sha256:
        raise ReceiptError("the text changed since it was shown; look at it again")
    if row.content_sha256 != row.expected_hash():
        raise ReceiptError("the stored hash does not match the text")
    _transition(tx, row, ReceiptState.DRAFT, content_sha256, state=ReceiptState.APPROVED, approved_by=human.id,
                approved_at=clock.now())
    tx.audit.append(tx.tenant_id, human, "report_receipt.approved", subject_kind="report_receipt",
                    subject_id=row.id, payload={"content_sha256": row.content_sha256})
    return _load(tx, receipt_id)


def publish(tx: Any, clock: Clock, receipt_id: str, *, content_sha256: str, actor: Actor,
            verifier: SessionVerifier) -> ReportReceipt:
    human = require_human(actor, HumanOnlyAction.APPROVE, verifier=verifier, tenant_id=tx.tenant_id)
    row = _load(tx, receipt_id)
    if row.state is not ReceiptState.APPROVED or row.approved_by is None:
        raise ReceiptError("only an approved receipt can be published")
    if row.content_sha256 != content_sha256:
        raise ReceiptError("the text changed since it was shown; look at it again")
    if row.content_sha256 != row.expected_hash():
        raise ReceiptError("the text changed after approval; draft it again")
    _transition(tx, row, ReceiptState.APPROVED, content_sha256, state=ReceiptState.PUBLISHED,
                published_by=human.id, published_at=clock.now())
    tx.audit.append(tx.tenant_id, human, "report_receipt.published", subject_kind="report_receipt",
                    subject_id=row.id, payload={"content_sha256": row.content_sha256})
    return _load(tx, receipt_id)


def withdraw(tx: Any, clock: Clock, receipt_id: str, *, actor: Actor, verifier: SessionVerifier) -> ReportReceipt:
    human = require_human(actor, HumanOnlyAction.APPROVE, verifier=verifier, tenant_id=tx.tenant_id)
    row = _load(tx, receipt_id)
    if row.state in (ReceiptState.DRAFT, ReceiptState.WITHDRAWN):
        raise ReceiptError(f"a {row.state.value} receipt is not public")
    tx.update(ReportReceipt, row.id, state=ReceiptState.WITHDRAWN, withdrawn_by=human.id, withdrawn_at=clock.now())
    tx.audit.append(tx.tenant_id, human, "report_receipt.withdrawn", subject_kind="report_receipt", subject_id=row.id)
    return _load(tx, receipt_id)


# ------------------------------------------------------------------ the page

_ORDER = {Verdict.MISSED: 0, Verdict.NOT_ENOUGH_DATA: 1, Verdict.NO_GOAL: 2, Verdict.MET: 3}
_WORDS = {Verdict.MISSED: "Missed", Verdict.NOT_ENOUGH_DATA: "Not enough data to judge",
          Verdict.NO_GOAL: "No goal set", Verdict.MET: "Goal met"}
_CSP = "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"
_STYLE = ("body{font:16px/1.55 system-ui,sans-serif;margin:0 auto;max-width:40rem;padding:2rem 1rem;color:#1a1a1a;"
          "background:#fbfaf7}h1{font-size:1.6rem;margin:0 0 .25rem}h2{font-size:1.1rem;margin:2rem 0 .5rem}"
          "article{border-top:1px solid #d9d6cf;padding:1rem 0}.v{font-size:1.5rem;font-weight:600}"
          ".m{color:#555;font-size:.9rem}.s{font-size:.9rem;margin:.1rem 0 0}")


def publishable(rows: Iterable[ReportReceipt]) -> list[ReportReceipt]:
    """Only rows a person approved AND published, whose text still matches the approved hash."""
    return [r for r in rows if r.state is ReceiptState.PUBLISHED and r.approved_by and r.approved_at
            and r.published_by and r.content_sha256 == r.expected_hash()]


def render_page(rows: Iterable[ReportReceipt]) -> str:
    live = publishable(rows)
    parts = [f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
             f'<meta http-equiv="Content-Security-Policy" content="{_CSP}">'
             '<meta name="viewport" content="width=device-width,initial-scale=1">'
             '<meta name="referrer" content="no-referrer"><title>Receipts</title>'
             f"<style>{_STYLE}</style></head><body><main><h1>Receipts</h1>"
             '<p class="m">Every figure shows how many cases it rests on and how it was measured. '
             "Misses come first.</p>"]
    if not live:
        parts.append("<p>Nothing has been published yet.</p>")
    for period in sorted({r.period for r in live}, reverse=True):
        parts.append(f"<h2>{escape(period)}</h2>")
        for r in sorted((r for r in live if r.period == period), key=lambda r: (_ORDER[r.verdict], r.target)):
            note = f'<p class="m">{escape(r.note)}</p>' if r.note else ""
            parts.append(f'<article><h3>{escape(r.label)}</h3>'
                         f'<div class="v">{escape(r.value_text)}</div>'
                         f'<p class="s">{escape(_WORDS[r.verdict])}</p>'
                         f'<p class="m">Based on {r.sample_size} case(s). Method: {escape(r.method)}</p>'
                         f"{note}</article>")
    parts.append("</main></body></html>")
    return "".join(parts)


__all__ = ["ReceiptError", "approve", "draft", "publish", "publishable", "render_page", "withdraw"]
