# Thallo - Copyright (C) 2026 Sai Prathyaksh Kanagat. Licensed under AGPL-3.0-or-later. See LICENSE.
"""The full client export (module 32) and its import into an EMPTY client.

Layout of an export folder (format version 1, plain open files):

    manifest.json            version, source tenant, per-file sha256 and row counts, the exclusion list
    tables/<table>.jsonl     one JSON row per line, for every table in `tables.EXPORTED`
    media/<sha256>.bin       every media file's bytes, named by its hash

Export refuses to produce a partial result: an unreadable table, a media file missing or whose bytes
do not hash to the row's sha256, or a table over the store's row cap, stops the export.

Import (`import_client`) refuses, before writing anything: a client that already has rows, a
folder with a symlink, an unlisted file, a path outside the folder, any hash that differs from the
manifest, a row whose tenant_id is not the manifest's tenant, and a broken audit chain. It then
inserts inside the caller's tenant transaction and reads every row back; any difference raises, and
the transaction rolls back.

What an import never carries over as authority: see `thallo.reports.authority` (one rule per state or
sign-off column, a test fails when a new one has no rule). In short: approvals arrive voided, receipts as
drafts, autonomy at L0, queued or scheduled work as drafts, signed spend and decisions as expired or not
restored, unsent sends not restored, tracked links with new slugs.
  connections, queue, send ledger, secrets, sessions, signing keys: not exported at all (connection_id
                   columns are cleared)
Row ids are re-derived for the target client (same time order, same shape) so the source client
can stay in the same database. The audit chain is bound to its own tenant and ids, so it is verified
and kept as an archive file; the target's own chain gets one entry recording the import.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from datetime import datetime
from pathlib import Path
from typing import Any

from thallo.contracts.actors import Actor
from thallo.contracts.ids import is_id
from thallo.contracts.models import AppUser, AuditEntry, Tenant
from thallo.reports import authority
from thallo.reports import tables as tb
from thallo.trust.audit import verify_chain

FORMAT = "thallo-client-export"
VERSION = 1
MAX_MANIFEST = 5 * 1024 * 1024
# Live credentials inside exported tables: written as zeros, and replaced on import.
REDACTED = {"newsletter_subscriber": ("token",)}
REDACTED_VALUE = "0" * 64
_SHA = re.compile(r"^[0-9a-f]{64}$")


class ExportError(RuntimeError):
    pass


class ImportRefused(ValueError):
    pass


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _line(row: dict) -> bytes:
    return (json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")


# ------------------------------------------------------------------ export

class ExportTooLarge(ExportError):
    pass


class _Budget:
    """Bytes an export may still write. None means no limit (the operator's own run)."""

    def __init__(self, limit: int | None) -> None:
        self.left = limit

    def take(self, size: int) -> None:
        if self.left is None:
            return
        if size > self.left:
            raise ExportTooLarge("the export is too large to download in one piece")
        self.left -= size


def _exported_row(name: str, row: Any) -> dict:
    out = row.model_dump(mode="json")
    for column in REDACTED.get(name, ()):
        out[column] = REDACTED_VALUE
    return out


def export_client(tx: Any, blobs: Any, dest: Path | str, now: datetime, *, max_bytes: int | None = None) -> dict:
    """Write the whole client under `dest` (absent or empty) and return the manifest. Past
    `max_bytes` (uncompressed) it stops before writing the file that would not fit."""
    budget = _Budget(max_bytes)
    dest = Path(dest)
    if dest.is_symlink() or (dest.exists() and (not dest.is_dir() or any(dest.iterdir()))):
        raise ExportError("the destination must be a new or empty folder")
    (dest / "tables").mkdir(parents=True, exist_ok=True)
    (dest / "media").mkdir(exist_ok=True)
    models = tb.load_models()
    tenant_id = tx.tenant_id
    manifest: dict[str, Any] = {"format": FORMAT, "version": VERSION, "exported_at": now.isoformat(),
                                "source_tenant_id": tenant_id, "tables": {}, "media": [],
                                "excluded": dict(sorted(tb.EXCLUDED.items())), "archive_only": dict(tb.ARCHIVE_ONLY)}
    tenant = tx.get(Tenant, tenant_id)
    manifest["source_tenant_name"] = tenant.name if tenant is not None else None
    for name in tb.EXPORTED:
        model = models.get(name)
        if model is None:
            raise ExportError(f"{name}: no row model, so it cannot be exported")
        if name == "audit_log":
            rows: list = list(tx.audit.store.entries(tenant_id))
        else:
            rows = tx.list_all(model)
        lines: list[bytes] = []
        for r in rows:
            lines.append(_line(_exported_row(name, r)))
            budget.take(len(lines[-1]))
        body = b"".join(lines)
        rel = f"tables/{name}.jsonl"
        (dest / rel).write_bytes(body)
        manifest["tables"][name] = {"file": rel, "rows": len(rows), "sha256": _sha(body)}
        if name == "audit_log":
            report = verify_chain(rows, tenant_id=tenant_id)
            manifest["audit"] = {"entries": len(rows), "head_hash": report.head_hash, "chain_ok": report.ok}
        if name == "media":
            for m in rows:
                budget.take(m.size_bytes)  # by the recorded size, before the bytes are read
                try:
                    data = blobs.read(tenant_id, m.storage_uri)
                except Exception as exc:  # noqa: BLE001
                    raise ExportError(f"media {m.id}: its file cannot be read ({type(exc).__name__})") from None
                if _sha(data) != m.sha256:
                    raise ExportError(f"media {m.id}: the file does not match its recorded hash")
                budget.take(max(0, len(data) - m.size_bytes))
                path = f"media/{m.sha256}.bin"
                (dest / path).write_bytes(data)
                manifest["media"].append({"id": m.id, "sha256": m.sha256, "size": len(data), "file": path,
                                          "mime": m.mime})
    packed = (json.dumps(manifest, sort_keys=True, indent=1) + "\n").encode("utf-8")
    budget.take(len(packed))
    (dest / "manifest.json").write_bytes(packed)
    return manifest


# ------------------------------------------------------------------ reading an export safely

class _Export:
    def __init__(self, manifest: dict, manifest_sha: str, rows: dict[str, list[dict]], media: dict[str, bytes]) -> None:
        self.manifest, self.manifest_sha, self.rows, self.media = manifest, manifest_sha, rows, media

    @property
    def source(self) -> str:
        return self.manifest["source_tenant_id"]


def _walk(root: Path) -> set[str]:
    try:
        st = os.lstat(root)
    except OSError:
        raise ImportRefused("the export folder does not exist") from None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise ImportRefused("the export path must be a real folder, not a link")
    found: set[str] = set()
    for base, dirs, files in os.walk(root, followlinks=False):
        for entry in [*dirs, *files]:
            full = Path(base, entry)
            mode = os.lstat(full).st_mode
            if stat.S_ISLNK(mode):
                raise ImportRefused(f"{full.relative_to(root)}: a symlink is not allowed in an export")
            if stat.S_ISREG(mode):
                found.add(full.relative_to(root).as_posix())
            elif not stat.S_ISDIR(mode):
                raise ImportRefused(f"{full.relative_to(root)}: not a regular file")
    return found


def _read_file(root: Path, rel: str) -> bytes:
    path = (root / rel)
    if ".." in Path(rel).parts or Path(rel).is_absolute() or not path.resolve().is_relative_to(root.resolve()):
        raise ImportRefused(f"{rel}: path leaves the export folder")
    return path.read_bytes()


def load_export(src: Path | str) -> _Export:  # noqa: PLR0915
    root = Path(src)
    present = _walk(root)
    if "manifest.json" not in present:
        raise ImportRefused("manifest.json is missing")
    raw = _read_file(root, "manifest.json")
    if len(raw) > MAX_MANIFEST:
        raise ImportRefused("manifest.json is too large")
    try:
        manifest = json.loads(raw)
    except ValueError:
        raise ImportRefused("manifest.json is not valid JSON") from None
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
        raise ImportRefused("this is not a Thallo client export")
    if manifest.get("version") != VERSION:
        raise ImportRefused(f"export version {manifest.get('version')!r} is not supported; this reader takes {VERSION}")
    source = manifest.get("source_tenant_id")
    if not isinstance(source, str) or not is_id(source):
        raise ImportRefused("the manifest names no valid source client")
    tables = manifest.get("tables")
    if not isinstance(tables, dict) or set(tables) != set(tb.EXPORTED):
        raise ImportRefused("the export does not carry exactly the expected tables")
    expected = {"manifest.json"}
    rows: dict[str, list[dict]] = {}
    for name, meta in tables.items():
        rel = f"tables/{name}.jsonl"
        if not isinstance(meta, dict) or meta.get("file") != rel:
            raise ImportRefused(f"{name}: unexpected file path")
        expected.add(rel)
        if rel not in present:
            raise ImportRefused(f"{rel} is missing")
        data = _read_file(root, rel)
        if _sha(data) != meta.get("sha256"):
            raise ImportRefused(f"{rel}: hash does not match the manifest")
        parsed = [json.loads(ln) for ln in data.decode("utf-8").splitlines() if ln.strip()]
        if len(parsed) != meta.get("rows"):
            raise ImportRefused(f"{rel}: row count does not match the manifest")
        for r in parsed:
            if not isinstance(r, dict) or r.get("tenant_id") != source:
                raise ImportRefused(f"{rel}: a row does not belong to the source client")
            if not isinstance(r.get("id"), str) or not is_id(r["id"]):
                raise ImportRefused(f"{rel}: a row has no valid id")
        rows[name] = parsed
    media: dict[str, bytes] = {}
    listed = manifest.get("media")
    if not isinstance(listed, list):
        raise ImportRefused("the manifest lists no media section")
    for item in listed:
        sha = item.get("sha256") if isinstance(item, dict) else None
        if not isinstance(sha, str) or not _SHA.match(sha) or item.get("file") != f"media/{sha}.bin":
            raise ImportRefused("a media entry has an unexpected path or hash")
        expected.add(item["file"])
        if item["file"] not in present:
            raise ImportRefused(f"{item['file']} is missing")
        data = _read_file(root, item["file"])
        if _sha(data) != sha:
            raise ImportRefused(f"{item['file']}: hash does not match the manifest")
        media[sha] = data
    extra = present - expected
    if extra:
        raise ImportRefused(f"{sorted(extra)[0]}: a file the manifest does not list")
    by_media_id = {i["id"]: i["sha256"] for i in listed}
    media_rows = rows["media"]
    same = all(by_media_id.get(m["id"]) == m.get("sha256") for m in media_rows)
    if not same or {m["id"] for m in media_rows} != set(by_media_id):
        raise ImportRefused("media rows and media files do not match")
    audit = [AuditEntry.model_validate(r) for r in rows["audit_log"]]
    if not verify_chain(audit, tenant_id=source).ok:
        raise ImportRefused("the audit chain in this export does not verify")
    return _Export(manifest, _sha(raw), rows, media)


# ------------------------------------------------------------------ id mapping and neutralising

def remap_id(old: str, target_tenant: str) -> str:
    """A fresh UUIDv7-shaped id for the target client: same 48-bit time prefix, rest from a hash."""
    h = hashlib.sha256(f"{target_tenant}:{old}".encode()).hexdigest()
    raw = old.replace("-", "")
    variant = "89ab"[int(h[3], 16) % 4]
    new = f"{raw[:8]}-{raw[8:12]}-7{h[:3]}-{variant}{h[4:7]}-{h[7:19]}"
    return new


def _deep(value: Any, ids: dict[str, str]) -> Any:
    if isinstance(value, str):
        return ids.get(value, value)
    if isinstance(value, list):
        return [_deep(v, ids) for v in value]
    if isinstance(value, dict):
        return {k: _deep(v, ids) for k, v in value.items()}
    return value


def _neutralise(table: str, row: dict, target: str, now: datetime) -> dict | None:
    if "connection_id" in row:
        row["connection_id"] = None  # connections are not exported; the new client reconnects
    return authority.neutralise(table, row, target, now)


def _same(a: Any, b: Any) -> bool:
    return a.model_dump() == b.model_dump()


# ------------------------------------------------------------------ import

def _insert(tx: Any, row: Any) -> None:
    repo = getattr(tx, "repo", None)
    if repo is not None and type(row).__table__ == "gbp_profile_proposal":
        from psycopg.types.json import Jsonb  # these two columns hold any JSON value, scalars included

        repo.execute("INSERT INTO gbp_profile_proposal (id, created_at, tenant_id, field, current_value, "
                     "proposed_value, value_sha256, reason, proposed_by) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                     (row.id, row.created_at, row.tenant_id, row.field, Jsonb(row.current_value),
                      Jsonb(row.proposed_value), row.value_sha256, row.reason, row.proposed_by))
        return
    tx.insert(row)


