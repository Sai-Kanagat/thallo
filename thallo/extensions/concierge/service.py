# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Answer, offer the booking link, or hand over. Returns text to a caller; there is no send path.

Rules this module holds, whatever the caller does:
- Off unless a person switched it on, and only while the plan's trigger holds (over 80 usable claims when
  enabled; an unpaused L3 record of its own task type at every reply), and never while the client or
  the system is paused.
- Every `Reply` starts with the AI disclosure in the visitor's language; one without it cannot be built.
- Facts come only from the approved wording of one verified, unexpired, sourced claim in that language,
  filled by the truth library, on a question phrasing a person approved for that exact claim version.
- Prices, offers, quotes, complaints, health, legal and requests for a person always hand over.
- Nothing a visitor writes is stored, unless they consent to a handover; then only the contact and message.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from typing import Any

from thallo.contracts.actors import Actor, HumanActor, SessionVerifier, require_human
from thallo.contracts.clock import Clock
from thallo.contracts.enums import AutonomyLevel, ClaimKind, HumanOnlyAction, Language, SourceKind, UserRole
from thallo.contracts.ids import new_id
from thallo.contracts.models import AppUser, AutonomyState, Claim, Source, Tenant
from thallo.extensions.concierge import match, wording
from thallo.extensions.concierge.limits import RateLimiter
from thallo.extensions.concierge.records import ConciergeHandover, ConciergeSetting, ConciergeTopic, HandoverState
from thallo.store.adapters.gate import read_system_paused
from thallo.truth.claims import problem as claim_problem
from thallo.truth.compiler import CompileFailed, build
from thallo.truth.fill import FillError, LibraryError

MAX_TEXT = 500
MAX_ANSWER = 600
MIN_CLAIMS = 80  # the plan's trigger: over 80 verified claims
TASK_TYPE = "disclosed_concierge"  # the concierge's own trust record; no other task's level counts
MAX_OPEN = 500  # open handovers per client, well below the store's MAX_ROWS
PAGE = 100
RETENTION = timedelta(days=30)
_URL = re.compile(r"https://[a-z0-9]([a-z0-9.-]*[a-z0-9])?\.[a-z]{2,24}(/[A-Za-z0-9._~%/=+-]*)?"
                  r"(\?[A-Za-z0-9._~%&=+-]*)?", re.ASCII)
_CONTACT = re.compile(r"[^@\s]{1,64}@[A-Za-z0-9.-]{1,50}\.[A-Za-z]{2,24}|\+?[0-9][0-9 .()-]{6,18}[0-9]", re.ASCII)
_NEVER = {ClaimKind.PRICE, ClaimKind.OFFER, ClaimKind.QUOTE}
_ROLES = {UserRole.OPERATOR, UserRole.FOUNDER, UserRole.APPROVER}


class ConciergeError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class Kind(StrEnum):
    ANSWER = "answer"
    BOOKING = "booking"
    HANDOVER = "handover"
    LIMITED = "limited"
    RECEIVED = "received"


class Reason(StrEnum):
    PRICE = "price"
    COMPLAINT = "complaint"
    HEALTH = "health"
    LEGAL = "legal"
    PERSON = "person_requested"
    NO_SOURCE = "no_verified_source"
    LENGTH = "length"


@dataclass(frozen=True)
class Verified:
    claim_id: str
    code: str
    version: int


@dataclass(frozen=True)
class Reply:
    kind: Kind
    language: Language
    text: str
    claims: tuple[Verified, ...] = ()
    reason: Reason | None = None
    consent_text: str | None = None  # shown next to the consent control on a handover

    def __post_init__(self) -> None:
        if not self.text.startswith(wording.DISCLOSURE[self.language]):
            raise ValueError("a concierge reply must start with the AI disclosure")
        if (self.kind is Kind.ANSWER) != bool(self.claims):
            raise ValueError("an answer carries its claims, and nothing else does")


def _reply(kind: Kind, language: Language, *parts: str, **more: Any) -> Reply:
    return Reply(kind, language, "\n\n".join((wording.DISCLOSURE[language], *parts)), **more)


