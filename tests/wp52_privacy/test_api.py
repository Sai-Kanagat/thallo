"""The privacy routes: classified, human-only where they must be, and never echoing the identifier."""
from __future__ import annotations

import io
import json
import zipfile

from api import access
from api.app import create_app
from api.context import CSRF_HEADER
from tests.wp21_reports.conftest import add_lead, tx_of
from tests.wp24_api.conftest import auth, pg_urls, w, world  # noqa: F401

ADDRESS = "ada.lovelace@example.org"
NEW_ROUTES = {
    ("POST", "/api/privacy/erasure/preview"): access.Access.INTERACTIVE,
    ("GET", "/api/privacy/erasure"): access.Access.INTERACTIVE,
    ("GET", "/api/privacy/erasure/log"): access.Access.INTERACTIVE,
    ("GET", "/api/privacy/retention"): access.Access.INTERACTIVE,
    ("GET", "/api/privacy/processors"): access.Access.INTERACTIVE,
    ("POST", "/api/privacy/erasure"): access.Access.HUMAN,
    ("POST", "/api/privacy/erasure/{request_id}/approve"): access.Access.HUMAN,
    ("POST", "/api/privacy/retention"): access.Access.HUMAN,
    ("POST", "/api/privacy/export"): access.Access.HUMAN,
}


def seed(world):  # noqa: ANN001, ANN201
    with tx_of(world, world.a) as tx:
        add_lead(tx, world, world.a, email=ADDRESS)


def test_every_privacy_route_is_classified_as_stated(world):
    app = create_app(world.svc)
    found = {(m, t) for methods, t in access.app_routes(app) if t.startswith("/api/privacy") for m in methods}
    assert found == set(NEW_ROUTES)
    for key, want in NEW_ROUTES.items():
        assert access.classify(*key) is want and key in access.ROUTES  # listed, not defaulted


def test_a_token_reaches_none_of_them_and_a_stranger_gets_401(w):
    tok = w.token(w.a.founder_email, w.a.tenant.id, scopes=("read", "draft"))
    h = auth(tok)
    c = w.client()
    for (method, tpl) in NEW_ROUTES:
        path = tpl.replace("{request_id}", "00000000-0000-7000-8000-000000000000")
        assert c.request(method, path, json={}, headers=h).status_code in (401, 403), tpl
        valid = {"kind": "email", "value": ADDRESS, **({"content_sha256": "0" * 64} if "approve" in tpl else {})}
        if tpl == "/api/privacy/retention":
            valid = {"data_kind": "message", "days": 90}
        assert c.request(method, path, json=valid if method == "POST" and tpl != "/api/privacy/export" else None
                         ).status_code == 401, tpl


def test_staff_may_not_and_a_founder_may(world):
    staff, scsrf = world.login(world.a.staff_email, world.a.tenant.id)
    assert staff.post("/api/privacy/erasure/preview", json={"kind": "email", "value": ADDRESS},
                      headers={CSRF_HEADER: scsrf}).status_code == 403
    assert staff.get("/api/privacy/erasure").status_code == 403


