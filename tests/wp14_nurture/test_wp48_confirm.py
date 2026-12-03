"""Booking confirmations and reminders remain consented, approved drafts."""
from datetime import timedelta

import pytest

from tests.wp14_nurture.test_booking_pipeline_crm import _lead
from thallo.contracts.enums import Language, MessageChannel, MessageKind
from thallo.contracts.models import Consent, Message
from thallo.contracts.states import MessageState
from thallo.leads import DeskError
from thallo.nurture.booking import confirm as record_booking
from thallo.nurture.confirm import BookingDrafts


def test_confirmation_and_due_reminder_are_template_bound_consent_checked_drafts(world):
    w = world
    with w.backend.tenant(w.tenant.id) as tx:
        desk, lead = _lead(w, tx)
        booking = record_booking(desk, lead.id, kind="callback", starts_at=w.clock.now() + timedelta(hours=36),
                                 actor=w.human(w.seller), verifier=w.verifier)
        drafts = BookingDrafts(desk)
        confirmation = drafts.new_template(purpose="confirmation", channel=MessageChannel.WHATSAPP,
            language=Language.IT, body="La prenotazione è confermata. A presto.")
        reminder = drafts.new_template(purpose="reminder", channel=MessageChannel.WHATSAPP,
            language=Language.IT, body="Un promemoria per il tuo appuntamento. Rispondi se devi riprogrammarlo.")
        for template in (confirmation, reminder):
            drafts.approve_template(template.id, actor=w.human(w.founder), verifier=w.verifier)
        first = drafts.confirmation(booking.id, confirmation.id)
        assert first.kind is MessageKind.REMINDER and first.state is MessageState.DRAFTED
        with pytest.raises(DeskError, match="already exists"):
            drafts.confirmation(booking.id, confirmation.id)
        with pytest.raises(DeskError, match="24 hours"):
            drafts.reminder(booking.id, reminder.id)
        w.clock.advance(hours=12)
        message = drafts.reminder(booking.id, reminder.id)
        assert message.state is MessageState.DRAFTED and message.template_approval_id
        assert len(tx.list_all(Message)) == 2


def test_booking_message_without_consent_drafts_nothing(world):
    w = world
    with w.backend.tenant(w.tenant.id) as tx:
        desk, lead = _lead(w, tx)
        booking = record_booking(desk, lead.id, kind="callback", starts_at=w.clock.now() + timedelta(hours=2),
                                 actor=w.human(w.seller), verifier=w.verifier)
        drafts = BookingDrafts(desk)
        template = drafts.new_template(purpose="confirmation", channel=MessageChannel.WHATSAPP,
            language=Language.IT, body="La prenotazione è confermata.")
        drafts.approve_template(template.id, actor=w.human(w.founder), verifier=w.verifier)
        # The lead fixture has consent. Withdraw it through the desk's normal consent path.
        person = desk.person(desk.lead(lead.id))
        rows = [c for c in tx.list_all(Consent) if c.person_id == person.id]
        tx.update(type(rows[0]), rows[0].id, withdrawn_at=w.clock.now())
        with pytest.raises(DeskError, match="consent"):
            drafts.confirmation(booking.id, template.id)
        assert tx.list_all(Message) == []
