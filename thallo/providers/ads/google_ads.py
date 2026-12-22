# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Google Ads API. Shapes from memory, unverified (see base.py).
The vault holds one JSON secret: {"access_token": "...", "developer_token": "..."}.
  POST customers/{id}/googleAds:search            spend per day, and the campaign's own budget
  POST customers/{id}/campaignBudgets:mutate      the signed amount; a shared budget is refused
  POST customers/{id}/campaigns:mutate            status PAUSED only
  POST customers/{id}:uploadClickConversions      hashed outcomes
Creating a campaign needs a budget here, so it stays a checklist step.
"""
from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

from pydantic import Field

from thallo.connections.registry import ProviderContext, ProviderRegistry
from thallo.connections.secret import Secret
from thallo.contracts import connection as c
from thallo.contracts.enums import Capability, ConnectionMode
from thallo.providers.ads.base import AdsFailed, AdsProvider, BaseSettings, rows_of

BASE = "https://googleads.googleapis.com/v26/customers"


class GoogleSettings(BaseSettings):
    conversion_actions: dict[str, str] = Field(default_factory=dict, description="kind to conversion action id")


class GoogleAds(AdsProvider):
    name = "google_ads"
    settings_model = GoogleSettings
    actions = frozenset(c.AdsAction) - {c.AdsAction.CREATE_PAUSED}

    def _parts(self) -> dict[str, str]:
        try:
            parts = json.loads(super()._token().reveal())
            if not isinstance(parts, dict) or not all(isinstance(parts.get(k), str) and parts[k] for k in
                                                      ("access_token", "developer_token")):
                raise ValueError
        except ValueError:
            raise AdsFailed("the stored Google secret is not in the expected form") from None
        return parts

    def _token(self) -> Secret:
        return Secret(self._parts()["access_token"])

    def _headers(self) -> dict[str, str | Secret]:
        return {"developer-token": Secret(self._parts()["developer_token"])}

    @property
    def root(self) -> str:
        return f"{BASE}/{self.settings.account_id}"

    def _search(self, query: str) -> list[dict[str, Any]]:
        body = self._call("POST", f"{self.root}/googleAds:search", {"query": query})
        if isinstance(body, dict) and body.get("nextPageToken"):
            raise AdsFailed("more pages than expected; import the CSV")
        return [] if body == {} else rows_of(body, "results")

    def pause(self, r: c.AdsRequest) -> c.AdsResult:
        name = f"customers/{self.settings.account_id}/campaigns/{r.campaign_external_id}"
        body = self._call("POST", f"{self.root}/campaigns:mutate", {"operations": [
            {"update": {"resourceName": name, "status": "PAUSED"}, "updateMask": "status"}]})
        if [x.get("resourceName") for x in rows_of(body, "results")] != [name]:
            raise AdsFailed("Google did not confirm the pause")
        return c.AdsResult(status="paused")

    def apply_signed(self, r: c.AdsRequest) -> c.AdsResult:
        assert r.to_daily is not None
        found = self._search("SELECT campaign.id, customer.currency_code, campaign_budget.resource_name, "
                             "campaign_budget.explicitly_shared, campaign_budget.reference_count FROM campaign "
                             f"WHERE campaign.id = {r.campaign_external_id}")
        if len(found) != 1:
            raise AdsFailed("Google did not return exactly one campaign")
        b, cur = found[0].get("campaignBudget") or {}, (found[0].get("customer") or {}).get("currencyCode")
        name = str(b.get("resourceName") or "")
        prefix = f"customers/{self.settings.account_id}/campaignBudgets/"
        if cur != self.settings.currency or b.get("explicitlyShared") is not False \
                or str(b.get("referenceCount")) != "1" or not name.startswith(prefix) \
                or not name[len(prefix):].isdigit():
            raise AdsFailed("the campaign's budget is shared or not in the signed currency; change it by hand")
        body = self._call("POST", f"{self.root}/campaignBudgets:mutate", {"operations": [
            {"update": {"resourceName": name, "amountMicros": str(int(r.to_daily * 1_000_000))},
             "updateMask": "amount_micros"}]})
        if [x.get("resourceName") for x in rows_of(body, "results")] != [name]:
            raise AdsFailed("Google did not confirm the budget")
        return c.AdsResult(status="applied")

    def pull_spend(self, r: c.AdsRequest) -> c.AdsResult:
        out = []
        for x in self._search("SELECT segments.date, metrics.cost_micros, metrics.impressions, metrics.clicks, "
                              "customer.currency_code FROM campaign WHERE segments.date DURING LAST_30_DAYS "
                              f"AND campaign.id = {r.campaign_external_id}"):
            m = x.get("metrics") or {}
            micros = str(m.get("costMicros"))
            if not micros.isascii() or not micros.isdigit() \
                    or (x.get("customer") or {}).get("currencyCode") != self.settings.currency:
                raise AdsFailed("Google's spend row was not understood")
            spend = (Decimal(micros) / 1_000_000).quantize(Decimal("0.0001"))
            out.append(self.spend_row(r, (x.get("segments") or {}).get("date"), str(spend), m.get("impressions"),
                                      m.get("clicks")))
        return c.AdsResult(status="pulled", rows=tuple(out))

    def upload(self, r: c.AdsRequest) -> c.AdsResult:
        conv = []
        for e in self.events(r):
            action = self.settings.conversion_actions.get(e["kind"], "")
            if not (action.isascii() and action.isdigit()):
                raise AdsFailed("a conversion action id is missing in settings; nothing was sent")
            ids = [{k: e[f]} for k, f in (("hashedEmail", "email_sha256"), ("hashedPhoneNumber", "phone_sha256"))
                   if e.get(f)]
            root = f"customers/{self.settings.account_id}"
            row: dict[str, Any] = {"conversionAction": f"{root}/conversionActions/{action}",
                                   "conversionDateTime": e["at"][:19].replace("T", " ") + "+00:00",
                                   "orderId": e["event_id"], "userIdentifiers": ids}
            if e.get("value") is not None:
                row |= {"conversionValue": float(e["value"]), "currencyCode": e["currency"]}
            conv.append(row)
        body = self._call("POST", f"{self.root}:uploadClickConversions", {"conversions": conv, "partialFailure": True})
        if not isinstance(body, dict) or body.get("partialFailureError") or len(body.get("results") or []) != len(conv):
            raise AdsFailed("Google did not accept every outcome")
        return c.AdsResult(status="uploaded", rows=({"received": len(conv)},))


def create(ctx: ProviderContext, transport: Any = None, environ: Any = None) -> GoogleAds:
    return GoogleAds(ctx, transport=transport, environ=environ)


def register(registry: ProviderRegistry) -> None:
    registry.register(Capability.ADS, "google_ads", ConnectionMode.HOSTED, create, settings_schema=GoogleSettings)
