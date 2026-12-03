from __future__ import annotations

from api.context import CSRF_HEADER
from thallo.contracts.ids import new_id


def add_connection(client, csrf, capability="crm"):
    response = client.post("/api/connections", json={"capability": capability, "provider": "mock"},
                           headers={CSRF_HEADER: csrf})
    assert response.status_code == 201, response.text
    return response.json()["connection"]


def listed_connection(client, connection_id):
    listing = client.get("/api/connections").json()
    return next(row for cap in listing["capabilities"] for row in cap["connections"]
                if row["id"] == connection_id)


def test_health_shows_successful_test_and_recovery_action(world):
    client, csrf = world.login(world.a.founder_email)
    connection = add_connection(client, csrf)

    before = listed_connection(client, connection["id"])
    assert before["health"] is None
    assert before["last_success_at"] is None
    assert before["next_action"] == "Test the connection to check its status."

    result = client.post(f"/api/connections/{connection['id']}/test", headers={CSRF_HEADER: csrf})
    assert result.status_code == 200 and result.json()["health"] == "connected"
    after = listed_connection(client, connection["id"])
    assert after["health"] == "connected"
    assert after["last_success_at"] == result.json()["checked_at"]
    assert after["next_action"] == "No action needed."


def test_manual_fallback_disables_provider_and_is_audited(world):
    client, csrf = world.login(world.a.founder_email)
    connection = add_connection(client, csrf)
    connection_store, _, _ = world.svc.backend.connection_stores()
    base = connection_store.get(world.a.tenant.id, connection["id"])
    scoped = base.model_copy(update={"id": new_id(world.svc.clock), "scope": "brand", "scope_ref": "demo"})
    connection_store.put(scoped)

    result = client.post(f"/api/connections/{connection['id']}/manual", headers={CSRF_HEADER: csrf})
    assert result.status_code == 200, result.text
    body = result.json()
    assert body["status"] == "manual"
    assert body["disabled_connection_ids"] == sorted([connection["id"], scoped.id])
    rows = client.get("/api/connections").json()["capabilities"]
    crm = next(group for group in rows if group["capability"] == "crm")["connections"]
    assert next(row for row in crm if row["id"] == connection["id"])["enabled"] is False
    assert next(row for row in crm if row["id"] == scoped.id)["enabled"] is False
    assert next(row for row in crm if row["is_floor"])["enabled"] is True

    with world.svc.backend.tenant(world.a.tenant.id) as tx:
        entry = next(e for e in tx.audit.store.entries(world.a.tenant.id)
                     if e.action == "connection.manual_fallback")
    assert entry.actor_id == world.a.founder.id
    assert entry.payload["capability"] == "crm"
    assert entry.payload["disabled_ids"] == sorted([connection["id"], scoped.id])


def test_manual_fallback_requires_csrf_and_editor_role(world):
    founder, csrf = world.login(world.a.founder_email)
    connection = add_connection(founder, csrf)
    assert founder.post(f"/api/connections/{connection['id']}/manual").status_code == 403

    staff, csrf = world.login(world.a.staff_email)
    assert staff.post(f"/api/connections/{connection['id']}/manual", headers={CSRF_HEADER: csrf}).status_code == 403


def test_manual_fallback_cannot_target_another_tenant(world):
    other, other_csrf = world.login(world.b.founder_email)
    connection = add_connection(other, other_csrf)
    client, csrf = world.login(world.a.founder_email)
    response = client.post(f"/api/connections/{connection['id']}/manual", headers={CSRF_HEADER: csrf})
    assert response.status_code == 404
