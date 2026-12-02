import json
from dataclasses import replace
from datetime import timedelta

import pytest

from thallo.connections.errors import ProviderUnavailable
from thallo.connections.registry import ProviderContext
from thallo.contracts import connection as c
from thallo.contracts.clock import FAKE_EPOCH, FakeClock
from thallo.contracts.enums import Channel
from thallo.contracts.models import Connection
from thallo.contracts.testing.contract_suite import assert_provider_contract
from thallo.contracts.testing.samples import T, _id
from thallo.providers.crm.zoho import Zoho
from thallo.providers.publishing.buffer import Buffer
from thallo.providers.publishing.postiz_base import RawReply
from thallo.publish.context import SendContext, sha256_hex, staged
from thallo.publish.errors import NotSent, OutcomeUnknown

ZOHO_OK = RawReply(201, {"data": [{"status": "success", "details": {"id": "123"}}]})
BUFFER_OK = RawReply(200, {"data": {"createPost": {"__typename": "PostActionSuccess", "post": {"id": "post-1"}}}})


def context(adapter, **settings):
    clock = FakeClock(FAKE_EPOCH)
    row = Connection(id=_id(70), created_at=clock.now(), tenant_id=T, capability=adapter.capability,
                     provider=adapter.name, mode=adapter.mode, settings=settings)
    return ProviderContext(T, row, clock)


def test_zoho_contract_and_projection():
    calls = []

    def fixture(call):
        calls.append(call)
        return ZOHO_OK

    ctx = context(Zoho)
    provider = Zoho(ctx, transport=fixture)
    request = c.CrmSyncRequest(tenant_id=T, records=(
        {"thallo_id": "person-1", "name": "Sample Contact", "email": "sample@example.invalid", "notes": "private"},
        {"thallo_id": "person-2", "name": "Sample", "external_id": "123"},
    ))
    assert_provider_contract(provider, ctx.clock, [request])
    assert [call.method for call in calls] == ["POST", "PUT"]
    assert calls[1].url.endswith("/Contacts/123")
    assert json.loads(calls[0].body) == {"data": [{
        "Last_Name": "Contact", "First_Name": "Sample", "Email": "sample@example.invalid", "Phone": None,
    }], "trigger": []}
    with pytest.raises(ProviderUnavailable, match="erasure"):
        provider.run(request.model_copy(update={"records": (*request.records, {"erase": True})}))
    assert len(calls) == 2


@pytest.fixture
def scheduled_post():
    ctx = context(Buffer, channels={"linkedin_company": "channel-1"})
    request = c.PublishRequest(tenant_id=T, idempotency_key="schedule-1", channel=Channel.LINKEDIN_COMPANY,
                               channel_account_id=_id(11), variant_id=_id(12), approval_id=_id(13),
                               content_hash="a" * 64, text="Example post",
                               scheduled_for=ctx.clock.now() + timedelta(hours=1))
    send = SendContext(T, request.idempotency_key, request.channel.value, request.text,
                       sha256_hex(request.text.encode()), request.scheduled_for)
    return ctx, request, send


def test_buffer_contract_and_staging(scheduled_post):
    ctx, request, send = scheduled_post
    calls = []

    def fixture(call):
        calls.append(call)
        return BUFFER_OK

    provider = Buffer(ctx, transport=fixture)
    with pytest.raises(NotSent, match="publisher"):
        provider.run(request)
    with staged(replace(send, requested_at=ctx.clock.now())), pytest.raises(NotSent, match="staged time"):
        provider.run(request)
    with staged(send), pytest.raises(NotSent, match="approved text"):
        provider.run(request.model_copy(update={"text": "Changed text"}))
    assert not calls
    with staged(send):
        assert_provider_contract(provider, ctx.clock, [request])
    assert len(calls) == 1
    assert json.loads(calls[0].body)["variables"]["input"] == {
        "text": "Example post", "channelId": "channel-1", "schedulingType": "automatic",
        "mode": "customScheduled", "dueAt": request.scheduled_for.isoformat(),
    }


def test_buffer_missing_receipt_is_unknown(scheduled_post):
    ctx, request, send = scheduled_post
    provider = Buffer(ctx, transport=lambda _: RawReply(200, {"errors": [{"message": "fixture"}]}))
    with staged(send), pytest.raises(OutcomeUnknown):
        provider.run(request)


def test_default_providers_are_unavailable(scheduled_post):
    ctx, request, _ = scheduled_post
    with pytest.raises(ProviderUnavailable):
        Buffer(ctx).run(request)
    zoho_ctx = context(Zoho)
    with pytest.raises(ProviderUnavailable):
        Zoho(zoho_ctx).run(c.CrmSyncRequest(tenant_id=T, records=()))
