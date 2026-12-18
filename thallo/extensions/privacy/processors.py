"""Which outside parties each provider shares data with. Static data, read from the provider modules.

Keyed by (capability, provider), the same key as the providers registry. A test fails when a registered
provider has no entry here, and when an entry names a provider that is not registered.

What this holds, and what it does not:
- `party` and `endpoint` are the vendor and the host the provider's own code names (a constant, a documented
  base URL, or the environment variable the operator sets). Where the host comes from operator
  configuration, `party` says so instead of guessing a vendor.
- `receives` is the kind of data the capability sends, as the code and its docstrings show. It is not a
  data processing agreement: sub-processors, legal entities, regions and contract terms are not in the code
  and are not stated here. The client's own processor list needs them from each vendor.
- A provider with no entry in `NONE` below sends nothing outside this system: manual (a person does it), mock,
  and local (in-process or loopback).
"""
from __future__ import annotations

from dataclasses import dataclass

from thallo.contracts.enums import Capability as C


@dataclass(frozen=True)
class Processor:
    party: str
    endpoint: str
    receives: str


_MSG = "recipient address or number and message text"
_PUB = "post text and media the person approved for publication"
_CRM = "name, email, phone, pipeline stage and won amount (and an erase record on request)"
_ADS = "campaign settings and spend queries; hashed outcomes where the module uploads them"
_READ = "read-only metric queries for the client's own property"
_CAL = "slot start, end and title of the planner entry"
_BOOK = "booking page and availability queries; the visitor books on the vendor's page"
_TEXT = "prompt text and untrusted_data text of each request"
_AUDIO = "the recording the client's owner made"
_OPERATOR = "operator-configured endpoint"

# (capability, provider) -> processors. An empty tuple is deliberate: nothing leaves.
PROCESSORS: dict[tuple[str, str], tuple[Processor, ...]] = {
    (C.ADS.value, "google_ads"): (Processor("Google", "googleads.googleapis.com", _ADS),),
    (C.ADS.value, "linkedin"): (Processor("LinkedIn", "api.linkedin.com", _ADS),),
    (C.ADS.value, "meta"): (Processor("Meta", "graph.facebook.com", _ADS),),
    (C.ANALYTICS.value, "ga4"): (Processor("Google", "analyticsdata.googleapis.com", _READ),),
    (C.ANALYTICS.value, "plausible"): (Processor("Plausible", "plausible.io", _READ),),
    (C.ANALYTICS.value, "postiz_analytics"): (Processor("Postiz", "api.postiz.com", _READ),),
    (C.ANALYTICS.value, "search_console"): (Processor("Google", "searchconsole.googleapis.com", _READ),),
    (C.BOOKING.value, "calcom"): (Processor("Cal.com", "api.cal.com", _BOOK),),
    (C.BOOKING.value, "calendly"): (Processor("Calendly", "api.calendly.com", _BOOK),),
    (C.CALENDAR.value, "google_calendar"): (Processor("Google", "www.googleapis.com/calendar", _CAL),),
    (C.CALENDAR.value, "notion_calendar"): (Processor("Notion", "api.notion.com", _CAL),),
    (C.CRM.value, "hubspot"): (Processor("HubSpot", "api.hubapi.com", _CRM),),
    (C.CRM.value, "zoho"): (Processor("Zoho", "www.zohoapis.com", _CRM),),
    (C.IMAGE.value, "generated_hosted"): (
        Processor("operator-chosen image vendor", "THALLO_IMAGE_GEN_ORIGINS", "image prompt text"),),
    (C.IMAGE.value, "stock"): (Processor("Pexels", "api.pexels.com", "search words for stock photos"),),
    (C.MESSAGING.value, "resend"): (Processor("Resend", "api.resend.com", _MSG),),
    (C.MESSAGING.value, "smtp"): (Processor("operator-configured mail server", "THALLO_SMTP_ORIGIN", _MSG),),
    (C.MESSAGING.value, "whatsapp_cloud"): (Processor("Meta", "graph.facebook.com", _MSG),),
    (C.PUBLISHING.value, "buffer"): (Processor("Buffer", "api.buffer.com", _PUB),),
    (C.PUBLISHING.value, "google_business_profile"): (Processor("Google", "mybusiness.googleapis.com", _PUB),),
    (C.PUBLISHING.value, "postiz_hosted"): (Processor("Postiz", "api.postiz.com", _PUB),),
    (C.PUBLISHING.value, "postiz_self_hosted"): (
        Processor(_OPERATOR, "THALLO_POSTIZ_SELF_HOSTED_ORIGIN", _PUB),),
    (C.TEXT.value, "claude"): (Processor("Anthropic", "api.anthropic.com", _TEXT),),
    (C.TEXT.value, "gemini"): (Processor("Google", "generativelanguage.googleapis.com", _TEXT),),
    (C.TEXT.value, "openai_compatible"): (
        Processor("vendor named by the connection's preset or base_url, allowed by the operator",
                  "THALLO_OPENAI_COMPATIBLE_ORIGINS", _TEXT),),
    (C.TRANSCRIPTION.value, "hosted"): (Processor("operator-allowed vendor", "THALLO_TRANSCRIPTION_ORIGINS", _AUDIO),),
    (C.VIDEO.value, "generated_hosted"): (
        Processor("operator-chosen video vendor", "THALLO_VIDEO_GEN_ORIGINS", "video prompt text"),),
}