@dataclass
class Concierge:
    tx: Any
    tenant_id: str
    clock: Clock
    limiter: RateLimiter  # shared by the process; never one per request

    # ------------------------------------------------------------------ setup, by a person
    def _human(self, actor: Actor, verifier: SessionVerifier, action: HumanOnlyAction,
               roles: set[UserRole] | None = None) -> HumanActor:
        human = require_human(actor, action, verifier=verifier, tenant_id=self.tenant_id)
        user = self.tx.get(AppUser, human.id)
        if user is None or (roles is not None and user.role not in roles):
            raise ConciergeError("not_allowed", "this person may not do that for this client")
        return human

    def setting(self) -> ConciergeSetting | None:
        rows = self.tx.list_all(ConciergeSetting)
        return rows[0] if rows else None

    def _latest(self) -> dict[str, Claim]:
        out: dict[str, Claim] = {}
        for c in self.tx.list_all(Claim):
            if c.code not in out or c.version > out[c.code].version:
                out[c.code] = c
        return out

    def _trusted(self) -> bool:
        rows = self.tx.list_all(AutonomyState, task_type=TASK_TYPE)
        return len(rows) == 1 and rows[0].level >= AutonomyLevel.L3_EXPRESS_LIST and rows[0].paused is False

    def _repo(self) -> Any:
        """The Postgres repository, or None on the in-memory backend."""
        repo = getattr(self.tx, "repo", None)
        return repo if repo is not None else self.tx if hasattr(self.tx, "query") else None

    def _check_paused(self) -> None:
        """The same switches the gate reads. Anything but an explicit False refuses."""
        gate, repo = getattr(self.tx, "gate", None), self._repo()
        system = gate.system_paused() if gate is not None else read_system_paused(repo) if repo is not None else None
        tenant = self.tx.get(Tenant, self.tenant_id)
        if system is not False or tenant is None or tenant.paused is not False:
            raise ConciergeError("paused", "paused for this client or everywhere")

    def enable(self, *, booking_url: str, actor: Actor, verifier: SessionVerifier) -> ConciergeSetting:
        human = self._human(actor, verifier, HumanOnlyAction.APPROVE, _ROLES)
        self._check_paused()
        if len(booking_url) > 300 or not _URL.fullmatch(booking_url):
            raise ConciergeError("bad_url", "the booking link must be a plain https address")
        now = self.clock.now()
        usable = sum(claim_problem(c, now) is None for c in self._latest().values())
        if usable <= MIN_CLAIMS or not self._trusted():
            raise ConciergeError("trigger",
                                 f"needs over {MIN_CLAIMS} verified claims ({usable} now) and an L3 {TASK_TYPE} record")
        s = self.setting()
        fields = {"enabled": True, "booking_url": booking_url, "enabled_by": human.id, "enabled_at": now}
        if s is None:
            return self.tx.insert(ConciergeSetting(id=new_id(self.clock), created_at=now, tenant_id=self.tenant_id,
                                                   **fields))
        self.tx.update(ConciergeSetting, s.id, **fields)
        return self.setting()

    def disable(self, *, actor: Actor, verifier: SessionVerifier) -> None:
        self._human(actor, verifier, HumanOnlyAction.APPROVE)
        if (s := self.setting()) is not None:
            self.tx.update(ConciergeSetting, s.id, enabled=False)

    def add_topic(self, claim_id: str, phrases: Mapping[Language, list[str]], *, actor: Actor,
                  verifier: SessionVerifier) -> ConciergeTopic:
        """A person says which questions one claim answers, having read its wording."""
        human = self._human(actor, verifier, HumanOnlyAction.APPROVE, _ROLES)
        claim = self.tx.get(Claim, claim_id)
        if claim is None:
            raise ConciergeError("not_found", "no such claim")
        if not phrases:
            raise ConciergeError("bad_phrase", "a topic needs at least one question")
        clean: dict[str, list[str]] = {}
        for given, items in phrases.items():
            lang = Language(given)
            if not items or len(items) > 30:
                raise ConciergeError("bad_phrase", "1 to 30 questions per language")
            for p in items:
                if not p.strip() or len(p) > 200 or not match.words(p, lang):
                    raise ConciergeError("bad_phrase", "a question needs plain words, up to 200 characters")
                if (why := match.sensitive(p)) is not None:
                    raise ConciergeError("sensitive", f"questions about {why} always go to a person")
            if self._render(claim, lang) is None:
                raise ConciergeError("bad_claim", f"{claim.code} has no usable approved {lang.value} wording")
            clean[lang.value] = [p.strip() for p in items]
        now = self.clock.now()
        return self.tx.insert(ConciergeTopic(id=new_id(self.clock), created_at=now, tenant_id=self.tenant_id,
                                             claim_id=claim.id, phrases=clean, active=True, approved_by=human.id,
                                             approved_at=now))

    def remove_topic(self, topic_id: str, *, actor: Actor, verifier: SessionVerifier) -> None:
        self._human(actor, verifier, HumanOnlyAction.APPROVE)
        if not self.tx.update(ConciergeTopic, topic_id, active=False):
            raise ConciergeError("not_found", "no such topic")

    # ------------------------------------------------------------------ the visitor's side
    def _live(self) -> ConciergeSetting:
        self._check_paused()
        s = self.setting()
        if s is None or not s.enabled or not s.booking_url or not self._trusted():
            raise ConciergeError("off", "the concierge is off for this client")
        return s

    def _render(self, claim: Claim, language: Language) -> str | None:
        """The claim's approved wording, or None when it may not be spoken here."""
        if claim.kind in _NEVER or claim_problem(claim, self.clock.now()) is not None:
            return None
        if not (claim.languages.get(language.value) or "").strip() or claim.source_id is None:
            return None
        source = self.tx.get(Source, claim.source_id)
        if source is None or source.kind is SourceKind.RESEARCH:
            return None
        latest = max(self.tx.list_all(Claim, code=claim.code), key=lambda c: c.version)
        if latest.id != claim.id:
            return None
        try:
            text = build("{{" + claim.code + "}}", tenant_id=self.tenant_id, language=language,
                         claims={claim.code: claim}, clock=self.clock, default_language=language,
                         allowed_claim_ids={claim.id}).filled.text
        except (CompileFailed, FillError, LibraryError):
            return None
        return None if len(text) > MAX_ANSWER or match.sensitive(text) is not None else text

    def _handover(self, language: Language, reason: Reason) -> Reply:
        return _reply(Kind.HANDOVER, language, wording.HANDOVER[language], reason=reason,
                      consent_text=wording.CONSENT[language])

    def reply(self, untrusted_text: str, *, visitor_key: str, language: Language) -> Reply:
        """`language` is the page's; the visitor's own words win when they are clearly another one."""
        s = self._live()
        language = match.detect(untrusted_text[:MAX_TEXT], language)
        if not self.limiter.allow(self.tenant_id, visitor_key):
            return _reply(Kind.LIMITED, language, wording.SLOW[language])
        if not untrusted_text.strip() or len(untrusted_text) > MAX_TEXT:
            return self._handover(language, Reason.LENGTH)
        if (why := match.sensitive(untrusted_text)) is not None:
            return self._handover(language, Reason(why))
        if (spoken := match.booking_language(untrusted_text, language)) is not None:
            return _reply(Kind.BOOKING, spoken, wording.BOOK[spoken].format(url=s.booking_url))
        book = wording.BOOK[language].format(url=s.booking_url)
        asked = match.words(untrusted_text, language)
        hits = {t.claim_id for t in self.tx.list_all(ConciergeTopic, active=True) if asked
                and any(match.words(p, language) == asked for p in t.phrases.get(language.value, ()))}
        if len(hits) == 1:  # none, or two claims for one question: a person decides
            claim = self.tx.get(Claim, hits.pop())
            text = self._render(claim, language) if claim is not None else None
            if claim is not None and text is not None:
                return _reply(Kind.ANSWER, language, text, book,
                              claims=(Verified(claim.id, claim.code, claim.version),))
        return self._handover(language, Reason.NO_SOURCE)

    def request_handover(self, *, contact: str, untrusted_message: str, reason: Reason, language: Language,
                         consent: bool, consent_version: str, visitor_key: str) -> Reply:
        """The visitor asked a person to reply. The only place visitor data is written, and only on a
        clear yes to the current consent text."""
        s = self._live()
        if not self.limiter.allow_handover(self.tenant_id, visitor_key):
            return _reply(Kind.LIMITED, language, wording.SLOW[language])
        if consent is not True or consent_version != wording.CONSENT_VERSION:
            raise ConciergeError("no_consent", "nothing is stored without consent to the current text")
        contact = contact.strip()
        if not _CONTACT.fullmatch(contact):
            raise ConciergeError("bad_contact", "a phone number or an email address is needed")
        if len(untrusted_message) > MAX_TEXT or "\x00" in untrusted_message:
            raise ConciergeError("bad_message", f"up to {MAX_TEXT} characters")
        now = self.clock.now()
        self.erase_due()
        if self._open_count(s) >= MAX_OPEN:
            raise ConciergeError("full", "too many open handovers; a person must close some first")
        self.tx.insert(ConciergeHandover(id=new_id(self.clock), created_at=now, tenant_id=self.tenant_id,
                                         reason=Reason(reason).value, language=language, contact=contact,
                                         untrusted_message=untrusted_message.strip() or None,
                                         consent_version=consent_version, consent_at=now))
        return _reply(Kind.RECEIVED, language, wording.SAVED[language])

    # ------------------------------------------------------------------ the person's side
    def _open_count(self, s: ConciergeSetting) -> int:
        repo = self._repo()
        if repo is None:
            return len(self.tx.list_all(ConciergeHandover, state=HandoverState.OPEN))
        repo.execute("SELECT id FROM concierge_setting WHERE id = %s FOR UPDATE", (s.id,))  # one insert at a time
        return repo.execute("SELECT count(*) FROM concierge_handover WHERE state = 'open'").fetchone()[0]

    def open_handovers(self, *, actor: Actor, verifier: SessionVerifier, after: str | None = None,
                       limit: int = PAGE) -> list[ConciergeHandover]:
        """One page, oldest id first. Pass the last id as `after` for the next page."""
        self._human(actor, verifier, HumanOnlyAction.FIRST_REPLY)
        limit = max(1, min(limit, PAGE))
        cutoff = self.clock.now() - RETENTION
        repo = self._repo()
        if repo is not None:
            return repo.query(ConciergeHandover,
                              "SELECT * FROM concierge_handover WHERE state = 'open' AND consent_at > %s "
                              "AND (%s::uuid IS NULL OR id > %s::uuid) ORDER BY id LIMIT %s",
                              (cutoff, after, after, limit))
        rows = self.tx.list_all(ConciergeHandover, state=HandoverState.OPEN)
        return [h for h in rows if h.consent_at > cutoff and (after is None or h.id > after)][:limit]

    def close(self, handover_id: str, *, actor: Actor, verifier: SessionVerifier) -> None:
        """Handled, or the visitor withdrew: the contact and message are erased."""
        human = self._human(actor, verifier, HumanOnlyAction.FIRST_REPLY)
        h = self.tx.get(ConciergeHandover, handover_id)
        if h is None or h.state is not HandoverState.OPEN:
            raise ConciergeError("not_found", "no such open handover")
        self.tx.update(ConciergeHandover, h.id, state=HandoverState.CLOSED, contact=None, untrusted_message=None,
                       closed_by=human.id, closed_at=self.clock.now())

    def erase_due(self) -> int:
        """Retention sweep, for the worker."""
        cutoff, total = self.clock.now() - RETENTION, 0
        repo = self._repo()
        while repo is not None:
            n = repo.execute(
                "UPDATE concierge_handover SET state = 'erased', contact = NULL, untrusted_message = NULL "
                "WHERE id IN (SELECT id FROM concierge_handover WHERE state = 'open' AND consent_at <= %s "
                "ORDER BY consent_at, id LIMIT %s)", (cutoff, PAGE * 5)).rowcount
            total += n
            if n == 0:
                return total
        due = [h for h in self.tx.list_all(ConciergeHandover, state=HandoverState.OPEN) if h.consent_at <= cutoff]
        for h in due:
            self.tx.update(ConciergeHandover, h.id, state=HandoverState.ERASED, contact=None, untrusted_message=None)
        return len(due)
