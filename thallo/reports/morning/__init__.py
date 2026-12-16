# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""Tenant-scoped morning report, built only from rows already recorded by Thallo."""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from thallo.contracts.enums import OutcomeKind
from thallo.contracts.models import (
    Ad,
    AppUser,
    Booking,
    Campaign,
    Deal,
    Lead,
    MetricSnapshot,
    Outcome,
    Publication,
    SpendSnapshot,
    Tenant,
    Touch,
    TrackedLink,
    Variant,
)
from thallo.contracts.states import BookingState, LeadState

ACTIVE_LEADS = frozenset({LeadState.NEW, LeadState.ACKNOWLEDGED, LeadState.QUALIFYING, LeadState.ROUTED,
                          LeadState.NURTURING, LeadState.CONTACTED})
WINDOW_DAYS = 30


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _money(value: Decimal | None) -> str | None:
    return None if value is None else f"{value:.2f}"


def _local_bounds(now: datetime, timezone: str) -> tuple[date, datetime, datetime, datetime]:
    zone = ZoneInfo(timezone)
    today = now.astimezone(zone).date()
    yesterday = today - timedelta(days=1)
    day_start = datetime.combine(yesterday, time.min, tzinfo=zone).astimezone(UTC)
    day_end = datetime.combine(today, time.min, tzinfo=zone).astimezone(UTC)
    spend_start = datetime.combine(today - timedelta(days=WINDOW_DAYS - 1), time.min,
                                   tzinfo=zone).astimezone(UTC)
    return yesterday, day_start, day_end, spend_start


def _channel_for_touch(tx: Any, touch: Touch, ads: dict[str, Ad], campaigns: dict[str, Campaign]) -> str | None:
    ad_id = touch.ad_id
    if ad_id is None and touch.tracked_link_id:
        link = tx.get(TrackedLink, touch.tracked_link_id)
        ad_id = link.ad_id if link else None
    ad = ads.get(ad_id) if ad_id else None
    campaign = campaigns.get(ad.campaign_id) if ad else None
    return campaign.platform if campaign else None


def _outbound(tx: Any, now: datetime, start: datetime, end: datetime) -> list[dict[str, Any]]:
    variants = {row.id: row for row in tx.list_all(Variant)}
    publications = [row for row in tx.list_all(Publication)
                    if row.sent_at is not None and start <= row.sent_at < end]
    outbound = []
    for pub in sorted(publications, key=lambda row: row.sent_at or now, reverse=True):
        variant = variants.get(pub.variant_id)
        snapshots = [s for s in tx.list_all(MetricSnapshot, publication_id=pub.id) if s.pulled_at <= now]
        latest = max(snapshots, key=lambda row: (row.pulled_at, int(row.day)), default=None)
        outbound.append({
            "publication_id": pub.id,
            "channel": variant.channel.value if variant else "unknown",
            "sent_at": _iso(pub.sent_at),
            "text": ((variant.rendered_text or variant.text)[:240] if variant else "Published item"),
            "metrics": latest.metrics if latest else {},
            "missing_metrics": latest.missing if latest else [],
            "metrics_as_of": _iso(latest.pulled_at) if latest else None,
        })
    return outbound


def _attributed(tx: Any, campaigns: dict[str, Campaign], start: datetime,
                end: datetime) -> tuple[dict[str, Lead], dict[str, set[str]], dict[str, set[str]]]:
    ads = {row.id: row for row in tx.list_all(Ad)}
    touches = {row.id: row for row in tx.list_all(Touch)}
    leads = {row.id: row for row in tx.list_all(Lead)}
    campaign_leads: dict[str, set[str]] = defaultdict(set)
    lead_channels: dict[str, str] = {}
    for lead in leads.values():
        touch = touches.get(lead.first_touch_id) if lead.first_touch_id else None
        channel = _channel_for_touch(tx, touch, ads, campaigns) if touch else None
        if not channel or not touch:
            continue
        lead_channels[lead.id] = channel
        if lead.created_at < start or lead.created_at >= end:
            continue
        ad_id = touch.ad_id
        if ad_id is None and touch.tracked_link_id:
            link = tx.get(TrackedLink, touch.tracked_link_id)
            ad_id = link.ad_id if link else None
        ad = ads.get(ad_id) if ad_id else None
        if ad:
            campaign_leads[ad.campaign_id].add(lead.id)

    deals = {row.id: row for row in tx.list_all(Deal)}
    won_by_channel: dict[str, set[str]] = defaultdict(set)
    for outcome in tx.list_all(Outcome):
        if outcome.occurred_at < start or outcome.occurred_at >= end:
            continue
        deal = deals.get(outcome.deal_id)
        lead = leads.get(deal.lead_id) if deal else None
        if outcome.kind is OutcomeKind.WON and lead and lead.id in lead_channels:
            won_by_channel[lead_channels[lead.id]].add(lead.id)
    return leads, campaign_leads, won_by_channel