# Registered providers that send nothing outside this system, by mode: manual, mock, local.
NONE: tuple[tuple[str, str], ...] = (
    (C.ADS.value, "manual"), (C.ADS.value, "mock"),
    (C.ANALYTICS.value, "csv_import"), (C.ANALYTICS.value, "manual"), (C.ANALYTICS.value, "mock"),
    (C.ANALYTICS.value, "own_logs"),
    (C.AUTOMATION_HOOKS.value, "manual"), (C.AUTOMATION_HOOKS.value, "mock"),
    (C.BOOKING.value, "manual"), (C.BOOKING.value, "mock"), (C.BOOKING.value, "slot_list"),
    (C.CALENDAR.value, "manual"), (C.CALENDAR.value, "mock"),
    (C.CRM.value, "manual"), (C.CRM.value, "mock"),
    (C.IMAGE.value, "generated_local"), (C.IMAGE.value, "manual"), (C.IMAGE.value, "mock"),
    (C.IMAGE.value, "template_render"),
    (C.MESSAGING.value, "manual"), (C.MESSAGING.value, "mock"),
    (C.NOTIFICATIONS.value, "manual"), (C.NOTIFICATIONS.value, "mock"),
    (C.PUBLISHING.value, "manual"), (C.PUBLISHING.value, "mock"),
    (C.RESEARCH.value, "manual"), (C.RESEARCH.value, "market_fixtures"), (C.RESEARCH.value, "market_manual"),
    (C.RESEARCH.value, "mock"),
    (C.STORAGE.value, "manual"), (C.STORAGE.value, "mock"),
    (C.TEXT.value, "local"), (C.TEXT.value, "manual"), (C.TEXT.value, "mock"),
    (C.TRANSCRIPTION.value, "local"), (C.TRANSCRIPTION.value, "manual"), (C.TRANSCRIPTION.value, "mock"),
    (C.VIDEO.value, "ffmpeg"), (C.VIDEO.value, "manual"), (C.VIDEO.value, "mock"), (C.VIDEO.value, "template_render"),
    (C.VOICEOVER.value, "manual"), (C.VOICEOVER.value, "mock"),
)


def known(capability: str, provider: str) -> bool:
    return (capability, provider) in PROCESSORS or (capability, provider) in NONE


def processors_of(capability: str, provider: str) -> tuple[Processor, ...] | None:
    """The outside parties for one provider, an empty tuple when it sends nothing out, or None when this
    list does not know the provider (a provider added without an entry: shown as unlisted, never as safe)."""
    if (capability, provider) in PROCESSORS:
        return PROCESSORS[(capability, provider)]
    return () if (capability, provider) in NONE else None


def connection_processors(connections: list) -> list[dict]:
    """One row per configured connection: what it is and who it shares data with."""
    out = []
    for c in sorted(connections, key=lambda c: (c.capability.value, c.priority, c.provider, c.id)):
        found = processors_of(c.capability.value, c.provider)
        out.append({"connection_id": c.id, "capability": c.capability.value, "provider": c.provider,
                    "mode": c.mode.value, "enabled": c.enabled, "listed": found is not None,
                    "processors": [{"party": p.party, "endpoint": p.endpoint, "receives": p.receives}
                                   for p in (found or ())]})
    return out


__all__ = ["NONE", "PROCESSORS", "Processor", "connection_processors", "known", "processors_of"]