def test_request_approve_and_the_log_over_the_api(world):
    seed(world)
    c, csrf = world.login(world.a.founder_email, world.a.tenant.id)
    h = {CSRF_HEADER: csrf}
    body = {"kind": "email", "value": ADDRESS}
    seen = c.post("/api/privacy/erasure/preview", json=body, headers=h)
    assert seen.status_code == 200 and seen.json()["counts"]["person"] == 1
    assert "sales_quote" in seen.json()["not_reached"]
    assert c.post("/api/privacy/erasure", json=body).status_code in (401, 403)  # no CSRF header
    req = c.post("/api/privacy/erasure", json=body, headers=h)
    assert req.status_code == 200 and req.json()["state"] == "pending"
    rid, sha = req.json()["id"], req.json()["preview_sha256"]
    listed = c.get("/api/privacy/erasure").json()["requests"]
    assert [(r["id"], r["state"]) for r in listed] == [(rid, "pending")]
    wrong = c.post(f"/api/privacy/erasure/{rid}/approve", json={**body, "value": "other@example.org",
                                                                 "content_sha256": sha}, headers=h)
    assert wrong.status_code == 422 and wrong.json()["error"] == "wrong_subject"
    assert "other@example.org" not in wrong.text and ADDRESS not in wrong.text
    stale = c.post(f"/api/privacy/erasure/{rid}/approve", json={**body, "content_sha256": "0" * 64}, headers=h)
    assert stale.json()["error"] == "changed"
    bad = c.post("/api/privacy/erasure/preview", json={"kind": "email", "value": "x<script>@@"}, headers=h)
    assert bad.status_code == 422 and "script" not in bad.text
    ok = c.post(f"/api/privacy/erasure/{rid}/approve", json={**body, "content_sha256": sha}, headers=h)
    assert ok.status_code == 200 and ok.json()["counts"]["person"] == 1 and ok.json()["origin"] == "request"
    assert c.post(f"/api/privacy/erasure/{rid}/approve", json={**body, "content_sha256": sha},
                  headers=h).json()["error"] == "done"
    log = c.get("/api/privacy/erasure/log")
    assert [x["request_id"] for x in log.json()["log"]] == [rid]
    assert ADDRESS not in log.text and "lovelace" not in c.get("/api/privacy/erasure").text
    assert c.get("/api/privacy/erasure").json()["requests"][0]["state"] == "approved"
    other, ocsrf = world.login(world.b.founder_email, world.b.tenant.id)  # another client sees none of it
    assert other.get("/api/privacy/erasure").json() == {"requests": []}
    assert other.post(f"/api/privacy/erasure/{rid}/approve", json={**body, "content_sha256": sha},
                      headers={CSRF_HEADER: ocsrf}).status_code == 404


def test_retention_periods_and_the_list_step(world):
    c, csrf = world.login(world.a.founder_email, world.a.tenant.id)
    h = {CSRF_HEADER: csrf}
    assert c.get("/api/privacy/retention").json() == {"periods": {}, "expired": []}
    assert c.post("/api/privacy/retention", json={"data_kind": "message", "days": 10}, headers=h).status_code == 422
    assert c.post("/api/privacy/retention", json={"data_kind": "message", "days": 90, "x": 1},
                  headers=h).status_code == 422
    ok = c.post("/api/privacy/retention", json={"data_kind": "message", "days": 90}, headers=h)
    assert ok.status_code == 200 and ok.json()["days"] == 90
    assert c.get("/api/privacy/retention").json()["periods"]["message"]["days"] == 90


def test_processors_per_connection(world):
    c, _ = world.login(world.a.founder_email, world.a.tenant.id)
    r = c.get("/api/privacy/processors")
    assert r.status_code == 200 and "sales_quote" in r.json()["not_reached_by_erasure"]
    assert all(row["listed"] for row in r.json()["connections"])  # every seeded connection is on the list


def test_export_is_a_person_only_zip_with_the_archive_only_tables(world):
    seed(world)
    founder, csrf = world.login(world.a.founder_email, world.a.tenant.id)
    h = {CSRF_HEADER: csrf}
    body = {"kind": "email", "value": ADDRESS}
    req = founder.post("/api/privacy/erasure", json=body, headers=h).json()
    founder.post(f"/api/privacy/erasure/{req['id']}/approve", json={**body, "content_sha256": req["preview_sha256"]},
                 headers=h)
    r = founder.post("/api/privacy/export", headers=h)
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    z = zipfile.ZipFile(io.BytesIO(r.content))
    manifest = json.loads(z.read("manifest.json"))
    assert {"erasure_request", "erasure_log", "retention_policy"} <= set(manifest["archive_only"])
    assert manifest["tables"]["erasure_log"]["rows"] == 1
    assert ADDRESS.encode() not in z.read("tables/person.jsonl") and b"Private Person" not in z.read("tables/person.jsonl")
    staff, scsrf = world.login(world.a.staff_email, world.a.tenant.id)
    assert staff.post("/api/privacy/export", headers={CSRF_HEADER: scsrf}).status_code == 403
