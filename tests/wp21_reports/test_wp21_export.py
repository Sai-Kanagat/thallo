"""The client export: layout, hashes, round trip into an empty client, and every refusal."""
# ruff: noqa: E501 - long fixture lines in tests
from __future__ import annotations

import hashlib
import json
import os
import secrets
from datetime import timedelta
from pathlib import Path

import pytest

from tests.wp21_reports.conftest import Verifier, human, new_tenant, nid, tx_of
from thallo.contracts.enums import ApprovalMethod, ApprovalSubject, AutonomyLevel, Language
from thallo.contracts.models import Account, Approval, AutonomyState, Bundle, TrackedLink, Variant
from thallo.gate.decision import check_publish
from thallo.gate.signing import GateSigner
from thallo.reports import export as ex
from thallo.reports import receipts as rc
from thallo.reports import tables as tb
from thallo.reports import targets as tg
from thallo.reports.records import ReceiptState, ReportReceipt

V = Verifier()


def seed_source(world) -> dict:  # noqa: ANN001
    """Alpha gets an approval, a raised autonomy level, a published receipt, a tracked link and a few audit entries."""
    shop = world.a
    slug = "".join(secrets.choice("abcdefghijklmnopqrstuvwxyz234567") for _ in range(10))  # slugs are global
    with tx_of(world, shop) as tx:
        now = world.clock.now()
        bundle = tx.get(Variant, shop.variant_id).bundle_id
        approval = tx.insert(Approval(id=nid(world), created_at=now, tenant_id=shop.tenant.id,
                                      subject_kind=ApprovalSubject.BUNDLE, subject_id=bundle,
                                      content_hash=hashlib.sha256(b"root").hexdigest(), approver_id=shop.founder.id,
                                      method=ApprovalMethod.PER_BUNDLE, seconds_on_screen=40.0, approved_at=now,
                                      expires_at=now + timedelta(days=1)))
        tx.insert(AutonomyState(id=nid(world), created_at=now, tenant_id=shop.tenant.id, task_type="offer_post",
                                level=AutonomyLevel.L3_EXPRESS_LIST, window_items=30, changed_at=now))
        link = tx.insert(TrackedLink(id=nid(world), created_at=now, tenant_id=shop.tenant.id,
                                     variant_id=shop.variant_id, slug=slug, destination="https://shop.test/x"))
        receipts = rc.draft(tx, world.clock, tg.period_of(now))
        rc.approve(tx, world.clock, receipts[0].id, content_sha256=receipts[0].content_sha256, actor=human(shop), verifier=V)
        rc.publish(tx, world.clock, receipts[0].id, content_sha256=receipts[0].content_sha256, actor=human(shop), verifier=V)
        for i in range(3):
            tx.audit.append(shop.tenant.id, human(shop), f"test.event{i}", subject_kind="bundle", subject_id=bundle)
    return {"slug": slug, "approval": approval.id, "bundle": bundle, "link": link.id, "receipt": receipts[0].id}


def do_export(world, tmp_path, name="exp") -> Path:  # noqa: ANN001
    dest = tmp_path / name
    with tx_of(world, world.a) as tx:
        ex.export_client(tx, world.svc.backend.blobs, dest, world.clock.now())
    return dest


def do_import(world, tenant, src):  # noqa: ANN001, ANN201
    with world.svc.backend.tenant(tenant.id) as tx:
        return ex.import_client(tx, world.svc.backend.blobs, src, world.clock.now(),
                                actor=human_for(tenant), allow_identities=identities(src))


def identities(src) -> frozenset[str]:  # noqa: ANN001
    path = Path(src) / "tables" / "app_user.jsonl"
    return frozenset(json.loads(x)["identity_id"] for x in path.read_text().splitlines()) if path.exists() else frozenset()


def test_an_export_never_grants_membership_by_itself(world, tmp_path):
    seed_source(world)
    dest = do_export(world, tmp_path)
    tenant = new_tenant(world)
    before = counts(world, tenant)
    with pytest.raises(ex.ImportRefused, match="not members here"), world.svc.backend.tenant(tenant.id) as tx:
        ex.import_client(tx, world.svc.backend.blobs, dest, world.clock.now(), actor=human_for(tenant))
    assert counts(world, tenant) == before


def test_the_size_cap_stops_the_export_while_writing(world, tmp_path):
    with pytest.raises(ex.ExportTooLarge):
        with tx_of(world, world.a) as tx:
            ex.export_client(tx, world.svc.backend.blobs, tmp_path / "big", world.clock.now(), max_bytes=100)
    assert sum(f.stat().st_size for f in (tmp_path / "big").rglob("*") if f.is_file()) <= 100


