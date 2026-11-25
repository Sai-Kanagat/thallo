"""The reports router: authenticated, tenant-scoped, human-only publishing, zip export."""
# ruff: noqa: E501 - long fixture lines in tests
from __future__ import annotations

import io
import json
import zipfile

from api import access
from api.app import create_app
from api.context import CSRF_HEADER
from tests.wp21_reports.conftest import add_cost, tx_of
from thallo.reports import targets as tg


def period(world) -> str:  # noqa: ANN001
    return tg.period_of(world.clock.now())


def test_routes_need_a_signed_in_member_and_the_right_role(world):
    c = world.client()
    for path in ("/api/reports/scoreboard", "/api/reports/memo", "/api/reports/receipts", "/api/reports/receipts/page"):
        assert c.get(path).status_code == 401
    staff, _ = world.login(world.a.staff_email, world.a.tenant.id)
    assert staff.get("/api/reports/scoreboard").status_code == 403
    assert staff.get("/api/reports/receipts/page").status_code == 403


def test_scoreboard_and_memo_for_a_founder(world):
    with tx_of(world, world.a) as tx:
        add_cost(tx, world, world.a, "150")
    c, _ = world.login(world.a.founder_email, world.a.tenant.id)
    r = c.get("/api/reports/scoreboard", params={"period": period(world)})
    assert r.status_code == 200
    targets = r.json()["targets"]
    assert len(targets) == 8 and targets[0]["key"] == "T8" and targets[0]["verdict"] == "missed"
    assert all(t["method"] and "sample_size" in t for t in targets)
    memo = c.get("/api/reports/memo").json()
    assert memo["sections"][0]["title"] == "Misses first" and "\u2014" not in memo["text"]
    assert c.get("/api/reports/scoreboard", params={"period": "2026-13"}).status_code == 400


def test_scoreboard_is_scoped_to_the_session_tenant(world):
    with tx_of(world, world.b) as tx:
        add_cost(tx, world, world.b, "500")
    c, _ = world.login(world.a.founder_email, world.a.tenant.id)
    t8 = next(t for t in c.get("/api/reports/scoreboard").json()["targets"] if t["key"] == "T8")
    assert t8["status"] == "not_enough_data" and t8["sample_size"] == 0


def test_receipt_flow_over_the_api_is_private_until_published(world):
    c, csrf = world.login(world.a.founder_email, world.a.tenant.id)
    h = {CSRF_HEADER: csrf}
    assert c.post("/api/reports/receipts/draft", json={"period": period(world)}).status_code in (401, 403)  # no CSRF
    rows = c.post("/api/reports/receipts/draft", json={"period": period(world)}, headers=h).json()["receipts"]
    assert len(rows) == 8 and {r["state"] for r in rows} == {"draft"}
    rid, sha = rows[0]["id"], {"content_sha256": rows[0]["content_sha256"]}
    assert c.post(f"/api/reports/receipts/{rid}/publish", json=sha, headers=h).status_code == 422  # not approved yet
    wrong = {"content_sha256": "0" * 64}
    assert c.post(f"/api/reports/receipts/{rid}/approve", json=wrong, headers=h).status_code == 422  # not what was shown
    assert c.post(f"/api/reports/receipts/{rid}/approve", json=sha, headers=h).json()["state"] == "approved"
    page = c.get("/api/reports/receipts/page").json()
    assert page["published"] == 0 and "Nothing has been published yet." in page["html"]
    assert c.post(f"/api/reports/receipts/{rid}/publish", json=sha, headers=h).json()["state"] == "published"
    page = c.get("/api/reports/receipts/page").json()
    assert page["published"] == 1 and rows[0]["label"] in page["html"]
    # another client's founder sees none of it and cannot touch it
    other, ocsrf = world.login(world.b.founder_email, world.b.tenant.id)
    assert other.get("/api/reports/receipts").json()["receipts"] == []
    assert other.post(f"/api/reports/receipts/{rid}/approve", json=sha, headers={CSRF_HEADER: ocsrf}).status_code == 404
    assert "Nothing has been published yet." in other.get("/api/reports/receipts/page").json()["html"]
    assert c.post("/api/reports/receipts/not-an-id/approve", json=sha, headers=h).status_code == 404


def test_export_downloads_a_zip_with_manifest_hashes_and_media(world):
    c, csrf = world.login(world.a.founder_email, world.a.tenant.id)
    r = c.post("/api/reports/export", headers={CSRF_HEADER: csrf})
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    z = zipfile.ZipFile(io.BytesIO(r.content))
    manifest = json.loads(z.read("manifest.json"))
    assert manifest["source_tenant_id"] == world.a.tenant.id and len(manifest["media"]) == 1
    assert z.read(manifest["media"][0]["file"]) == b"\x89PNG review deck image"
    assert world.b.tenant.id not in b"".join(z.read(n) for n in z.namelist()).decode("utf-8", "ignore")
    staff, scsrf = world.login(world.a.staff_email, world.a.tenant.id)
    assert staff.post("/api/reports/export", headers={CSRF_HEADER: scsrf}).status_code == 403


def test_no_api_token_may_reach_these_routes(world):
    app = create_app(world.svc)
    mine = [(next(iter(methods)), tpl) for methods, tpl in access.app_routes(app) if tpl.startswith("/api/reports")]
    assert len(mine) >= 9
    for method, tpl in mine:
        assert access.classify(method, tpl) in (access.Access.HUMAN, access.Access.INTERACTIVE)


def test_one_export_at_a_time(world):
    from api import reports
    founder, csrf = world.login(world.a.founder_email)
    with reports._exporting:
        assert founder.post("/api/reports/export", headers={CSRF_HEADER: csrf}).status_code == 409
    assert founder.post("/api/reports/export", headers={CSRF_HEADER: csrf}).status_code == 200
