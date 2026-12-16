# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Draft approved booking confirmations and reminders through the lead desk choke point.

Template approval is human-only and hash-bound. Each draft reuses the live approval and calls the
lead desk's consent-checked `_new_draft`; this module has no send path. Reminder drafts are due
within 24 hours of the agreed booking time and are idempotent while any matching reminder message
for that lead remains on record.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Literal

from thallo.contracts.actors import Actor, SessionVerifier, require_human
from thallo.contracts.enums import (
    ApprovalMethod,
    ApprovalSubject,
    HumanOnlyAction,
    Language,
    MessageChannel,
    MessageKind,
)
from thallo.contracts.ids import new_id
from thallo.contracts.models import Approval, AppUser, Booking, Message, MessageTemplate
from thallo.contracts.states import BookingState, MessageState
from thallo.leads.desk import Desk, DeskError
from thallo.leads.templates import APPROVER_ROLES, live_approval, promise_problems, render, template_hash

TEMPLATE_TTL = timedelta(days=180)
REMINDER_WINDOW = timedelta(hours=24)


class BookingDrafts:
    def __init__(self, desk: Desk) -> None:
        self.desk = desk
        self.tx = desk.tx
        self.clock = desk.clock
        self.tenant_id = desk.tenant_id

    def new_template(self, *, purpose: Literal["confirmation", "reminder"], channel: MessageChannel,
                     language: Language, body: str) -> MessageTemplate:
        name = f"booking.{purpose}"
        versions = [t.version for t in self.tx.list_all(MessageTemplate) if t.name == name]
        template = MessageTemplate(id=new_id(self.clock), created_at=self.clock.now(), tenant_id=self.tenant_id,
            name=name, version=max(versions, default=0) + 1, kind=MessageKind.REMINDER, channel=channel,
            language=language, body=body.strip(), slot_sources={}, content_sha256="0" * 64)
        template = template.model_copy(update={"content_sha256": template_hash(template)})
        if problems := promise_problems(template):
            raise DeskError("template_refused", "; ".join(problems))
        self.tx.insert(template)
        return template

    def approve_template(self, template_id: str, *, actor: Actor, verifier: SessionVerifier) -> Approval:
        human = require_human(actor, HumanOnlyAction.SIGN_TEMPLATE, verifier=verifier, tenant_id=self.tenant_id)
        user = self.tx.get(AppUser, human.id)
        template = self.tx.get(MessageTemplate, template_id)
        if user is None or user.role not in APPROVER_ROLES:
            raise DeskError("forbidden", "only a founder, approver or operator approves a template")
        if template is None or template.kind is not MessageKind.REMINDER:
            raise DeskError("not_found", "no such booking template")
        if problems := promise_problems(template):
            raise DeskError("template_refused", "; ".join(problems))
        now = self.clock.now()
        approval = Approval(id=new_id(self.clock), created_at=now, tenant_id=self.tenant_id,
            subject_kind=ApprovalSubject.TEMPLATE, subject_id=template.id, content_hash=template_hash(template),
            approver_id=user.id, method=ApprovalMethod.TEMPLATE_INSTANCE, approved_at=now,
            expires_at=now + TEMPLATE_TTL)
        self.tx.insert(approval)
        self.tx.update(MessageTemplate, template.id, active=True)
        return approval

    def _draft(self, booking_id: str, template_id: str, *, reminder: bool) -> Message:
        booking = self.tx.get(Booking, booking_id)
        if booking is None or booking.state is not BookingState.BOOKED:
            raise DeskError("booking_inactive", "no active booking was found")
        if reminder and not (self.clock.now() < booking.starts_at <= self.clock.now() + REMINDER_WINDOW):
            raise DeskError("reminder_not_due", "a reminder draft is available only in the 24 hours before the booking")
        template = self.tx.get(MessageTemplate, template_id)
        if template is None or template.kind is not MessageKind.REMINDER:
            raise DeskError("template_not_live", "use a booking confirmation or reminder template")
        is_confirmation = template.name == "booking.confirmation"
        is_reminder = template.name == "booking.reminder"
        if not (is_confirmation if not reminder else is_reminder):
            raise DeskError("wrong_template", "template purpose does not match the requested draft")
        users = {u.id: u for u in self.tx.list_all(AppUser)}
        approval = live_approval(template, self.tx.list_all(Approval, subject_id=template.id), users, self.clock.now())
        if approval is None:
            raise DeskError("template_not_live", "the booking template has no live approval")
        lead = self.desk.lead(booking.lead_id)
        if any(m.lead_id == lead.id and m.template_id == template.id
               and m.state in (MessageState.DRAFTED, MessageState.SENT, MessageState.DELIVERED)
               for m in self.tx.list_all(Message)):
            raise DeskError("already_drafted", "this booking message already exists for the lead")
        person = self.desk.person(lead)
        body = render(template, display_name=person.display_name, answers=lead.answers)
        message = self.desk._new_draft(lead, MessageKind.REMINDER, body,
                                       template=template, template_approval=approval)
        if message is None:
            raise DeskError("no_consent", "current consent or a usable recipient is required to draft")
        return message

    def confirmation(self, booking_id: str, template_id: str) -> Message:
        return self._draft(booking_id, template_id, reminder=False)

    def reminder(self, booking_id: str, template_id: str) -> Message:
        return self._draft(booking_id, template_id, reminder=True)


__all__ = ["BookingDrafts", "REMINDER_WINDOW", "TEMPLATE_TTL"]