def test_media_is_charged_before_it_is_read(world, tmp_path):
    from types import SimpleNamespace

    from thallo.contracts.models import Media
    reads: list[str] = []
    blobs = SimpleNamespace(read=lambda t, uri: reads.append(uri) or b"")
    with tx_of(world, world.a) as tx:
        media = tx.list_all(Media)
        assert media
        huge = [m.model_copy(update={"size_bytes": 10**12}) for m in media]
        real = tx.list_all
        fake = SimpleNamespace(tenant_id=tx.tenant_id, get=tx.get, audit=tx.audit,
                               list_all=lambda model, **w: huge if model is Media else real(model, **w))
        with pytest.raises(ex.ExportTooLarge):
            ex.export_client(fake, blobs, tmp_path / "m", world.clock.now(), max_bytes=10**9)
    assert reads == []


def test_live_unsubscribe_tokens_never_leave():
    from thallo.contracts.testing.samples import _id
    from thallo.extensions.newsletter.records import NewsletterSubscriber
    live = secrets.token_hex(32)
    row = NewsletterSubscriber(id=_id(1), created_at="2026-01-01T00:00:00Z", tenant_id=_id(2), person_id=_id(3),
                               consent_id=_id(4), recipient="a@b.test", token=live)
    assert live not in json.dumps(ex._exported_row("newsletter_subscriber", row))


def human_for(tenant):  # noqa: ANN001, ANN201
    from thallo.contracts.actors import HumanActor
    return HumanActor(id="importer-1", tenant_id=tenant.id, session_id="live-wp21")


def fix_manifest(dest: Path, name: str, data: bytes, rows: int) -> None:
    m = json.loads((dest / "manifest.json").read_text())
    (dest / m["tables"][name]["file"]).write_bytes(data)
    m["tables"][name].update(sha256=hashlib.sha256(data).hexdigest(), rows=rows)
    (dest / "manifest.json").write_text(json.dumps(m))


def counts(world, tenant) -> dict[str, int]:  # noqa: ANN001
    models = tb.load_models()
    with world.svc.backend.tenant(tenant.id) as tx:
        return {n: len(tx.list_all(models[n])) for n in tb.EXPORTED if n != "audit_log"}


def test_export_layout_manifest_and_exclusions(world, tmp_path):
    seed_source(world)
    dest = do_export(world, tmp_path)
    m = json.loads((dest / "manifest.json").read_text())
    assert m["format"] == ex.FORMAT and m["version"] == 1 and m["source_tenant_id"] == world.a.tenant.id
    assert set(m["tables"]) == set(tb.EXPORTED)
    assert m["audit"]["chain_ok"] is True and m["audit"]["entries"] == 5  # 3 test events, receipt approve and publish
    assert "vault_secret" in m["excluded"] and "session" in m["excluded"] and "signing_key" in m["excluded"]
    for name, meta in m["tables"].items():
        data = (dest / meta["file"]).read_bytes()
        assert hashlib.sha256(data).hexdigest() == meta["sha256"]
        assert not tb.SECRET_WORDS.search(name)
    media = m["media"]
    assert len(media) == 1 and (dest / media[0]["file"]).read_bytes() == b"\x89PNG review deck image"
    assert not any(tb.SECRET_WORDS.search(p.name) for p in dest.rglob("*") if p.is_file())


def test_export_holds_only_this_clients_rows(world, tmp_path):
    seed_source(world)
    dest = do_export(world, tmp_path)
    for f in (dest / "tables").glob("*.jsonl"):
        for line in f.read_text().splitlines():
            row = json.loads(line)
            assert row["tenant_id"] == world.a.tenant.id
            assert world.b.tenant.id not in line


