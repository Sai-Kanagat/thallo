from __future__ import annotations

from datetime import timedelta

from thallo.contracts.enums import AutonomyLevel, ClaimKind, Language, SourceKind
from thallo.contracts.ids import new_id
from thallo.contracts.models import AutonomyState, Claim, Source
from thallo.contracts.states import ClaimState
from thallo.extensions.concierge.service import TASK_TYPE

URL = "https://cal.com/bakery/visit"
WORDING = {"en": "We open at 8 every morning.", "it": "Apriamo alle 8 ogni mattina.",
           "ta": "தினமும் காலை 8 மணிக்கு திறக்கிறோம்."}
PHRASES = {Language.EN: ["When do you open?"], Language.IT: ["Quando aprite?"], Language.TA: ["எப்போது திறப்பீர்கள்?"]}


def seed(tx, clock, tenant_id, user_id, n=81, level=AutonomyLevel.L3_EXPRESS_LIST):  # noqa: ANN001, ANN201
    now = clock.now()
    src = tx.insert(Source(id=new_id(clock), created_at=now, tenant_id=tenant_id, kind=SourceKind.TYPED,
                           language=Language.EN, title="Hours", transcript="open at 8", captured_at=now))
    tx.insert(AutonomyState(id=new_id(clock), created_at=now, tenant_id=tenant_id, task_type=TASK_TYPE,
                            level=level, changed_at=now))
    return [claim(tx, clock, tenant_id, user_id, src.id, f"C-{i:04d}") for i in range(1, n + 1)]


def claim(tx, clock, tenant_id, user_id, source_id, code, **over):  # noqa: ANN001, ANN003, ANN201
    now = clock.now()
    f = {"kind": ClaimKind.CAPABILITY, "value": "We open at 8 every morning.", "state": ClaimState.VERIFIED,
         "languages": WORDING, "verified_by": user_id, "verified_at": now, "expires_at": now + timedelta(days=60)}
    return tx.insert(Claim(id=new_id(clock), created_at=now, tenant_id=tenant_id, code=code, source_id=source_id,
                           **{**f, **over}))
