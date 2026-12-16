# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""LinkedIn Marketing API. Shapes from memory, unverified (see base.py).
  POST /rest/adAccounts/{account}/adCampaigns/{id}   partial update: dailyBudget (signed) or status PAUSED
  GET  /rest/adAnalytics                             spend per day in the account currency
  POST /rest/conversionEvents                        hashed outcomes
Creating a campaign needs a budget here, so it stays a checklist step.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from pydantic import Field

from thallo.connections.registry import ProviderContext, ProviderRegistry
from thallo.connections.secret import Secret
from thallo.contracts import connection as c
from thallo.contracts.enums import Capability, ConnectionMode
from thallo.providers.ads.base import AdsFailed, AdsProvider, BaseSettings, rows_of

BASE = "https://api.linkedin.com/rest"


class LinkedInSettings(BaseSettings):
    conversion_rules: dict[str, str] = Field(default_factory=dict, description="kind to conversion rule id")


class LinkedInAds(AdsProvider):
    name = "linkedin"
    settings_model = LinkedInSettings
    actions = frozenset(c.AdsAction) - {c.AdsAction.CREATE_PAUSED}
    _method: str | None = None

    def _headers(self) -> dict[str, str | Secret]:
        h: dict[str, str | Secret] = {"LinkedIn-Version": "202510", "X-Restli-Protocol-Version": "2.0.0"}
        if self._method:
            h["X-RestLi-Method"] = self._method
        return h

    def _patch(self, r: c.AdsRequest, fields: dict[str, Any]) -> None:
        self._method = "PARTIAL_UPDATE"
        try:
            self._call("POST", f"{BASE}/adAccounts/{self.settings.account_id}/adCampaigns/{r.campaign_external_id}",
                       {"patch": {"$set": fields}})
        finally:
            self._method = None

    def pause(self, r: c.AdsRequest) -> c.AdsResult:
        self._patch(r, {"status": "PAUSED"})
        return c.AdsResult(status="paused")

    def apply_signed(self, r: c.AdsRequest) -> c.AdsResult:
        self._patch(r, {"dailyBudget": {"amount": f"{r.to_daily:.2f}", "currencyCode": r.currency}})
        return c.AdsResult(status="applied")

    def pull_spend(self, r: c.AdsRequest) -> c.AdsResult:
        d = self.clock.now().date() - timedelta(days=29)
        body = self._call("GET", f"{BASE}/adAnalytics?q=analytics&pivot=CAMPAIGN&timeGranularity=DAILY"
                                 f"&dateRange=(start:(year:{d.year},month:{d.month},day:{d.day}))"
                                 f"&campaigns=List(urn%3Ali%3AsponsoredCampaign%3A{r.campaign_external_id})"
                                 "&fields=dateRange,costInLocalCurrency,impressions,clicks")
        out = []
        for x in rows_of(body, "elements"):
            s = (x.get("dateRange") or {}).get("start") or {}
            try:
                day = f"{int(s['year']):04d}-{int(s['month']):02d}-{int(s['day']):02d}"
            except (KeyError, TypeError, ValueError):
                raise AdsFailed("LinkedIn's spend row was not understood") from None
            out.append(self.spend_row(r, day, x.get("costInLocalCurrency"), x.get("impressions"), x.get("clicks")))
        return c.AdsResult(status="pulled", rows=tuple(out))

    def upload(self, r: c.AdsRequest) -> c.AdsResult:
        elements = []
        for e in self.events(r):
            rule = self.settings.conversion_rules.get(e["kind"], "")
            if not (rule.isascii() and rule.isdigit()):
                raise AdsFailed("a conversion rule id is missing in settings; nothing was sent")
            if not e.get("email_sha256"):
                continue
            row: dict[str, Any] = {"conversion": f"urn:lla:llaPartnerConversion:{rule}", "eventId": e["event_id"],
                                   "conversionHappenedAt": int(datetime.fromisoformat(e["at"]).timestamp() * 1000),
                                   "user": {"userIds": [{"idType": "SHA256_EMAIL", "idValue": e["email_sha256"]}]}}
            if e.get("value") is not None:
                row["conversionValue"] = {"currencyCode": e["currency"], "amount": e["value"]}
            elements.append(row)
        if not elements:
            raise AdsFailed("no outcome had a hashed email; nothing was sent")
        for row in elements:
            self._call("POST", f"{BASE}/conversionEvents", row)
        return c.AdsResult(status="uploaded", rows=({"received": len(elements)},))


def create(ctx: ProviderContext, transport: Any = None, environ: Any = None) -> LinkedInAds:
    return LinkedInAds(ctx, transport=transport, environ=environ)


def register(registry: ProviderRegistry) -> None:
    registry.register(Capability.ADS, "linkedin", ConnectionMode.HOSTED, create, settings_schema=LinkedInSettings)