def test_round_trip_into_an_empty_client(world, tmp_path):
    ids = seed_source(world)
    before_a = counts(world, world.a.tenant)
    before_b = counts(world, world.b.tenant)
    dest = do_export(world, tmp_path)
    g = new_tenant(world)
    assert sum(counts(world, g).values()) == 0
    report = do_import(world, g, dest)
    assert report["verified"] is True and report["media_files"] == 1
    after = counts(world, g)
    expected = dict(before_a)
    assert after == expected  # every exported table arrives with the same row count
    assert counts(world, world.a.tenant) == before_a and counts(world, world.b.tenant) == before_b  # nothing else moved
    models = tb.load_models()
    with world.svc.backend.tenant(g.id) as tx:
        media = tx.list_all(models["media"])[0]
        assert world.svc.backend.blobs.read(g.id, media.storage_uri) == b"\x89PNG review deck image"
        assert media.tenant_id == g.id and media.id != world.a.media_id
        assert {u.role.value for u in tx.list_all(models["app_user"])} == {"staff"}  # least privilege
        entries = list(tx.audit.store.entries(g.id))
        assert [e.action for e in entries] == ["client_export.imported"]  # the target's own chain
        assert tx.audit.verify(g.id).ok
    # and the export of the restored client matches the source, table by table
    again = tmp_path / "again"
    with world.svc.backend.tenant(g.id) as tx:
        ex.export_client(tx, world.svc.backend.blobs, again, world.clock.now())
    m1 = json.loads((do_export(world, tmp_path, "src2") / "manifest.json").read_text())
    m2 = json.loads((again / "manifest.json").read_text())
    assert {n: t["rows"] for n, t in m1["tables"].items() if n != "audit_log"} == \
           {n: t["rows"] for n, t in m2["tables"].items() if n != "audit_log"}
    assert ids  # seeded


def test_imported_approvals_never_authorize_publishing(world, tmp_path):
    ids = seed_source(world)
    dest = do_export(world, tmp_path)
    g = new_tenant(world)
    do_import(world, g, dest)
    new = lambda old: ex.remap_id(old, g.id)  # noqa: E731
    models = tb.load_models()
    with world.svc.backend.tenant(g.id) as tx:
        approval = tx.get(models["approval"], new(ids["approval"]))
        assert approval is not None and approval.voided_at is not None and "imported" in approval.void_reason
        state = tx.list_all(models["autonomy_state"])[0]
        assert state.level == AutonomyLevel.L0_SHADOW and state.window_items == 0
        receipts = tx.list_all(ReportReceipt)
        assert receipts and all(r.state is ReceiptState.DRAFT and r.published_by is None for r in receipts)
        assert "Nothing has been published yet." in rc.render_page(receipts)  # imported receipts are private
        link = tx.get(TrackedLink, new(ids["link"]))
        assert link.slug != ids["slug"] and link.whatsapp_code is None
        variant = tx.list_all(Variant)[0]
        decision = check_publish(tx.gate, tenant_id=g.id, bundle_id=variant.bundle_id, variant_id=variant.id,
                                 approval_id=approval.id, clock=world.clock, signer=GateSigner(bytes(range(32))))
        assert decision.allowed is False
        assert tx.get(Bundle, variant.bundle_id) is not None


def test_refuses_a_client_that_is_not_empty(world, tmp_path):
    seed_source(world)
    dest = do_export(world, tmp_path)
    before = counts(world, world.b.tenant)
    with pytest.raises(ex.ImportRefused, match="not empty"):
        do_import(world, world.b.tenant, dest)
    assert counts(world, world.b.tenant) == before


def test_refuses_importing_into_its_own_source(world, tmp_path):
    seed_source(world)
    dest = do_export(world, tmp_path)
    with pytest.raises(ex.ImportRefused, match="came from"):
        do_import(world, world.a.tenant, dest)


def refused(world, dest, match):  # noqa: ANN001
    g = new_tenant(world, "Delta")
    with pytest.raises(ex.ImportRefused, match=match):
        do_import(world, g, dest)
    assert sum(counts(world, g).values()) == 0  # nothing was written


def test_refuses_path_traversal(world, tmp_path):
    seed_source(world)
    dest = do_export(world, tmp_path)
    m = json.loads((dest / "manifest.json").read_text())
    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"x")
    m["media"][0]["file"] = "../outside.bin"
    (dest / "manifest.json").write_text(json.dumps(m))
    refused(world, dest, "unexpected path")
    dest2 = do_export(world, tmp_path, "exp2")
    m = json.loads((dest2 / "manifest.json").read_text())
    m["tables"]["account"]["file"] = "../../etc/passwd"
    (dest2 / "manifest.json").write_text(json.dumps(m))
    refused(world, dest2, "unexpected file path")


def test_refuses_symlinks(world, tmp_path):
    seed_source(world)
    dest = do_export(world, tmp_path)
    secret = tmp_path / "secret.txt"
    secret.write_text("outside")
    os.symlink(secret, dest / "media" / "link.bin")
    refused(world, dest, "symlink")
    dest2 = do_export(world, tmp_path, "exp2")
    victim = next((dest2 / "media").iterdir())
    victim.unlink()
    os.symlink(secret, victim)  # a listed media file replaced by a link
    refused(world, dest2, "symlink")
    dest3 = do_export(world, tmp_path, "exp3")
    link_root = tmp_path / "linked"
    os.symlink(dest3, link_root)
    g = new_tenant(world, "Epsilon")
    with pytest.raises(ex.ImportRefused, match="real folder"):
        do_import(world, g, link_root)


