# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Counterfactual Quarter (WP-31): what the system would have planned for a company, from public pages only.

Rules this module holds, whatever the researcher or the caller does:
- Evidence is screened here, not trusted from the provider: https, public host, a publication date strictly
  before the cut-off, inside a window before it, no duplicates (see `evidence`). A sentence that names a time
  on or after the cut-off never becomes a claim.
- Thin evidence is refused: fewer than MIN_EVIDENCE kept pages, fewer than MIN_HOSTS hosts, or fewer than
  MIN_CLAIMS claims. A refusal writes no run, no evidence and no link (a billed call still writes its cost row).
- Every claim is a whole sentence of one kept page, stored as a span and a hash of the quote, never as text.
  The wording is one fixed template that names the date and the host. `check_claims` recomputes every quote.
- Outside text (addresses, page text, a text model's hooks) lives only in `untrusted_data`, is capped and
  stripped of control characters, and goes to a text model only through `untrusted_data` of the request.
- Nothing is sent, posted or published. A private link needs a person: they sign the hash of the exact run
  they read, the link expires (at most MAX_TTL), only its hash is stored, and it can be revoked.
"""
from __future__ import annotations

import hashlib
import json
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from thallo.contracts.actors import Actor, SessionVerifier, require_human
from thallo.contracts.clock import Clock
from thallo.contracts.enums import FunnelStage, HumanOnlyAction, UserRole
from thallo.contracts.ids import new_id
from thallo.contracts.models import AppUser, CostEntry
from thallo.extensions.counterfactual import evidence as ev
from thallo.extensions.counterfactual.records import (
    CounterfactualEvidence,
    CounterfactualLink,
    CounterfactualRun,
    make_label,
)
from thallo.extensions.counterfactual.research import Ask, Researcher, ResearchError

MIN_EVIDENCE = 4
MIN_HOSTS = 2
MIN_CLAIMS = 5
PER_PAGE = 3
MAX_CLAIMS = 12
WEEK_DAYS = 5
MIN_TTL_HOURS, DEFAULT_TTL_HOURS, MAX_TTL_HOURS = 1, 168, 336
EARLIEST_CUT_OFF = date(2000, 1, 1)
QUOTE_TEMPLATE = 'On {as_of}, {host} published: "{quote}"'
HEADLINE_TEMPLATE = "From {host}, {as_of}"
STAGES = (FunnelStage.AWARENESS, FunnelStage.CONSIDERATION, FunnelStage.CONVERSION, FunnelStage.AWARENESS,
          FunnelStage.RETENTION)
MAX_HOOK = 300
_ROLES = {UserRole.OPERATOR, UserRole.FOUNDER}

# (claim number, quoted text) -> (hook text by claim number, the cost row of a billed call). A text model is
# one possible implementation; a hook that cannot be had raises an error with a `code` and maybe a `cost`.
Drafter = Callable[[list[tuple[int, str]]], tuple[dict[str, str], CostEntry | None]]


class CounterfactualError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Refused:
    """A run that was not made. A refusal is returned, not raised, so the cost row of a billed call survives it.
    Nothing but that cost row was written."""

    code: str
    message: str


@dataclass(frozen=True)
class IssuedLink:
    token: str  # shown once; only its hash is stored
    link: CounterfactualLink


def _canon(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def content_digest(run: CounterfactualRun, evidence: list[CounterfactualEvidence]) -> str:
    body = {"host": run.subject_host, "cut_off": run.cut_off.isoformat(), "mode": run.research_mode,
            "evidence": [(e.seq, e.host, e.published_on.isoformat(), e.text_sha256) for e in
                         sorted(evidence, key=lambda e: e.seq)],
            "dropped": run.evidence_dropped, "claims": run.claims, "plan": run.plan, "week": run.week,
            "outside": run.untrusted_data, "label": run.label}
    return hashlib.sha256(_canon(body).encode()).hexdigest()


def check_claims(run: CounterfactualRun, evidence: list[CounterfactualEvidence]) -> list[str]:
    """The precision check: problems found, empty when every claim is a whole, dated, earlier quote."""
    by_id = {e.id: e for e in evidence}
    problems = []
    for cl in run.claims:
        e = by_id.get(cl.get("evidence_id"))
        if e is None:
            problems.append(f"claim {cl.get('n')}: no such page")
            continue
        text = e.untrusted_data.get("text", "")
        quote = text[cl["start"]:cl["end"]]
        if ev.sha(quote) != cl["quote_sha256"]:
            problems.append(f"claim {cl['n']}: the quote no longer matches the page")
        if cl["as_of"] != e.published_on.isoformat() or e.published_on >= run.cut_off:
            problems.append(f"claim {cl['n']}: not dated before the cut-off")
        if ev.leaks(quote, run.cut_off):
            problems.append(f"claim {cl['n']}: names a time on or after the cut-off")
        if ev.sha(text) != e.text_sha256:
            problems.append(f"claim {cl['n']}: the page text changed")
    return problems


class Counterfactuals:
    def __init__(self, tx: Any, tenant_id: str, clock: Clock) -> None:
        self.tx, self.tenant_id, self.clock = tx, tenant_id, clock

    # ------------------------------------------------------------------ simulate

    def simulate(self, *, url: str, cut_off: date, researcher: Researcher,
                 drafter: Drafter | None = None) -> CounterfactualRun | Refused:
        parsed = ev.parse_url(url)
        if parsed is None:
            raise CounterfactualError("bad_url", "give a public https address of the company, with no query string")
        norm, host = parsed
        today = self.clock.now().date()
        if not EARLIEST_CUT_OFF <= cut_off <= today:
            raise CounterfactualError("bad_cut_off", "the cut-off must be a date in the past or today")
        try:
            found = researcher(Ask(norm, host, cut_off))
        except ResearchError as exc:
            if exc.cost is None:
                raise CounterfactualError(exc.code, str(exc)) from None
            self.tx.insert(exc.cost)  # billed before the refusal: keep its row, write nothing else
            return Refused(exc.code, str(exc))
        except CounterfactualError:
            raise
        except Exception as exc:  # noqa: BLE001 - research that fails writes nothing
            raise CounterfactualError("research_failed", f"research did not answer: {type(exc).__name__}") from None
        if found.cost is not None:
            self.tx.insert(found.cost)  # billed: its one row, even when the run below is refused
        kept, dropped = ev.screen(found.items, cut_off)
        hosts = {k.host for k in kept}
        if len(kept) < MIN_EVIDENCE or len(hosts) < MIN_HOSTS:
            return Refused("thin_evidence", f"{len(kept)} usable pages from {len(hosts)} hosts before "
                                            f"{cut_off.isoformat()}: need {MIN_EVIDENCE} from {MIN_HOSTS}. "
                                            f"Dropped: {_canon(dropped)}")
        now = self.clock.now()
        run_id = new_id(self.clock)
        rows = [CounterfactualEvidence(
            id=new_id(self.clock), created_at=now, tenant_id=self.tenant_id, run_id=run_id, seq=i, host=k.host,
            published_on=k.published_on, fetched_at=_fetched(k.fetched_at, now), text_sha256=ev.sha(k.text),
            untrusted_data={"url": k.url, "text": k.text}) for i, k in enumerate(kept, start=1)]
        claims = self._claims(rows, cut_off)
        if len(claims) < MIN_CLAIMS:
            return Refused("thin_evidence", f"{len(claims)} dated sentences usable as claims: need {MIN_CLAIMS}")
        chosen = claims[:WEEK_DAYS]
        plan = [{"day": d, "stage": STAGES[d].value, "claim": cl["n"]} for d, cl in enumerate(chosen)]
        week = [{"day": d, "stage": STAGES[d].value, "claim": cl["n"],
                 "headline": HEADLINE_TEMPLATE.format(host=cl["host"], as_of=cl["as_of"])}
                for d, cl in enumerate(chosen)]
        try:
            hooks = self._hooks(drafter, chosen, rows)
        except Exception as exc:  # noqa: BLE001 - hooks that fail write no run; a billed call still keeps its row
            if getattr(exc, "cost", None) is not None:
                self.tx.insert(exc.cost)
            return Refused(getattr(exc, "code", "drafter_failed"), f"hooks did not come back: {type(exc).__name__}")
        draft = CounterfactualRun(
            id=run_id, created_at=now, tenant_id=self.tenant_id, subject_host=host, cut_off=cut_off,
            research_mode=found.mode, evidence_kept=len(rows), evidence_dropped=dropped, claims=claims, plan=plan,
            week=week, untrusted_data=hooks, label=make_label(host, cut_off), content_sha256="0" * 64)
        problems = check_claims(draft, rows)
        if problems:
            return Refused("precision_check_failed", problems[0])
        run = draft.model_copy(update={"content_sha256": content_digest(draft, rows)})
        self.tx.insert(run)
        for r in rows:
            self.tx.insert(r)
        return run

    def _claims(self, rows: list[CounterfactualEvidence], cut_off: date) -> list[dict[str, Any]]:
        """Up to PER_PAGE sentences from each page, taken a round at a time so the week spreads over pages."""
        per_page, seen = [], set()
        for r in rows:
            text, mine = r.untrusted_data["text"], []
            for s, e in ev.sentences(text, cut_off):
                h = ev.sha(" ".join(text[s:e].lower().split()))
                if h not in seen:
                    seen.add(h)
                    mine.append((r, s, e))
                if len(mine) == PER_PAGE:
                    break
            per_page.append(mine)
        ordered = [m[i] for i in range(PER_PAGE) for m in per_page if i < len(m)][:MAX_CLAIMS]
        return [{"n": n, "evidence_id": r.id, "host": r.host, "start": s, "end": e,
                 "quote_sha256": ev.sha(r.untrusted_data["text"][s:e]), "as_of": r.published_on.isoformat()}
                for n, (r, s, e) in enumerate(ordered, start=1)]

    def _hooks(self, drafter: Drafter | None, chosen: list[dict[str, Any]],
               rows: list[CounterfactualEvidence]) -> dict[str, str]:
        if drafter is None:
            return {}
        by_id = {r.id: r for r in rows}
        quoted = [(c["n"], by_id[c["evidence_id"]].untrusted_data["text"][c["start"]:c["end"]]) for c in chosen]
        out, cost = drafter(quoted)
        if cost is not None:
            self.tx.insert(cost)
        return {f"hook_{n}": ev.clean(out[str(n)], MAX_HOOK) for n, _ in quoted if str(n) in out}

    # ------------------------------------------------------------------ read

    def evidence_of(self, run_id: str) -> list[CounterfactualEvidence]:
        return sorted(self.tx.list_all(CounterfactualEvidence, run_id=run_id), key=lambda e: e.seq)

    def verify(self, run_id: str) -> list[str]:
        run = self.tx.get(CounterfactualRun, run_id)
        if run is None:
            raise CounterfactualError("not_found", "no such simulation")
        rows = self.evidence_of(run_id)
        problems = check_claims(run, rows)
        if content_digest(run, rows) != run.content_sha256:
            problems.append("the run no longer matches its hash")
        return problems

    def view(self, run_id: str) -> dict[str, Any]:
        """The run as a person or a link reads it. The label is the first and the last entry. Every quote is
        outside text, marked so; the headline and plan are fixed wording."""
        run = self.tx.get(CounterfactualRun, run_id)
        if run is None:
            raise CounterfactualError("not_found", "no such simulation")
        by_id = {e.id: e for e in self.evidence_of(run_id)}
        claims = []
        for cl in run.claims:
            e = by_id[cl["evidence_id"]]
            quote = e.untrusted_data["text"][cl["start"]:cl["end"]]
            claims.append({"n": cl["n"], "as_of": cl["as_of"], "host": cl["host"], "outside_text": True,
                           "wording": QUOTE_TEMPLATE.format(as_of=cl["as_of"], host=cl["host"], quote=quote)})
        return {"label": run.label, "subject_host": run.subject_host, "cut_off": run.cut_off.isoformat(),
                "claims": claims, "plan": run.plan, "week": run.week,
                "hooks": {k: {"outside_text": True, "text": v} for k, v in run.untrusted_data.items()},
                "content_sha256": run.content_sha256, "closing_label": run.label}

    # ------------------------------------------------------------------ private links

    def _human(self, actor: Actor, verifier: SessionVerifier) -> Any:
        human = require_human(actor, HumanOnlyAction.APPROVE, verifier=verifier, tenant_id=self.tenant_id)
        user = self.tx.get(AppUser, human.id)
        if user is None or user.role not in _ROLES:
            raise CounterfactualError("not_allowed", "this person may not do that for this client")
        return human

    def issue_link(self, run_id: str, content_sha256: str, *, ttl_hours: int = DEFAULT_TTL_HOURS,
                   actor: Actor, verifier: SessionVerifier) -> IssuedLink:
        human = self._human(actor, verifier)
        ok = isinstance(ttl_hours, int) and not isinstance(ttl_hours, bool)
        if not ok or not MIN_TTL_HOURS <= ttl_hours <= MAX_TTL_HOURS:
            raise CounterfactualError("bad_ttl", f"a link lasts {MIN_TTL_HOURS} to {MAX_TTL_HOURS} hours")
        run = self.tx.get(CounterfactualRun, run_id)
        if run is None:
            raise CounterfactualError("not_found", "no such simulation")
        if self.verify(run_id):
            raise CounterfactualError("failed_check", "the simulation no longer passes its own checks")
        if content_sha256 != run.content_sha256:
            raise CounterfactualError("stale", "the simulation is not the one you read; open it again")
        now = self.clock.now()
        token = secrets.token_urlsafe(32)
        link = self.tx.insert(CounterfactualLink(
            id=new_id(self.clock), created_at=now, tenant_id=self.tenant_id, run_id=run_id,
            link_hash=hashlib.sha256(token.encode()).hexdigest(), content_sha256=run.content_sha256,
            issued_by=human.id, expires_at=now + timedelta(hours=ttl_hours)))
        return IssuedLink(token, link)

    def open_link(self, token: str) -> dict[str, Any] | None:
        """The simulation behind a link, or None: unknown, expired, revoked, and changed all look the same."""
        if not isinstance(token, str) or not 20 <= len(token) <= 100:
            return None
        found = self.tx.list_all(CounterfactualLink, link_hash=hashlib.sha256(token.encode()).hexdigest())
        if not found:
            return None
        link = found[0]
        if link.revoked_at is not None or self.clock.now() >= link.expires_at:
            return None
        run = self.tx.get(CounterfactualRun, link.run_id)
        if run is None or run.content_sha256 != link.content_sha256 or self.verify(run.id):
            return None
        return self.view(run.id)

    def revoke_link(self, link_id: str, *, actor: Actor, verifier: SessionVerifier) -> CounterfactualLink:
        human = self._human(actor, verifier)
        link = self.tx.get(CounterfactualLink, link_id)
        if link is None:
            raise CounterfactualError("not_found", "no such link")
        if link.revoked_at is not None:
            return link
        now = self.clock.now()
        self.tx.update(CounterfactualLink, link_id, revoked_at=now, revoked_by=human.id)
        return self.tx.get(CounterfactualLink, link_id)


def _fetched(raw: str, now: Any) -> Any:
    try:
        t = datetime.fromisoformat(raw)
    except ValueError:
        return now
    return t if t.tzinfo is not None else now


__all__ = ["DEFAULT_TTL_HOURS", "HEADLINE_TEMPLATE", "MAX_TTL_HOURS", "MIN_CLAIMS", "MIN_EVIDENCE", "MIN_HOSTS",
           "QUOTE_TEMPLATE", "CounterfactualError", "Counterfactuals", "Drafter", "IssuedLink", "Refused",
           "check_claims", "content_digest"]