def _spend(tx: Any, start: datetime, end_date: date,
           campaigns: dict[str, Campaign]) -> tuple[dict[str, Decimal], dict[str, Decimal]]:
    by_channel: dict[str, Decimal] = defaultdict(Decimal)
    by_campaign: dict[str, Decimal] = defaultdict(Decimal)
    for row in tx.list_all(SpendSnapshot):
        if row.day < start.date() or row.day > end_date:
            continue
        campaign = campaigns.get(row.campaign_id)
        if campaign:
            by_channel[campaign.platform] += row.spend
            by_campaign[campaign.id] += row.spend
    return by_channel, by_campaign


def _costs(tenant: Tenant, spend: dict[str, Decimal], won: dict[str, set[str]]) -> list[dict[str, Any]]:
    out = []
    for channel in sorted(set(spend) | set(won)):
        total, customers = spend.get(channel), len(won.get(channel, set()))
        out.append({"channel": channel, "spend": _money(total), "won_customers": customers,
                    "cost_per_customer": _money(total / customers) if total is not None and customers else None,
                    "currency": tenant.currency, "window_days": WINDOW_DAYS,
                    "attribution": "first touch through an ad to its campaign platform"})
    return out


def _waiting(tx: Any, now: datetime, leads: dict[str, Lead]) -> list[dict[str, Any]]:
    users = {row.id: row for row in tx.list_all(AppUser)}
    waiting = []
    for lead in leads.values():
        if lead.state not in ACTIVE_LEADS or lead.first_response_at is not None:
            continue
        user = users.get(lead.owner_id) if lead.owner_id else None
        age = max(0, int((now - lead.created_at).total_seconds() // 3600))
        waiting.append({"kind": "unanswered_lead", "lead_id": lead.id, "state": lead.state.value,
                        "owner": user.display_name if user else "Unassigned", "created_at": _iso(lead.created_at),
                        "waiting_hours": age})
    for booking in tx.list_all(Booking):
        if booking.state is not BookingState.BOOKED or booking.starts_at < now:
            continue
        lead = leads.get(booking.lead_id)
        user = users.get(lead.owner_id) if lead and lead.owner_id else None
        waiting.append({"kind": "upcoming_booking", "lead_id": lead.id if lead else None,
                        "state": booking.state.value, "owner": user.display_name if user else "Unassigned",
                        "created_at": _iso(booking.starts_at), "waiting_hours": 0, "booking_kind": booking.kind})
    waiting.sort(key=lambda row: (row["kind"] != "unanswered_lead", row["created_at"] or ""))
    return waiting


def _leaks(tenant: Tenant, campaigns: dict[str, Campaign], spend: dict[str, Decimal],
           campaign_leads: dict[str, set[str]]) -> list[dict[str, Any]]:
    return [{"kind": "spend_without_leads", "campaign_id": campaign_id, "campaign": campaigns[campaign_id].name,
             "channel": campaigns[campaign_id].platform, "spend": _money(amount), "currency": tenant.currency}
            for campaign_id, amount in spend.items() if amount > 0 and not campaign_leads.get(campaign_id)]


def build(tx: Any, now: datetime, tenant_id: str) -> dict[str, Any]:
    """Return yesterday's activity, a 30-day cost view and current owner queues.

    ``tx`` must be opened through the authenticated tenant transaction. ``now`` comes from the
    application Clock. A missing metric, attribution or quote table remains explicitly missing.
    """
    tenant = tx.get(Tenant, tenant_id)
    if tenant is None:
        raise ValueError("tenant is not available in this transaction")
    report_day, day_start, day_end, spend_start = _local_bounds(now, tenant.timezone)
    campaigns = {row.id: row for row in tx.list_all(Campaign)}
    local_today = now.astimezone(ZoneInfo(tenant.timezone)).date()
    window_end = datetime.combine(local_today + timedelta(days=1), time.min,
                                  tzinfo=ZoneInfo(tenant.timezone)).astimezone(UTC)
    leads, campaign_leads, won = _attributed(tx, campaigns, spend_start, window_end)
    spent_by_channel, spent_by_campaign = _spend(tx, spend_start, local_today, campaigns)
    waiting = _waiting(tx, now, leads)
    return {
        "business": tenant.name, "currency": tenant.currency, "timezone": tenant.timezone,
        "as_of": _iso(now), "report_day": report_day.isoformat(),
        "outbound": _outbound(tx, now, day_start, day_end),
        "cost_per_customer": _costs(tenant, spent_by_channel, won), "waiting": waiting,
        "leaks": _leaks(tenant, campaigns, spent_by_campaign, campaign_leads),
        "unanswered_leads": sum(row["kind"] == "unanswered_lead" for row in waiting),
        "quote_tracking": {"available": False, "expired_quotes": None},
        "windows": {"outbound": "previous local calendar day", "cost_and_leaks_days": WINDOW_DAYS,
                    "cost_window_start": spend_start.date().isoformat()},
    }


__all__ = ["WINDOW_DAYS", "build"]
