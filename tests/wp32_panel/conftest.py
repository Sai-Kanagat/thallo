"""WP-32 fixtures: the in-memory backend of WP-18 (a tenant, a founder, a fake clock, no network)
and helpers that build one brief with several pieces and publish them."""
from __future__ import annotations

from datetime import timedelta

from tests.wp18_measure.conftest import mem, no_network, verifier  # noqa: F401
from thallo.contracts.enums import Channel, FunnelStage, TouchKind
from thallo.contracts.ids import new_id
from thallo.contracts.models import Asset, Brief, Bundle, Idea, Publication, Touch, Variant
from thallo.contracts.states import BundleState, VariantState

CHANNEL = Channel.GOOGLE_BUSINESS_PROFILE


def make_brief(tx, clock, n=3, texts=None):
    """One brief with `n` unpublished pieces. Returns (brief, [variant ids])."""
    now, t = clock.now(), tx.tenant_id
    idea = tx.insert(Idea(id=new_id(clock), created_at=now, tenant_id=t, stage=FunnelStage.CONSIDERATION,
                          title="idea", rationale="r"))
    brief = tx.insert(Brief(id=new_id(clock), created_at=now, tenant_id=t, idea_id=idea.id, audience="a",
                            job_to_be_done="j", message="m", channels=[CHANNEL], call_to_action="c", language="it"))
    asset = tx.insert(Asset(id=new_id(clock), created_at=now, tenant_id=t, brief_id=brief.id, master_text="x"))
    bundle = tx.insert(Bundle(id=new_id(clock), created_at=now, tenant_id=t, asset_id=asset.id,
                              state=BundleState.IN_REVIEW, rule_version=1))
    ids = []
    for i in range(n):
        v = tx.insert(Variant(id=new_id(clock), created_at=now, tenant_id=t, bundle_id=bundle.id, channel=CHANNEL,
                              language="it", state=VariantState.APPROVED,
                              text=(texts[i] if texts else f"hook {i}"), task_type="post"))
        ids.append(v.id)
    return brief, ids


def go_live(tx, clock, variant_id, links, days_ago=0):
    """The piece went live `days_ago` days back (0: now) and drew `links` link touches in its first 14 days."""
    now, t = clock.now(), tx.tenant_id
    sent = now - timedelta(days=days_ago)
    tx.insert(Publication.model_construct(
        id=new_id(clock), created_at=now, tenant_id=t, variant_id=variant_id, approval_id=new_id(clock),
        connection_id=None, idempotency_key=new_id(clock), content_sha256="0" * 64, external_id=None, live_url=None,
        sent_at=sent, readback_at=None, readback_ok=None, readback_diff=None))
    for k in range(links):
        tx.insert(Touch(id=new_id(clock), created_at=now, tenant_id=t, kind=TouchKind.LINK, variant_id=variant_id,
                        occurred_at=sent + timedelta(days=1, minutes=k)))
    return sent