def import_client(tx: Any, blobs: Any, src: Path | str, now: datetime, *, actor: Actor,  # noqa: PLR0915
                  allow_identities: frozenset[str] = frozenset()) -> dict:
    """Restore an export into the (empty) client this transaction is scoped to. All or nothing.

    A restored `app_user` row is a working membership: that identity could sign in to this client. So
    the file never grants one. Every identity in it must already be a member here, or be named by
    the caller in `allow_identities`; anything else refuses the import before a row is written."""
    ex = load_export(src)
    target = tx.tenant_id
    if ex.source == target:
        raise ImportRefused("an export cannot be imported into the client it came from")
    models = tb.load_models()
    for name in tb.EXPORTED:
        if name in ("app_user", "audit_log"):
            continue  # a person is always signed in; the audit chain is the target's own
        if tx.list_all(models[name]):
            raise ImportRefused(f"the client is not empty: {name} already has rows")
    existing_users = {u.identity_id: u for u in tx.list_all(AppUser)}
    strangers = {r.get("identity_id") for r in ex.rows["app_user"]} - set(existing_users) - allow_identities
    if strangers:
        raise ImportRefused(f"{len(strangers)} people in this export are not members here and were not allowed")
    ids: dict[str, str] = {ex.source: target}
    skip_users: set[str] = set()
    for name in tb.EXPORTED:
        if name in tb.ARCHIVE_ONLY:
            continue  # exported as history, never restored
        for r in ex.rows[name]:
            if name == "app_user" and r["identity_id"] in existing_users:
                ids[r["id"]] = existing_users[r["identity_id"]].id
                skip_users.add(r["id"])
            else:
                ids[r["id"]] = remap_id(r["id"], target)
    expected: dict[str, list[Any]] = {}
    not_restored: dict[str, int] = {}
    for name in tb.EXPORTED:
        if name in tb.ARCHIVE_ONLY:
            continue
        model = models[name]
        built = []
        for r in ex.rows[name]:
            if name == "app_user" and r["id"] in skip_users:
                continue
            row = _neutralise(name, _deep(r, ids), target, now)
            if row is None:  # authority that cannot be carried over: kept in the export file only
                not_restored[name] = not_restored.get(name, 0) + 1
                continue
            if name == "app_user":
                row["role"] = "staff"  # least privilege; a person raises it
            if name == "media":
                data = ex.media[r["sha256"]]
                row["storage_uri"] = blobs.write(target, f"{r['sha256']}.bin", data)
            try:
                built.append(model.model_validate(row))
            except ValueError as exc:
                raise ImportRefused(f"{name}: a row is not valid ({type(exc).__name__})") from None
        expected[name] = built
    for name in tb.EXPORTED:
        for row in expected.get(name, ()):
            _insert(tx, row)
    counts: dict[str, int] = {}
    for name, built in expected.items():  # read every row back: the re-import check
        actual = {r.id: r for r in tx.list_all(models[name])}
        for row in built:
            got = actual.get(row.id)
            if got is None or not _same(row, got):
                raise ImportRefused(f"{name}: row {row.id} did not read back as exported")
        counts[name] = len(built)
    for m in expected["media"]:
        if _sha(blobs.read(target, m.storage_uri)) != m.sha256:
            raise ImportRefused(f"media {m.id}: stored bytes do not match their hash")
    audit = ex.manifest.get("audit", {})
    tx.audit.append(target, actor, "client_export.imported", subject_kind="client_export", subject_id=None,
                    payload={"source_tenant_id": ex.source, "manifest_sha256": ex.manifest_sha,
                             "rows": sum(counts.values()), "audit_entries": audit.get("entries", 0),
                             "audit_head_hash": audit.get("head_hash")})
    return {"source_tenant_id": ex.source, "rows": counts, "media_files": len(ex.media), "verified": True,
            "skipped_users": len(skip_users), "not_restored": not_restored}


__all__ = ["ExportError", "ExportTooLarge", "FORMAT", "ImportRefused", "VERSION", "export_client", "import_client",
           "load_export", "remap_id"]
