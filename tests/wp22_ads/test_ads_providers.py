"""Contract suite and hand-written replies (shapes from memory, not captured live). No sockets."""
from __future__ import annotations

import json
import os
import socket
from decimal import Decimal as D

import pytest

from thallo.connections import InMemorySecretStore, KeyRing, ProviderContext, ProviderUnavailable, Vault
from thallo.contracts import connection as c
from thallo.contracts.clock import FAKE_EPOCH, FakeClock
from thallo.contracts.enums import Capability, ConnectionMode
from thallo.contracts.models import Connection
from thallo.contracts.testing.contract_suite import assert_provider_contract
from thallo.contracts.testing.samples import T, _id
from thallo.providers.ads import base, google_ads, linkedin, meta
from thallo.providers.publishing.postiz_base import RawReply

ON = {"THALLO_ADS_LIVE": "1"}
MODS = {"meta": meta, "google_ads": google_ads, "linkedin": linkedin}
EXTRA = {"meta": {"dataset_id": "9"}, "google_ads": {"conversion_actions": {"won": "7"}},
         "linkedin": {"conversion_rules": {"won": "7"}}}
GOOGLE_CAMPAIGN = {"results": [{"customer": {"currencyCode": "EUR"}, "campaignBudget": {
    "resourceName": "customers/55/campaignBudgets/8", "explicitlyShared": False, "referenceCount": "1"}}]}


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("outside call attempted")
    for name in ("socket", "create_connection", "getaddrinfo"):
        monkeypatch.setattr(socket, name, boom)


def answer(call):
    body = json.loads(call.body) if call.body else {}
    u = call.url
    if "insights" in u:
        return {"data": [{"date_start": "2026-01-01", "spend": "12.5", "impressions": "10", "clicks": "1",
                          "account_currency": "EUR"}]}
    if "adAnalytics" in u:
        return {"elements": [{"dateRange": {"start": {"year": 2026, "month": 1, "day": 1}},
                              "costInLocalCurrency": "12.5", "impressions": 10, "clicks": 1}]}
    if "googleAds:search" in u:
        return GOOGLE_CAMPAIGN if "campaign_budget" in body["query"] else {"results": [{
            "segments": {"date": "2026-01-01"}, "customer": {"currencyCode": "EUR"},
            "metrics": {"costMicros": "12500000", "impressions": "10", "clicks": "1"}}]}
    if u.endswith(":mutate"):
        return {"results": [{"resourceName": body["operations"][0]["update"]["resourceName"]}]}
    if u.endswith("uploadClickConversions"):
        return {"results": [{}] * len(body["conversions"])}
    if u.endswith("/events"):
        return {"events_received": len(body["data"])}
    if u.endswith("/campaigns"):
        return {"id": "777"}
    return {"success": True}


def provider(name, *, env=ON, secret="fake", reply=answer, **settings):
    clock = FakeClock(FAKE_EPOCH)
    vault = Vault(KeyRing(os.urandom(32)), InMemorySecretStore(), clock)
    if name == "google_ads" and secret:
        secret = json.dumps({"access_token": "fake", "developer_token": "fake2"})
    row = Connection(id=_id(71), created_at=clock.now(), tenant_id=T, capability=Capability.ADS, provider=name,
                     mode=ConnectionMode.HOSTED,
                     settings={"account_id": "55", "currency": "EUR", **EXTRA[name], **settings},
                     secret_ref=vault.put(T, secret) if secret else None)
    calls = []

    def transport(call):
        calls.append(call)
        r = reply(call)
        return r if isinstance(r, RawReply) else RawReply(200, r)
    return MODS[name].create(ProviderContext(T, row, clock, vault), transport=transport, environ=env), calls, clock


def req(name, action, **kw):
    return c.AdsRequest(tenant_id=T, idempotency_key="k", action=action, platform=name,
                        campaign_external_id="123", **kw)


