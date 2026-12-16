# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Zoho CRM v8 contact creation and update through an injected fixture transport."""
from __future__ import annotations

import json
import re
from collections.abc import Callable
from decimal import Decimal

from thallo.connections.errors import ConnectionsError, InvalidConnection, ProviderUnavailable
from thallo.connections.registry import ProviderContext, ProviderRegistry
from thallo.contracts import connection as c
from thallo.contracts.enums import Capability, ConnectionMode
from thallo.contracts.testing.mocks import MockProvider
from thallo.providers.publishing.postiz_base import RawCall, RawReply

CONTACTS = "https://www.zohoapis.com/crm/v8/Contacts"
CONTACT_ID = re.compile(r"[0-9]{1,30}")


class Zoho:
    capability = Capability.CRM
    name = "zoho"
    mode = ConnectionMode.HOSTED

    def __init__(self, ctx: ProviderContext, *, transport: Callable[[RawCall], RawReply] | None = None):
        self.ctx = ctx
        self.transport = transport

    def describe(self) -> c.ProviderInfo:
        return c.ProviderInfo(capability=self.capability, name=self.name, mode=self.mode,
                              limits={"fixture_only": True}, sends_externally=True,
                              licence_note="Zoho CRM terms apply to a live integration")

    def health(self) -> c.Health:
        return c.Health(connected=self.transport is not None, checked_at=self.ctx.clock.now(),
                        detail="Fixture transport" if self.transport else "Use the manual CSV connection")

    def estimate(self, request: c.Request) -> c.Estimate:
        c.check_request(self, request)
        if request.tenant_id != self.ctx.tenant_id:
            raise InvalidConnection("this connection belongs to another tenant")
        if self.transport is None:
            raise ProviderUnavailable("Zoho fixture transport is disabled")
        assert isinstance(request, c.CrmSyncRequest)
        for record in request.records:
            external_id = record.get("external_id")
            if record.get("erase"):
                raise ProviderUnavailable("Zoho erasure requires manual handling")
            if external_id is not None and (
                not isinstance(external_id, str) or not CONTACT_ID.fullmatch(external_id)
            ):
                raise InvalidConnection("invalid Zoho contact id")
            if not isinstance(record.get("thallo_id"), str) or not record["thallo_id"]:
                raise InvalidConnection("missing Thallo contact id")
            if not isinstance(record.get("name"), str) or not record["name"].strip():
                raise ProviderUnavailable("Zoho contact sync requires a name; use manual CSV")
            if any(record.get(field) is not None and not isinstance(record[field], str)
                   for field in ("email", "phone")):
                raise InvalidConnection("Zoho email and phone must be strings")
        return c.Estimate(cost_eur=Decimal(0), seconds=float(len(request.records)))

    def run(self, request: c.Request) -> c.RunResult:
        estimate = self.estimate(request)
        c.check_cap(estimate, request)
        assert isinstance(request, c.CrmSyncRequest)
        assert self.transport is not None
        ids: dict[str, str] = {}
        for record in request.records:
            external_id = record.get("external_id")
            name = record["name"].strip().rsplit(maxsplit=1)
            fields = {"Last_Name": name[-1], "First_Name": name[0] if len(name) > 1 else None,
                      "Email": record.get("email") or None, "Phone": record.get("phone") or None}
            method, url = ("PUT", f"{CONTACTS}/{external_id}") if external_id else ("POST", CONTACTS)
            body = json.dumps({"data": [fields], "trigger": []}).encode()
            try:
                reply = self.transport(RawCall(method, url, body, "application/json"))
                rows = reply.body.get("data") if isinstance(reply.body, dict) else None
                row = rows[0] if isinstance(rows, list) and len(rows) == 1 else None
                details = row.get("details") if isinstance(row, dict) and row.get("status") == "success" else None
                confirmed = details.get("id") if isinstance(details, dict) else None
                if (not 200 <= reply.status < 300 or not isinstance(confirmed, str)
                        or not CONTACT_ID.fullmatch(confirmed) or (external_id and confirmed != external_id)):
                    raise ConnectionsError("Zoho did not confirm the contact; check before retrying")
            except ConnectionsError:
                if not ids:
                    raise ConnectionsError("Zoho contact write was not confirmed; check before retrying") from None
                break  # return only the confirmed writes to the sync ledger
            ids[record["thallo_id"]] = confirmed
        return c.RunResult(output=c.CrmSyncResult(synced=len(ids), external_ids=ids), cost_eur=estimate.cost_eur,
                           provenance=c.Provenance(made_by="provider", provider=self.name, mode=self.mode,
                                                   made_at=self.ctx.clock.now()))

    def mock(self) -> MockProvider:
        return MockProvider(self.capability, self.ctx.clock, name="mock-zoho")


def register(registry: ProviderRegistry) -> None:
    registry.register(Capability.CRM, Zoho.name, Zoho.mode, Zoho)