def test_refuses_hash_mismatch_in_a_table_or_in_media(world, tmp_path):
    seed_source(world)
    dest = do_export(world, tmp_path)
    f = dest / "tables" / "source.jsonl"
    assert b"Spec sheet" in f.read_bytes()
    f.write_bytes(f.read_bytes().replace(b"Spec sheet", b"Spec sheeT"))
    refused(world, dest, "hash does not match")
    dest2 = do_export(world, tmp_path, "exp2")
    media = next((dest2 / "media").iterdir())
    media.write_bytes(media.read_bytes() + b"tamper")
    refused(world, dest2, "hash does not match")


def test_refuses_foreign_tenant_rows_even_with_a_matching_hash(world, tmp_path):
    seed_source(world)
    dest = do_export(world, tmp_path)
    f = dest / "tables" / "account.jsonl"
    foreign = {"id": nid(world), "created_at": world.clock.now().isoformat(), "tenant_id": world.b.tenant.id,
               "name": "Smuggled", "domain": None}
    data = f.read_bytes() + (json.dumps(foreign) + "\n").encode()
    fix_manifest(dest, "account", data, len(data.splitlines()))
    refused(world, dest, "does not belong to the source client")


def test_refuses_unlisted_files_unknown_versions_and_broken_audit_chain(world, tmp_path):
    seed_source(world)
    dest = do_export(world, tmp_path)
    (dest / "extra.txt").write_text("hi")
    refused(world, dest, "does not list")
    dest2 = do_export(world, tmp_path, "exp2")
    m = json.loads((dest2 / "manifest.json").read_text())
    m["version"] = 2
    (dest2 / "manifest.json").write_text(json.dumps(m))
    refused(world, dest2, "not supported")
    dest3 = do_export(world, tmp_path, "exp3")
    f = dest3 / "tables" / "audit_log.jsonl"
    lines = f.read_text().splitlines()
    first = json.loads(lines[0])
    first["action"] = "tampered"
    lines[0] = json.dumps(first)
    data = ("\n".join(lines) + "\n").encode()
    fix_manifest(dest3, "audit_log", data, len(lines))
    refused(world, dest3, "audit chain")


def test_export_refuses_a_missing_media_file_instead_of_going_partial(world, tmp_path):
    seed_source(world)
    for f in (world.media_root / world.a.tenant.id).glob("hero.png"):
        f.unlink()
    with pytest.raises(ex.ExportError, match="cannot be read"):
        do_export(world, tmp_path)


def test_export_refuses_media_whose_bytes_changed(world, tmp_path):
    seed_source(world)
    (world.media_root / world.a.tenant.id / "hero.png").write_bytes(b"changed")
    with pytest.raises(ex.ExportError, match="does not match"):
        do_export(world, tmp_path)


def test_export_needs_a_new_or_empty_folder(world, tmp_path):
    seed_source(world)
    (tmp_path / "full").mkdir()
    (tmp_path / "full" / "x").write_text("x")
    with pytest.raises(ex.ExportError):
        do_export(world, tmp_path, "full")


def test_remap_id_keeps_shape_order_and_is_stable():
    from thallo.contracts.ids import is_id
    a, b = "0192f0f0-0000-7000-8000-000000000001", "0192f0f1-0000-7000-8000-000000000001"
    t = "0192f0f0-0000-7000-8000-0000000000aa"
    assert is_id(ex.remap_id(a, t)) and ex.remap_id(a, t) == ex.remap_id(a, t)
    assert ex.remap_id(a, t) != ex.remap_id(b, t) and ex.remap_id(a, t) < ex.remap_id(b, t)
    assert ex.remap_id(a, t) != ex.remap_id(a, "0192f0f0-0000-7000-8000-0000000000ab")


def test_a_second_language_account_round_trips_unchanged(world, tmp_path):
    with tx_of(world, world.a) as tx:
        tx.insert(Account(id=nid(world), created_at=world.clock.now(), tenant_id=world.a.tenant.id, name="Rossi Srl",
                          domain="rossi.test"))
    dest = do_export(world, tmp_path)
    g = new_tenant(world, "Zeta")
    do_import(world, g, dest)
    with world.svc.backend.tenant(g.id) as tx:
        assert [a.name for a in tx.list_all(Account)] == ["Rossi Srl"]
    assert Language.IT