def signed(name, amount="20.50", currency="EUR"):
    return req(name, c.AdsAction.APPLY_SIGNED, spend_proposal_id=_id(1), approval_id=_id(2),
               approved_content_hash="a" * 64, to_daily=D(amount), currency=currency)


def outcome(name, **kw):
    return req(name, c.AdsAction.UPLOAD_OUTCOMES, payload={"events": [{
        "kind": "won", "event_id": "e1", "at": "2026-01-01T10:00:00+00:00", "email_sha256": "b" * 64,
        "phone_sha256": None, "value": "900.00", "currency": "EUR", **kw}]})


@pytest.mark.parametrize("name", MODS)
def test_contract_and_every_action(name):
    p, calls, clock = provider(name)
    reqs = [req(name, c.AdsAction.PAUSE), signed(name), req(name, c.AdsAction.PULL_SPEND), outcome(name)]
    assert_provider_contract(p, clock, reqs)
    assert [p.run(r).output.status for r in reqs] == ["paused", "applied", "pulled", "uploaded"]
    (row,) = p.run(reqs[2]).output.rows
    assert row["date"] == "2026-01-01" and D(row["spend"]) == D("12.5") and row["campaign_id"] == "123"
    sent = " ".join((x.body or b"").decode() for x in calls)
    assert "ACTIVE" not in sent and "ENABLED" not in sent and "@" not in sent
    assert any(v in sent for v in ("2050", "20500000", "20.50"))
    assert p.describe().limits["can_enable"] is False


def test_meta_creates_paused_whatever_the_payload_says():
    p, calls, _ = provider("meta")
    out = p.run(req("meta", c.AdsAction.CREATE_PAUSED, payload={"name": "x", "role": "boost"})).output
    assert out.rows[0]["campaign_external_id"] == "777"
    body = json.loads(calls[-1].body)
    assert body["status"] == "PAUSED" and not [k for k in body if "budget" in k]


@pytest.mark.parametrize("name", MODS)
def test_everything_unready_falls_to_the_checklist(name):
    r = req(name, c.AdsAction.PAUSE)
    for p in (provider(name, env={})[0], provider(name, secret=None)[0], provider(name, account_id="../x")[0]):
        with pytest.raises(ProviderUnavailable):
            p.estimate(r)
    p = provider(name)[0]
    other = "linkedin" if name == "meta" else "meta"
    for bad in (req(other, c.AdsAction.PAUSE), signed(name, currency="USD"), signed(name, "20.505"),
                c.AdsRequest(tenant_id=T, action=c.AdsAction.PAUSE, platform=name, campaign_external_id="1/../2")):
        with pytest.raises(ProviderUnavailable):
            p.estimate(bad)
    if name != "meta":
        with pytest.raises(ProviderUnavailable):
            p.estimate(req(name, c.AdsAction.CREATE_PAUSED))


@pytest.mark.parametrize("name", MODS)
def test_bad_answers_and_raw_contacts_fail_without_quoting(name):
    p = provider(name, reply=lambda _c: RawReply(500, {"error": "secret words"}))[0]
    with pytest.raises(base.AdsFailed) as e:
        p.run(req(name, c.AdsAction.PAUSE))
    assert "secret" not in str(e.value)
    with pytest.raises(base.AdsFailed):
        provider(name)[0].run(outcome(name, email_sha256="lead@example.test"))


def test_google_refuses_a_shared_budget():
    shared = json.loads(json.dumps(GOOGLE_CAMPAIGN))
    shared["results"][0]["campaignBudget"]["explicitlyShared"] = True
    p, calls, _ = provider("google_ads", reply=lambda call: shared)
    with pytest.raises(base.AdsFailed):
        p.run(signed("google_ads"))
    assert len(calls) == 1


def test_extra_headers_reach_the_socket_layer_only():
    seen = {}

    class Inner:
        def request(self, m, path, body=None, headers=None):
            seen.update(headers)
    base._Conn(Inner(), {"developer-token": base.Secret("fake")}).request("GET", "/", headers={"a": "b"})
    assert seen == {"a": "b", "developer-token": "fake"}
